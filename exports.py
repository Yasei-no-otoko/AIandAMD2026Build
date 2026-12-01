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
from schemas import Audience, Draft, Event, MailType, Recipient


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


def _without_honorific(value: str | None) -> str:
    name = (value or "").strip()
    while name.endswith(("様", "御中")):
        name = name[:-2 if name.endswith("御中") else -1].rstrip()
    return name


def _recipient_lines(recipient: Recipient) -> list[str]:
    """会社宛と個人宛を分け、入力由来の敬称や外側の空白を重ねない。"""
    name = _without_honorific(recipient.name)
    company = _without_honorific(recipient.company_name)
    if recipient.participant_id:
        return [line for line in (company, f"{name} 様" if name else "") if line]
    if not company:
        company = name
        name = ""
    if name and name != company:
        return [f"{company} 御中" if company else "", f"{name} 様"]
    return [f"{company} 御中" if company else ""]


def build_drafts(
    event: Event,
    recipients: Iterable[Recipient],
    message_parts: Mapping[str, Any],
) -> dict[str, Draft]:
    """対象判定済みの受取人へ、固定テンプレートで確定値を差し込む。"""
    template = _MAIL_ENV.get_template("email.j2")
    event_context = {
        "event_name": event.event_name,
        "event_datetime": (
            f"{_datetime_label(event.start_at)}～{_datetime_label(event.end_at)}"
        ),
        "venue": event.venue,
        "items_to_bring": "、".join(event.items_to_bring),
        "dress_code": event.dress_code,
        "submission_deadline": _date_label(event.submission_deadline),
        "reminder_due": _date_label(event.reminder_due),
        "reminder_overdue": event.effective_as_of.date() > event.reminder_due,
        "attachment_names": event.attachment_names,
        "organizer_name": event.organizer_name,
        "contact_department": event.contact_department,
        "contact_email": event.contact_email,
        "contact_hours": event.contact_hours,
    }
    drafts: dict[str, Draft] = {}
    for recipient in recipients:
        key = recipient.key_for(event.event_id)
        if key is None:
            continue
        mail_type = MailType(recipient.mail_type)
        # 会社向け催促にはaudienceがないため、外部向けの文面部品を使う。
        audience = recipient.audience or Audience.PARTNER
        part = _message_part(message_parts, audience, mail_type)
        subject_fragment = _part_text(part, "subject_fragment")
        opening = _part_text(part, "opening")
        closing = _part_text(part, "closing")
        body = template.render(
            **event_context,
            mail_type=mail_type.value,
            recipient_lines=_recipient_lines(recipient),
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
            subject=f"{event.event_name} {subject_fragment}",
            body=body,
            status="ready" if address_confirmed else "address_needs_review",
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
            draft.subject,
            draft.body,
            draft.status,
            unprovided_attachments,
            source,
        ])
    return rows


_DRAFT_CSV_HEADER = (
    "出力ID", "宛先区分", "対象ID", "宛名", "宛先", "種類", "件名", "本文",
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
    changed = {
        key: draft for key, draft in changed_drafts.items() if key in current_drafts
    }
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
