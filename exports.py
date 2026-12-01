"""確定データのメール差し込みと、配布用ZIPの生成。"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping
from collections.abc import Mapping as ABCMapping

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from rules import is_valid_email
from schemas import Attendance, Audience, Draft, Event, MailType, Recipient


_TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
_MAIL_ENV = Environment(
    loader=FileSystemLoader(_TEMPLATE_DIR),
    undefined=StrictUndefined,
    autoescape=False,
    keep_trailing_newline=True,
    trim_blocks=True,
    lstrip_blocks=True,
)
_WEEKDAYS = ("月", "火", "水", "木", "金", "土", "日")


def _datetime_label(value: datetime) -> str:
    return value.strftime(f"%Y年%m月%d日（{_WEEKDAYS[value.weekday()]}）%H時%M分")


def _date_label(value: date) -> str:
    return value.strftime(f"%Y年%m月%d日（{_WEEKDAYS[value.weekday()]}）")


def _message_part(
    message_parts: Mapping[str, Any], audience: Audience, mail_type: MailType
) -> Any:
    """Pydanticモデルと、監査用に復元した任意のMappingの両方を受け付ける。"""
    messages = message_parts[audience.value]
    if isinstance(messages, ABCMapping):
        return messages[mail_type.value]
    return getattr(messages, mail_type.value)


def _part_text(part: Any, field: str) -> str:
    value = part.get(field) if isinstance(part, ABCMapping) else getattr(part, field)
    if not isinstance(value, str):
        raise TypeError(f"{field} は文字列である必要があります")
    return value.strip()


def _has_honorific(value: str) -> bool:
    return value.rstrip().endswith(("様", "さん", "御中"))


def _with_honorific(value: str, honorific: str) -> str:
    return value if _has_honorific(value) else f"{value} {honorific}"


def _recipient_heading(recipient: Recipient, audience: Audience) -> str:
    company = recipient.company_name or ""
    name = recipient.name
    if not recipient.participant_id:
        # Without a separately supplied representative, keep the destination
        # review state and address the organization itself rather than inventing one.
        if name.strip() == company.strip():
            return _with_honorific(company, "御中")
        return f"{company}\n{_with_honorific(name, '様')}" if company else _with_honorific(name, "様")
    if audience in (Audience.PARTNER, Audience.SPEAKER):
        heading = _with_honorific(name, "様")
        return f"{company}\n{heading}" if company else heading
    return f"{recipient.department}　{_with_honorific(name, 'さん')}" if recipient.department else _with_honorific(name, "さん")


def _configured_attachments(event: Event, audience: Audience, mail_type: MailType) -> tuple[str, ...]:
    """Select only categorized names already configured on Event; never add files."""
    def categorized(name: str) -> str | None:
        if "登録シート" in name:
            return "registration"
        if "会場" in name and "地図" in name:
            return "map"
        if "プログラム" in name:
            return "program"
        return None

    wanted = {
        MailType.INVITATION: {"map", "program", "registration"}
        if audience == Audience.PARTNER else {"map", "program"},
        MailType.REMINDER: {"registration"},
    }.get(mail_type, set())
    return tuple(name for name in event.attachment_names if categorized(name) in wanted)


def _registration_sheet(event: Event) -> str:
    return next((name for name in event.attachment_names if "登録シート" in name), "")


def _safe_new_part(value: str, *, opening: bool) -> str:
    """Do not let cached model prose claim a file operation the app did not perform."""
    import re
    if re.search(r"添付|同封|(?:送付|送信)(?:いたしました|しました|済み|完了)|お送り(?:いたしました|しました)", value):
        return "平素よりお世話になっております。" if opening else "ご確認のほど、よろしくお願いいたします。"
    return value


def _usage(recipient: Recipient, mail_type: MailType) -> str:
    if mail_type == MailType.THANKS and recipient.actual_attendance == Attendance.ABSENT:
        return "開催報告（実参加欠席確認済み）"
    return {
        MailType.INVITATION: "初回案内・出欠依頼",
        MailType.ATTENDANCE_CHECK: "個人の出欠再確認",
        MailType.REMINDER: "会社の参加者情報未提出催促",
        MailType.THANKS: "実参加確認済み御礼",
    }[mail_type]


def build_drafts(
    event: Event,
    recipients: Iterable[Recipient],
    message_parts: Mapping[str, Any],
    *,
    email_template_version: int = 2,
    send_absence_report: bool = False,
) -> dict[str, Draft]:
    """対象判定済みの受取人へ、固定テンプレートで確定値を差し込む。"""
    if type(email_template_version) is not int or email_template_version not in (1, 2):
        raise ValueError("メールテンプレート版は1または2である必要があります")
    if type(send_absence_report) is not bool:
        raise TypeError("send_absence_report は真偽値である必要があります")
    base_template = _MAIL_ENV.get_template(
        "email.j2" if email_template_version == 1 else "email_samples.j2"
    )
    event_context = {
        "event_name": event.event_name,
        "event_date": _date_label(event.start_at.date()),
        "event_datetime": (
            f"{_datetime_label(event.start_at)}～{_datetime_label(event.end_at)}"
        ),
        "venue": event.venue,
        "items_to_bring": "、".join(event.items_to_bring),
        "dress_code": event.dress_code,
        "submission_deadline": _date_label(event.submission_deadline),
        "reminder_due": _date_label(event.reminder_due),
        "roster_freeze_date": _date_label(event.roster_freeze_date),
        "reminder_overdue": event.effective_as_of.date() > event.reminder_due,
        "organizer_name": event.organizer_name,
        "contact_department": event.contact_department,
        "contact_email": event.contact_email,
        "contact_hours": event.contact_hours,
        "registration_sheet": _registration_sheet(event),
    }
    drafts: dict[str, Draft] = {}
    for recipient in recipients:
        key = recipient.key_for(event.event_id)
        if key is None:
            continue
        mail_type = MailType(recipient.mail_type)
        # 会社向け催促にはaudienceがないため、外部向けの文面部品を使う。
        audience = recipient.audience or Audience.PARTNER
        absence_report = (
            mail_type == MailType.THANKS
            and recipient.actual_attendance == Attendance.ABSENT
        )
        if absence_report and not send_absence_report:
            continue
        if email_template_version >= 2:
            attachments = _configured_attachments(event, audience, mail_type)
        else:
            attachments = (
                () if mail_type == MailType.THANKS else tuple(event.attachment_names)
            )
        if email_template_version == 1 or not absence_report:
            part = _message_part(message_parts, audience, mail_type)
            subject_fragment = _part_text(part, "subject_fragment")
            opening = _part_text(part, "opening")
            closing = _part_text(part, "closing")
            if email_template_version >= 2:
                opening = _safe_new_part(opening, opening=True)
                closing = _safe_new_part(closing, opening=False)
        else:
            # The absence report is wholly fixed: attendee-oriented Kimi prose,
            # including its subject, must not leak into this separate use case.
            subject_fragment = opening = closing = ""
        fixed_subject_labels = {
            MailType.INVITATION: "初回案内",
            MailType.ATTENDANCE_CHECK: "出欠再確認",
            MailType.REMINDER: "参加者情報の提出依頼",
            MailType.THANKS: "開催報告" if absence_report else "御礼",
        }
        subject = (
            f"{event.event_name} {subject_fragment}"
            if email_template_version == 1 and not absence_report
            else f"{event.event_name} 【{fixed_subject_labels[mail_type]}】"
        )
        # Even a hand-constructed legacy ABSENT recipient must never inherit the
        # attendee thank-you template. Legacy snapshots normally have this option off.
        template = (
            _MAIL_ENV.get_template("email_samples.j2")
            if absence_report else base_template
        )
        body = template.render(
            **event_context,
            mail_type=mail_type.value,
            audience=audience.value,
            absence_report=absence_report,
            recipient_name=recipient.name,
            recipient_heading=_recipient_heading(recipient, audience),
            participant_id=(
                recipient.participant_id or ""
                if not (recipient.participant_id or "").startswith("__undetermined_preview_") else ""
            ),
            participant_company_name=(
                recipient.company_name if recipient.participant_id and recipient.company_name else ""
            ),
            attachment_names=attachments if email_template_version == 1 else event.attachment_names,
            selected_attachments=attachments,
            opening=opening,
            closing=closing,
        )
        address_confirmed = (
            recipient.address_status == "confirmed"
            and is_valid_email(recipient.email)
        )
        drafts[key] = Draft(
            key=key,
            mail_type=mail_type,
            recipient=recipient,
            to=(recipient.email.strip(),) if address_confirmed and recipient.email else (),
            subject=subject,
            body=body,
            status="ready" if address_confirmed else "address_needs_review",
            attachments=attachments,
            usage=_usage(recipient, mail_type),
        )
    return drafts


def _json_default(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    if isinstance(value, ABCMapping):
        return dict(value)
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return model_dump(mode="json")
    raise TypeError(f"JSONへ変換できない値です: {type(value).__name__}")


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(
        value, ensure_ascii=False, indent=2, default=_json_default
    ) + "\n").encode("utf-8")


def _safe_cell(value: Any) -> str:
    """CSVだけで表示値を守り、元のDraftや名札印字値は変更しない。"""
    if isinstance(value, (tuple, list)):
        value = "、".join(str(item) for item in value)
    elif value is None:
        value = ""
    text = str(value)
    # 先頭の空白・制御文字を表計算ソフトが無視する場合も数式として扱う。
    if text.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _csv_bytes(header: Iterable[str], rows: Iterable[Iterable[Any]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\r\n")
    writer.writerow([_safe_cell(value) for value in header])
    writer.writerows([_safe_cell(value) for value in row] for row in rows)
    return b"\xef\xbb\xbf" + stream.getvalue().encode("utf-8")


def _mapping_value(container: Any, names: Iterable[str], default: Any = None) -> Any:
    if not isinstance(container, ABCMapping):
        return default
    for name in names:
        if name in container:
            return container[name]
    return default


def _draft_metadata(
    draft: Draft, snapshot: Any, manifest: Any
) -> tuple[Any, Any]:
    """添付予定と生成元を捏造せず、呼出し側の監査情報から取り出す。"""
    event = _mapping_value(snapshot, ("event",), {})
    attachments = draft.attachments
    if attachments is None:
        attachments = _mapping_value(
            manifest, ("required_attachments", "attachments", "必要添付")
        )
    if attachments is None:
        attachments = _mapping_value(
            event, ("attachment_names", "required_attachments", "必要添付")
        )
        if attachments is None:
            attachments = getattr(event, "attachment_names", ())
    source = _mapping_value(
        manifest, ("draft_source", "generation_source", "生成元")
    )
    if source is None:
        source = _mapping_value(
            snapshot, ("draft_source", "generation_source", "message_source", "生成元"), ""
        )
    # 出力キーまたはメール種別で別々の生成元を渡せるようにする。
    if isinstance(attachments, ABCMapping):
        attachments = attachments.get(
            draft.key, attachments.get(draft.mail_type.value, ())
        )
    if isinstance(source, ABCMapping):
        source = source.get(draft.key, source.get(draft.mail_type.value, ""))
    return attachments, source


def _draft_rows(
    drafts: Mapping[str, Draft], snapshot: Any, manifest: Any
) -> list[list[Any]]:
    rows = []
    for key in sorted(drafts):
        draft = drafts[key]
        recipient = draft.recipient
        attachments, source = _draft_metadata(draft, snapshot, manifest)
        if isinstance(attachments, str) or attachments is None:
            attachments = (attachments,) if attachments else ()
        unprovided_attachments = () if draft.mail_type == MailType.THANKS else tuple(
            str(name) if str(name).endswith("（実ファイル未提供）")
            else f"{name}（実ファイル未提供）"
            for name in attachments
        )
        rows.append([
            key,
            recipient.audience.value if recipient.audience else "company",
            recipient.participant_id or recipient.company_id or recipient.company_name or "",
            recipient.name,
            ", ".join(draft.to),
            draft.mail_type.value,
            draft.usage or (
                "開催報告（実参加欠席確認済み）"
                if recipient.actual_attendance == Attendance.ABSENT
                else {
                    MailType.INVITATION: "初回案内・出欠依頼",
                    MailType.ATTENDANCE_CHECK: "個人の出欠再確認",
                    MailType.REMINDER: "会社の参加者情報未提出催促",
                    MailType.THANKS: "実参加確認済み御礼",
                }[draft.mail_type]
            ),
            draft.subject,
            draft.body,
            draft.status,
            unprovided_attachments,
            source,
        ])
    return rows


_DRAFT_CSV_HEADER = (
    "出力ID", "宛先区分", "対象ID", "宛名", "宛先", "種類", "用途", "件名", "本文",
    "状態", "必要添付", "生成元",
)


def render_exports(
    *,
    current_drafts: Mapping[str, Draft],
    changed_drafts: Mapping[str, Draft],
    current_badges: Mapping[str, Any],
    changed_badges: Mapping[str, Any],
    revoked: Iterable[str],
    snapshot: Any,
    manifest: Mapping[str, Any],
    metrics: Any,
) -> bytes:
    """現行・変更分の下書きと名札、失効ID、監査用JSONを1つのZIPにする。"""
    output_manifest = dict(manifest)
    files: dict[str, bytes] = {}
    rows = _draft_rows(current_drafts, snapshot, manifest)
    files["drafts_current.csv"] = _csv_bytes(_DRAFT_CSV_HEADER, rows)
    # 差分は必ず現行版の部分集合にし、復元時の古い候補を出力しない。
    changed = {key: current_drafts[key] for key in changed_drafts if key in current_drafts}
    changed_rows = _draft_rows(changed, snapshot, manifest)
    files["drafts_changed.csv"] = _csv_bytes(_DRAFT_CSV_HEADER, changed_rows)

    omissions = list(_mapping_value(manifest, ("omissions",), ()))
    badge_warnings: dict[str, list[str]] = {}
    for label, badges in (("current", current_badges), ("changed", changed_badges)):
        content = badges.get("content", b"")
        pages = badges.get("pages", 0)
        extension = badges.get("extension", ".pdf")
        if extension not in (".pdf", ".html"):
            raise ValueError(f"名札の拡張子が不正です: {extension}")
        filename = f"badges_{label}{extension}"
        if not content or not pages:
            omissions.append({"file": filename, "reason": "名札対象が0件のため省略"})
        else:
            if not isinstance(content, bytes):
                raise TypeError("名札contentはbytesである必要があります")
            files[filename] = content
        warnings = list(badges.get("warnings", ()))
        if warnings:
            badge_warnings[label] = warnings

    # 現行版にあるIDを失効扱いにせず、重複も監査件数も一意にする。
    revoked_ids = sorted(set(revoked) - current_drafts.keys())
    files["revoked.csv"] = _csv_bytes(("失効ID",), ((key,) for key in revoked_ids))
    files["snapshot.json"] = _json_bytes(snapshot)
    files["metrics.json"] = _json_bytes(metrics)
    counts = dict(_mapping_value(manifest, ("counts",), {}))
    counts.update({
        "drafts_current": len(current_drafts),
        "drafts_changed": len(changed),
        "revoked": len(revoked_ids),
    })
    output_manifest.update({
        "files": list(files) + ["manifest.json"],
        "counts": counts,
        "omissions": omissions,
        "badge_warnings": badge_warnings,
    })
    files["manifest.json"] = _json_bytes(output_manifest)

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for filename, content in files.items():
            bundle.writestr(filename, content)
    return archive.getvalue()


__all__ = ["build_drafts", "render_exports"]
