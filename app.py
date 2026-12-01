"""パートナー会事務局アシスタントのStreamlit画面。

モデルへ渡すのは一般化した目的・文体だけ。宛先選定・日付差込・ID比較は
このアプリ側で行い、生成候補は全件成功するまで確定版へ反映しない。
"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from import_adapter import (
    apply_company_supplementals, import_event, import_roster,
)
from schemas import (
    Attendance, Audience, ChangeSet, Company, Draft, Event, MailType,
    OutputRecord, Participant, RSVP, SubmissionStatus,
)

BASE = Path(__file__).resolve().parent
DEMO = BASE / "demo" / "provided" / "data"
TOKYO = ZoneInfo("Asia/Tokyo")
AUDIENCE_LABELS = {
    Audience.PARTNER: "パートナー", Audience.EMPLOYEE: "社員",
    Audience.MANAGER: "部長", Audience.SPEAKER: "登壇者",
}
AUDIENCE_REVERSE = {label: value for value, label in AUDIENCE_LABELS.items()}
RSVP_LABELS = {RSVP.UNKNOWN: "未回答", RSVP.CONFIRMED: "出席", RSVP.DECLINED: "欠席"}
SUBMISSION_LABELS = {
    SubmissionStatus.MISSING: "未提出", SubmissionStatus.SUBMITTED: "提出済",
    SubmissionStatus.NOT_REQUIRED: "提出不要",
}
ATTENDANCE_LABELS = {Attendance.UNKNOWN: "未確認", Attendance.ATTENDED: "参加", Attendance.ABSENT: "不参加"}
MAIL_LABELS = {
    MailType.INVITATION: "案内", MailType.ATTENDANCE_CHECK: "出席確認",
    MailType.REMINDER: "未提出催促", MailType.THANKS: "御礼",
}
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
PURPOSES = ("パートナーとの継続的な関係構築", "社内関係者への実務連絡", "登壇・交流を通じた情報共有")
TONES = ("丁寧・簡潔", "要点中心", "協力への謝意を重視")
SESSION_DEFAULTS: dict[str, Any] = {
    "editing": None, "committed": None, "previous_committed": None,
    "zip_bytes": None, "zip_name": None, "message_cache": {},
    "candidate": None, "last_error": None, "metrics": {}, "attachments": {},
}


def init_state() -> None:
    for key, value in SESSION_DEFAULTS.items():
        if key not in st.session_state:
            st.session_state[key] = deepcopy(value)


def company_id_for(name: str) -> str:
    return "C-" + sha256(name.encode("utf-8")).hexdigest()[:10]


def load_inputs(csv_source: Any, event_source: Any, *, keep_supplementals: bool = True) -> None:
    """入力は編集中状態だけを置き換え、確定版やZIPを壊さない。"""
    result = import_roster(csv_source)
    old = st.session_state.editing
    old_event = old.get("event") if old else None
    if event_source is None and old_event is not None:
        # 名簿差替えで、画面の開催日時・会場・連絡先をデモ値へ戻さない。
        event = old_event
    else:
        event = import_event(
            event_source if event_source is not None else (DEMO / "event.json"),
            event_id=old_event.event_id if old_event else "event-2027-partner-kai",
            as_of=old_event.as_of if old_event else None,
            purpose=old_event.purpose if old_event else PURPOSES[0],
        )
    companies: tuple[Company, ...] = tuple(old.get("companies", ())) if keep_supplementals and old else ()
    participants = apply_company_supplementals(result.participants, companies)
    if keep_supplementals and old:
        # 会社補助表に加え、会社未登録でも保存できる参加者ID単位の確認結果を継承。
        previous_people = {p.participant_id: p for p in old.get("participants", ())}
        participants = tuple(
            replace(p,
                    actual_attendance=previous_people[p.participant_id].actual_attendance,
                    excluded=previous_people[p.participant_id].excluded)
            if p.participant_id in previous_people else p
            for p in participants
        )
    known_names = {alias for company in companies for alias in (company.company_name, *company.aliases)}
    names = sorted({p.company_name for p in participants})
    companies = companies + tuple(
        Company(name, company_id=company_id_for(name))
        for name in names if name not in known_names
    )
    st.session_state.editing = {
        "event": event, "participants": participants, "companies": companies,
        "validation": result, "source_label": f"{result.row_count}行を取込済み",
        "tone": old.get("tone", TONES[0]) if old else TONES[0],
        "send_absence_report": (
            old.get("send_absence_report", False)
            if old and keep_supplementals else False
        ),
    }
    st.session_state.candidate = None
    st.session_state.last_error = None
    # 新入力時だけ既存キーの表を初期化する。確定版には触れない。
    for key in ("roster_editor", "company_editor", "as_of_date_input", "as_of_time_input", "purpose_select", "tone_select", "absence_report_checkbox"):
        st.session_state.pop(key, None)


def _enum_value(value: Any) -> Any:
    return value.value if hasattr(value, "value") else value


def participant_to_dict(row: Participant) -> dict[str, Any]:
    values = asdict(row)
    values.update(audience=row.audience.value, rsvp=row.rsvp.value,
                  submission_status=row.submission_status.value,
                  actual_attendance=row.actual_attendance.value)
    return values


def company_to_dict(row: Company) -> dict[str, Any]:
    return {
        "company_name": row.company_name, "company_id": row.company_id,
        "aliases": list(row.aliases), "contact_name": row.contact_name,
        "contact_email": row.contact_email,
        "submission_status": _enum_value(row.submission_status),
        "not_required": row.not_required,
        "actual_attendance": {k: v.value for k, v in row.actual_attendance.items()},
    }


def event_to_dict(event: Event) -> dict[str, Any]:
    return {
        "event_id": event.event_id, "event_name": event.event_name,
        "start_at": event.start_at.isoformat(), "end_at": event.end_at.isoformat(),
        "venue": event.venue, "organizer_name": event.organizer_name,
        "contact_email": event.contact_email, "contact_department": event.contact_department,
        "contact_hours": event.contact_hours, "items_to_bring": list(event.items_to_bring),
        "dress_code": event.dress_code, "submission_deadline": event.submission_deadline.isoformat(),
        "reminder_due": event.reminder_due.isoformat(),
        "roster_freeze_date": event.roster_freeze_date.isoformat(),
        "attachment_names": list(event.attachment_names),
        "as_of": event.as_of.isoformat() if event.as_of else None,
        "purpose": event.purpose,
    }


def editing_snapshot() -> dict[str, Any]:
    data = st.session_state.editing
    committed = st.session_state.committed
    return {
        "schema_version": 1, "event": event_to_dict(data["event"]),
        "companies": [company_to_dict(c) for c in data["companies"]],
        "participants": [participant_to_dict(p) for p in data["participants"]],
        "message_parts": {k: v.model_dump(mode="json") for k, v in st.session_state.message_cache.items()},
        "version": committed["version"] if committed else 0,
        "tone": data["tone"],
        "send_absence_report": data.get("send_absence_report", False),
        "accepted": committed_snapshot(committed) if committed else None,
    }


def committed_snapshot(committed: dict[str, Any]) -> dict[str, Any]:
    """旧版の再計算に必要な型付き入力と指紋だけを保存し、raw draft/bytesは保存しない。"""
    return {
        "event": event_to_dict(committed["event"]),
        "companies": [company_to_dict(c) for c in committed["companies"]],
        "participants": [participant_to_dict(p) for p in committed["participants"]],
        "message_parts": accepted_parts_payload(committed["message_parts"]),
        "output_fingerprints": {key: output_fingerprint(record) for key, record in committed["records"].items()},
        "version": committed["version"], "model_id": committed["model_id"],
        "generation_source": committed["generation_source"], "created_at": committed["created_at"],
        "tone": committed["tone"], "source_label": committed["source_label"],
        "email_template_version": committed.get("email_template_version", 1),
        "send_absence_report": committed.get("send_absence_report", False),
    }


def snapshot_for_committed(committed: dict[str, Any]) -> dict[str, Any]:
    payload = editing_snapshot()
    payload["version"] = committed["version"]
    payload["accepted"] = committed_snapshot(committed)
    return payload


def snapshot_bytes() -> bytes:
    return json.dumps(editing_snapshot(), ensure_ascii=False, indent=2).encode("utf-8")


def decode_event(e: dict[str, Any]) -> Event:
    required = {"event_id", "event_name", "start_at", "end_at", "venue", "organizer_name",
                "contact_email", "contact_department", "contact_hours", "items_to_bring",
                "dress_code", "submission_deadline", "reminder_due", "roster_freeze_date",
                "attachment_names", "as_of", "purpose"}
    if set(e) != required:
        raise ValueError("開催概要の項目を検証できません")
    event = Event(
        event_id=e["event_id"], event_name=e["event_name"], start_at=datetime.fromisoformat(e["start_at"]),
        end_at=datetime.fromisoformat(e["end_at"]), venue=e["venue"], organizer_name=e["organizer_name"],
        contact_email=e["contact_email"], contact_department=e["contact_department"],
        contact_hours=e["contact_hours"], items_to_bring=tuple(e["items_to_bring"]), dress_code=e["dress_code"],
        submission_deadline=date.fromisoformat(e["submission_deadline"]), reminder_due=date.fromisoformat(e["reminder_due"]),
        roster_freeze_date=date.fromisoformat(e["roster_freeze_date"]), attachment_names=tuple(e["attachment_names"]),
        as_of=datetime.fromisoformat(e["as_of"]) if e["as_of"] else None, purpose=e["purpose"],
    )
    if event.end_at <= event.start_at:
        raise ValueError("開催終了日時が不正です")
    return event


def decode_participants(values: list[dict[str, Any]]) -> tuple[Participant, ...]:
    required = {"participant_id", "company_name", "department", "title", "name", "name_kana", "email",
                "audience", "source_badge_type", "rsvp", "submission_status", "updated_at", "notes",
                "company_id", "actual_attendance", "excluded", "raw"}
    result = []
    for p in values:
        if set(p) != required:
            raise ValueError("参加者の項目または型を検証できません")
        result.append(Participant(
            participant_id=p["participant_id"], company_name=p["company_name"], department=p["department"],
            title=p["title"], name=p["name"], name_kana=p["name_kana"], email=p["email"],
            audience=Audience(p["audience"]), source_badge_type=p["source_badge_type"], rsvp=RSVP(p["rsvp"]),
            submission_status=SubmissionStatus(p["submission_status"]), updated_at=p["updated_at"], notes=p["notes"],
            company_id=p["company_id"], actual_attendance=Attendance(p["actual_attendance"]),
            excluded=p["excluded"] if type(p["excluded"]) is bool else (_ for _ in ()).throw(ValueError("除外は真偽値です")),
            raw=p["raw"],
        ))
    return tuple(result)


def decode_companies(values: list[dict[str, Any]]) -> tuple[Company, ...]:
    required = {"company_name", "company_id", "aliases", "contact_name", "contact_email",
                "submission_status", "not_required", "actual_attendance"}
    result = []
    for c in values:
        if set(c) != required or type(c["not_required"]) is not bool:
            raise ValueError("会社補助情報の項目または型を検証できません")
        result.append(Company(
            company_name=c["company_name"], company_id=c["company_id"], aliases=tuple(c["aliases"]),
            contact_name=c["contact_name"], contact_email=c["contact_email"],
            submission_status=SubmissionStatus(c["submission_status"]) if c["submission_status"] else None,
            not_required=c["not_required"], actual_attendance={k: Attendance(v) for k, v in c["actual_attendance"].items()},
        ))
    return tuple(result)


def restore_snapshot(content: bytes) -> None:
    """型→業務検証→確定出力の再構築→指紋照合まで成功してから状態へ反映。"""
    from llm import AudienceGeneration
    from rules import validate_inputs
    raw = json.loads(content.decode("utf-8-sig"))
    expected = {"schema_version", "event", "companies", "participants", "message_parts", "version", "tone", "accepted"}
    if not expected <= set(raw) or set(raw) - expected - {"send_absence_report"}:
        raise ValueError("未対応のスナップショット形式です")
    if raw["schema_version"] != 1 or type(raw["version"]) is not int:
        raise ValueError("未対応のスナップショット形式です")
    send_absence_report = raw.get("send_absence_report", False)
    if type(send_absence_report) is not bool:
        raise ValueError("開催報告オプションは真偽値である必要があります")
    if raw["tone"] not in TONES:
        raise ValueError("文体の値が不正です")
    event = decode_event(raw["event"])
    participants = decode_participants(raw["participants"])
    companies = decode_companies(raw["companies"])
    input_validation = validate_inputs(event, companies, participants)
    if input_validation.errors:
        raise ValueError("入力スナップショットに業務エラーがあります")
    cache = {key: AudienceGeneration.model_validate(value) for key, value in raw["message_parts"].items()}
    restored_committed = None
    accepted = raw["accepted"]
    if accepted is not None:
        required = {"event", "companies", "participants", "message_parts", "output_fingerprints", "version",
                    "model_id", "generation_source", "created_at", "tone", "source_label"}
        optional = {"email_template_version", "send_absence_report"}
        if not required <= set(accepted) or set(accepted) - required - optional:
            raise ValueError("確定版の監査項目が不正です")
        if type(accepted["version"]) is not int or accepted["version"] < 1:
            raise ValueError("確定版の監査項目が不正です")
        email_template_version = accepted.get("email_template_version", 1)
        accepted_absence_report = accepted.get("send_absence_report", False)
        if email_template_version == 1 and accepted_absence_report:
            raise ValueError("旧メールテンプレート版では開催報告オプションを使用できません")
        if (type(email_template_version) is not int or email_template_version not in (1, 2)
                or type(accepted_absence_report) is not bool):
            raise ValueError("メールテンプレート版または開催報告オプションが不正です")
        if accepted["version"] != raw["version"] or accepted["generation_source"] not in {"実モデル生成", "実生成キャッシュ"}:
            raise ValueError("確定版の版数または生成元が不正です")
        base_event = decode_event(accepted["event"])
        base_people = decode_participants(accepted["participants"])
        base_companies = decode_companies(accepted["companies"])
        if validate_inputs(base_event, base_companies, base_people).errors:
            raise ValueError("確定版の業務検証に失敗しました")
        parts = decode_accepted_parts(accepted["message_parts"])
        records, drafts = materialize_outputs(
            base_event, base_companies, base_people, parts,
            send_absence_report=accepted_absence_report,
            email_template_version=email_template_version,
        )
        compatible_records = restore_compatible_output_records(records, accepted["output_fingerprints"])
        if compatible_records is None:
            raise ValueError("確定版の出力指紋が再構築結果と一致しません")
        records = compatible_records
        from render import render_badges
        current_art = render_badges(badge_rows(base_event, base_companies, base_people), title="参加証")
        empty_art = render_badges([], title="再印刷分")
        restored_committed = {
            "event": base_event, "participants": base_people, "companies": base_companies,
            "records": records, "drafts": drafts, "message_parts": parts,
            "changes": ChangeSet(unchanged=tuple(sorted(records))), "badge_specs": {},
            "version": accepted["version"], "created_at": accepted["created_at"], "source_label": accepted["source_label"],
            "badge_current": current_art, "badge_changed": empty_art, "model_id": accepted["model_id"],
            "tone": accepted["tone"], "generation_source": accepted["generation_source"],
            "email_template_version": email_template_version,
            "send_absence_report": accepted_absence_report,
        }
        # キャッシュキーを復元して、名簿だけの次回変更を追加推論0で処理する。
        for audience in Audience:
            key = cache_key_for_restored(accepted["model_id"], audience, base_event, accepted["tone"])
            cache[key] = AudienceGeneration(audience=audience.value, messages=parts[audience.value])
    st.session_state.editing = {"event": event, "participants": participants, "companies": companies,
                                "validation": input_validation, "source_label": "スナップショット復元", "tone": raw["tone"],
                                "send_absence_report": send_absence_report}
    st.session_state.message_cache = cache
    st.session_state.committed = restored_committed
    st.session_state.previous_committed = None
    st.session_state.zip_bytes = st.session_state.zip_name = st.session_state.candidate = None
    st.session_state.metrics = {"api_calls": 0, "message_reuse": True, "restored": True, "response_metadata": {}}
    st.session_state.last_error = None
    for key in ("roster_editor", "company_editor", "draft_preview_select", "mail_type_preview_select",
                "as_of_date_input", "as_of_time_input", "purpose_select", "tone_select", "absence_report_checkbox"):
        st.session_state.pop(key, None)


# === 公開APIとの統合（型付き文面・宛先・名札・ZIP） ===


def cache_key_for(audience: Audience, model_id: str, *, event: Event | None = None, tone: str | None = None) -> str:
    from llm import PROMPT_VERSION, cache_key
    data = st.session_state.editing
    selected_event = event or data["event"]
    return cache_key(model_id, PROMPT_VERSION, audience.value, selected_event.purpose, tone or data["tone"])


def cache_key_for_restored(model_id: str, audience: Audience, event: Event, tone: str) -> str:
    from llm import PROMPT_VERSION, cache_key
    return cache_key(model_id, PROMPT_VERSION, audience.value, event.purpose, tone)


def accepted_parts_from_cache(cache: dict[str, Any], event: Event, tone: str, model_id: str) -> dict[str, Any]:
    parts = {}
    for audience in Audience:
        value = cache.get(cache_key_for(audience, model_id, event=event, tone=tone))
        if value is None:
            raise ValueError(f"{AUDIENCE_LABELS[audience]}の確定文面がありません")
        parts[audience.value] = value.messages.model_copy(deep=True)
    return parts


def accepted_parts_payload(parts: dict[str, Any]) -> dict[str, Any]:
    return {audience: value.model_dump(mode="json") for audience, value in parts.items()}


def decode_accepted_parts(raw: dict[str, Any]) -> dict[str, Any]:
    from llm import AudienceMessages
    if set(raw) != {audience.value for audience in Audience}:
        raise ValueError("確定文面には4区分すべてが必要です")
    return {audience: AudienceMessages.model_validate(value) for audience, value in raw.items()}


def output_fingerprint(record: OutputRecord) -> str:
    content = json.dumps(record.payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=lambda value: _enum_value(value))
    return sha256(content.encode("utf-8")).hexdigest()


def restore_compatible_output_records(
    records: Mapping[str, OutputRecord], expected: Mapping[str, str]
) -> dict[str, OutputRecord] | None:
    """新形式を優先し、一致した側のrecordsを返す。旧形式もmail和其他項目は厳密に照合する。"""
    if {key: output_fingerprint(record) for key, record in records.items()} == expected:
        return dict(records)
    legacy = {}
    for key, record in records.items():
        if record.kind != "badge":
            legacy[key] = record
            continue
        role = record.payload.get("dept_title", "")
        payload = {name: value for name, value in record.payload.items() if name != "dept_title"}
        if role and isinstance(payload.get("line1"), str):
            suffix = f"\n{role}"
            if payload["line1"].endswith(suffix):
                payload["line1"] = payload["line1"][:-len(suffix)]
        legacy[key] = replace(record, payload=payload)
    if {key: output_fingerprint(record) for key, record in legacy.items()} == expected:
        return legacy
    return None


def output_fingerprints_match(
    records: Mapping[str, OutputRecord], expected: Mapping[str, str]
) -> bool:
    """新形式を優先し、役職追加前の確定版も旧指紋として照合する。"""
    return restore_compatible_output_records(records, expected) is not None


def badge_specification() -> dict[str, Any]:
    return json.loads((BASE / "demo" / "provided" / "badge" / "badge_spec.json").read_text(encoding="utf-8"))


def materialize_outputs(event: Event, companies: tuple[Company, ...], participants: tuple[Participant, ...],
                        message_parts: dict[str, Any], *,
                        send_absence_report: bool = False,
                        email_template_version: int = 2) -> tuple[dict[str, OutputRecord], dict[str, Draft]]:
    """実際にCSVへ出るto/subject/bodyだけをメールの変更fingerprintsに使う。"""
    from exports import build_drafts
    from rules import build_output_records, select_recipients
    if type(send_absence_report) is not bool:
        raise TypeError("send_absence_report は真偽値である必要があります")
    recipients = [recipient for kind in MailType
                  for recipient in select_recipients(
                      event, companies, participants, kind,
                      send_absence_report=send_absence_report,
                  )]
    drafts = build_drafts(
        event, recipients, message_parts,
        email_template_version=email_template_version,
        send_absence_report=send_absence_report,
    )
    records = build_output_records(
        event, companies, participants, badge_specification(),
        send_absence_report=send_absence_report,
    )
    for key, draft in drafts.items():
        if key not in records:
            raise ValueError(f"宛先と出力指紋のキーが一致しません: {key}")
        # モデルID・表示ラベル・行順・更新日時を混ぜず、差替えが必要な内容だけを比較。
        records[key] = replace(records[key], payload={
            "to": draft.to, "subject": draft.subject, "body": draft.body, "status": draft.status,
        })
    return records, drafts


def badge_rows(event: Event, companies: tuple[Company, ...], participants: tuple[Participant, ...],
               selected_keys: set[str] | None = None) -> list[dict[str, object]]:
    from rules import build_badge_specs
    by_id = {p.participant_id: p for p in participants}
    rows = []
    for key, spec in build_badge_specs(event, companies, participants, badge_specification()).items():
        if selected_keys is not None and key not in selected_keys:
            continue
        p = by_id[spec.participant_id]
        rows.append({"参加者ID": p.participant_id, "参加区分": AUDIENCE_LABELS[p.audience],
                     "名札種別": spec.badge_type, "会社名": p.company_name, "部署": p.department,
                     "役職": p.title, "氏名": p.name})
    return rows


def safe_response_metadata(value: Any) -> dict[str, Any]:
    """区分別の監査値から本文・推論・接続秘密を含まない項目だけを残す。"""
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    if not isinstance(value, dict):
        return {}
    result = {}
    for audience, metadata in value.items():
        if audience not in {item.value for item in Audience}:
            continue
        if hasattr(metadata, "model_dump"):
            metadata = metadata.model_dump(mode="json")
        if not isinstance(metadata, dict):
            continue
        clean = {}
        if isinstance(metadata.get("request_id"), str):
            clean["request_id"] = metadata["request_id"]
        usage = metadata.get("usage")
        if hasattr(usage, "model_dump"):
            usage = usage.model_dump(mode="json")
        if isinstance(usage, dict):
            clean["usage"] = {key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                              if isinstance(usage.get(key), int) and not isinstance(usage[key], bool) and usage[key] >= 0}
        if clean:
            result[audience] = clean
    return result


def generate_candidate() -> None:
    """全部の検証・生成・描画・ZIPが成功した時だけ旧版を置き換える。"""
    import os
    import time as clock
    from exports import render_exports
    from llm import GenerationContext, generate_message_parts
    from render import render_badges
    from rules import diff_outputs, validate_inputs
    started = clock.perf_counter()
    data = st.session_state.editing
    model_id = os.getenv("AIAND_MODEL", "moonshotai/kimi-k3.1-pro")
    work_cache = deepcopy(st.session_state.message_cache)
    old = st.session_state.committed
    try:
        validation = validate_inputs(data["event"], data["companies"], data["participants"])
        if validation.errors:
            raise ValueError("必須入力エラーがあります。入力タブを確認してください")
        for field_name, label, enum_type in (
            ("audience", "参加区分", Audience), ("rsvp", "出欠", RSVP),
            ("submission_status", "提出状況", SubmissionStatus),
        ):
            if any(not isinstance(getattr(person, field_name), enum_type) for person in data["participants"]):
                raise ValueError(f"不明な{label}があります。『取込・確認』タブの赤字行を修正してください")
        if data["event"].purpose not in PURPOSES or data["tone"] not in TONES:
            raise ValueError("モデルには一般化した目的・文体の選択肢だけを渡せます")
        result = generate_message_parts(
            GenerationContext(event_description=f"イベントの目的: {data['event'].purpose}\n文体: {data['tone']}"),
            cache=work_cache, model_id=model_id, purpose=data["event"].purpose, tone=data["tone"],
        )
        # 失敗しても有効な部分成功分だけは次回に再利用できる。旧確定版は差し替えない。
        st.session_state.message_cache = work_cache
        if not result.complete:
            details = " / ".join(f"{a}: {f.detail}" for a, f in result.failures.items())
            raise RuntimeError("全区分が成功していないため未確定です。" + details)
        parts = accepted_parts_from_cache(work_cache, data["event"], data["tone"], model_id)
        records, drafts = materialize_outputs(
            data["event"], data["companies"], data["participants"], parts,
            send_absence_report=data.get("send_absence_report", False),
            email_template_version=2,
        )
        changes = diff_outputs(old["records"], records) if old else ChangeSet(added=tuple(sorted(records)))
        from rules import build_badge_specs
        specs = build_badge_specs(data["event"], data["companies"], data["participants"], badge_specification())
        current_art = render_badges(badge_rows(data["event"], data["companies"], data["participants"]), title="参加証")
        changed_keys = set(changes.added) | set(changes.updated)
        changed_badge_keys = {key for key in changed_keys if key in specs}
        changed_art = render_badges(
            badge_rows(data["event"], data["companies"], data["participants"], changed_badge_keys), title="再印刷分")
        changed_drafts = {key: drafts[key] for key in sorted(changed_keys) if key in drafts}
        candidate = {
            "event": deepcopy(data["event"]), "participants": deepcopy(data["participants"]),
            "companies": deepcopy(data["companies"]), "records": records, "drafts": drafts,
            "message_parts": parts, "changes": changes, "badge_specs": specs,
            "version": (old["version"] + 1) if old else 1, "created_at": datetime.now(TOKYO).isoformat(),
            "source_label": data["source_label"], "badge_current": current_art, "badge_changed": changed_art,
            "model_id": model_id, "tone": data["tone"],
            "email_template_version": 2,
            "send_absence_report": data.get("send_absence_report", False),
            "generation_source": "実生成キャッシュ" if result.api_calls == 0 else "実モデル生成",
        }
        metrics = {"elapsed_seconds": round(clock.perf_counter() - started, 3),
                   "api_calls": result.api_calls, "cache_hits": result.cache_hits,
                   "additional_attempts": result.additional_attempts,
                   "message_reuse": result.api_calls == 0,
                   "response_metadata": safe_response_metadata(getattr(result, "response_metadata", None))}
        snapshot = snapshot_for_committed(candidate)
        manifest = {"version": candidate["version"], "created_at": candidate["created_at"],
                    "generation_source": candidate["generation_source"], "required_attachments": list(data["event"].attachment_names),
                    "counts": {"added": len(changes.added), "updated": len(changes.updated),
                               "revoked": len(changes.revoked), "unchanged": len(changes.unchanged)}}
        zip_content = render_exports(current_drafts=drafts, changed_drafts=changed_drafts,
            current_badges=current_art, changed_badges=changed_art, revoked=changes.revoked,
            snapshot=snapshot, manifest=manifest, metrics=metrics)
    except Exception as exc:
        # work_cacheを含む未確定候補を破棄。旧records/drafts/ZIPは一切変更しない。
        st.session_state.last_error = str(exc)
        st.session_state.candidate = None
        return
    if old:
        st.session_state.previous_committed = old
    st.session_state.message_cache = work_cache
    st.session_state.committed = candidate
    st.session_state.candidate = None
    st.session_state.zip_bytes = zip_content
    st.session_state.zip_name = f"event_outputs_v{candidate['version']}.zip"
    st.session_state.metrics = metrics
    st.session_state.last_error = None


# === 画面コンポーネント ===


def roster_frame(participants: tuple[Participant, ...]) -> pd.DataFrame:
    return pd.DataFrame([{
        "参加者ID": p.participant_id, "会社名": p.company_name, "部署": p.department,
        "役職": p.title, "氏名": p.name, "氏名カナ": p.name_kana, "メールアドレス": p.email,
        "参加区分": AUDIENCE_LABELS.get(p.audience, str(p.audience)),
        "名札種別": p.source_badge_type, "出欠": RSVP_LABELS.get(p.rsvp, str(p.rsvp)),
        "提出状況": SUBMISSION_LABELS.get(p.submission_status, str(p.submission_status)),
        "実参加": ATTENDANCE_LABELS.get(p.actual_attendance, "未確認"), "除外": p.excluded,
        "更新日時": p.updated_at, "備考": p.notes,
    } for p in participants])


def update_roster_from_editor(edited: pd.DataFrame) -> None:
    old = st.session_state.editing["participants"]
    by_id = {p.participant_id: p for p in old}
    updated = []
    for row in edited.to_dict("records"):
        participant_id = str(row["参加者ID"])
        if participant_id not in by_id:
            raise ValueError("既存の参加者IDは変更できません。再取込で新しいIDを扱ってください")
        p = by_id[participant_id]
        attendance_rsvp = {v: k for k, v in RSVP_LABELS.items()}[row["出欠"]]
        attendance_actual = {v: k for k, v in ATTENDANCE_LABELS.items()}[row["実参加"]]
        raw = dict(p.raw)
        raw.update({"会社名": row["会社名"], "部署": row["部署"], "役職": row["役職"],
                    "氏名": row["氏名"], "氏名カナ": row["氏名カナ"], "メールアドレス": row["メールアドレス"],
                    "参加区分": row["参加区分"], "名札種別": row["名札種別"], "出欠": row["出欠"],
                    "提出状況": row["提出状況"], "更新日時": row["更新日時"], "備考": row["備考"]})
        updated.append(replace(p, company_name=row["会社名"] or "", department=row["部署"] or "",
            title=row["役職"] or "", name=row["氏名"] or "", name_kana=row["氏名カナ"] or "",
            email=row["メールアドレス"] or "", audience=AUDIENCE_REVERSE[row["参加区分"]],
            source_badge_type=row["名札種別"] or "", rsvp=attendance_rsvp,
            submission_status={v: k for k, v in SUBMISSION_LABELS.items()}[row["提出状況"]],
            actual_attendance=attendance_actual, excluded=bool(row["除外"]),
            updated_at=row["更新日時"] or "", notes=row["備考"] or "", raw=raw))
    if len(updated) != len(old) or len({p.participant_id for p in updated}) != len(old):
        raise ValueError("参加者の行数・ID集合が変わっています。ID保護のため編集を確定しません")
    st.session_state.editing["participants"] = tuple(updated)


def company_frame(companies: tuple[Company, ...]) -> pd.DataFrame:
    return pd.DataFrame([{
        "会社ID": c.company_id or "", "会社名": c.company_name, "別名": " / ".join(c.aliases),
        "代表者": c.contact_name or "", "代表メール": c.contact_email or "",
        "提出状況": SUBMISSION_LABELS.get(c.effective_submission_status, "個別名簿に従う"),
        "提出不要": c.not_required,
    } for c in companies])


def update_companies_from_editor(edited: pd.DataFrame) -> None:
    old = {c.company_name: c for c in st.session_state.editing["companies"]}
    result = []
    for row in edited.to_dict("records"):
        name = row["会社名"]
        if name not in old or row["会社ID"] != (old[name].company_id or ""):
            raise ValueError("会社IDは保護されています。会社名の変更は名簿側で行ってください")
        c = old[name]
        status_label = row["提出状況"]
        status = {v: k for k, v in SUBMISSION_LABELS.items()}.get(status_label)
        result.append(replace(c, aliases=tuple(x.strip() for x in (row["別名"] or "").split(" / ") if x.strip()),
            contact_name=row["代表者"] or None, contact_email=row["代表メール"] or None,
            submission_status=status, not_required=bool(row["提出不要"])))
    # 会社表の再適用前に、ID単位で明示した実参加を保持する。
    previous = {p.participant_id: p for p in st.session_state.editing["participants"]}
    st.session_state.editing["companies"] = tuple(result)
    st.session_state.editing["participants"] = apply_company_supplementals(
        st.session_state.editing["participants"], tuple(result))
    st.session_state.editing["participants"] = tuple(
        replace(p, actual_attendance=previous[p.participant_id].actual_attendance)
        for p in st.session_state.editing["participants"])


def _sync_absence_report_option() -> None:
    """Widget callbacks run before sidebar serialization on the next script run."""
    data = st.session_state.editing
    if not data:
        return
    event = data["event"]
    enabled = event.effective_as_of > event.end_at
    value = bool(st.session_state.get("absence_report_checkbox", False)) if enabled else False
    st.session_state.absence_report_checkbox = value
    data["send_absence_report"] = value


def input_tab() -> None:
    st.subheader("①② 取込・入力と業務確認")
    col1, col2 = st.columns(2)
    if col1.button("提供v1を読み込む", key="load_demo_v1_button", width="stretch"):
        load_inputs(DEMO / "roster_v1.csv", DEMO / "event.json", keep_supplementals=False)
        st.rerun()
    if col2.button("提供v2に差し替える", key="load_demo_v2_button", width="stretch"):
        load_inputs(DEMO / "roster_v2.csv", None)
        st.rerun()
    if not st.session_state.editing:
        st.info("提供v1を読み込むか、左側からCSVと開催概要JSONをアップロードしてください。")
        return
    data = st.session_state.editing
    event: Event = data["event"]
    st.caption(data["source_label"] + "／編集内容を確定するまでは旧成功版を保持します")
    st.markdown("#### 基準時点とモデル文面の条件")
    as_of_date = st.date_input("基準日", value=event.effective_as_of.date(), key="as_of_date_input")
    as_of_time = st.time_input("基準時刻", value=event.effective_as_of.timetz().replace(tzinfo=None), key="as_of_time_input")
    purpose = st.selectbox("イベント目的（一般化した選択肢）", PURPOSES,
        index=PURPOSES.index(event.purpose) if event.purpose in PURPOSES else 0, key="purpose_select")
    tone = st.selectbox("文体", TONES, index=TONES.index(data["tone"]), key="tone_select")
    data["event"] = replace(event, as_of=datetime.combine(as_of_date, as_of_time, TOKYO), purpose=purpose)
    data["tone"] = tone
    after_event = data["event"].effective_as_of > data["event"].end_at
    if not after_event:
        st.session_state.absence_report_checkbox = False
        data["send_absence_report"] = False
    absence_report = st.checkbox(
        "実参加が欠席と確認済みの外部パートナーへ開催報告を作成（開催終了後のみ）",
        value=data.get("send_absence_report", False),
        disabled=not after_event,
        key="absence_report_checkbox",
        on_change=_sync_absence_report_option,
        help="予定RSVPの欠席や未確認からは推定しません。添付予定はありません。",
    )
    data["send_absence_report"] = absence_report if after_event else False
    with st.expander("開催概要の編集（日時変更だけではモデルを再生成しません）"):
        with st.form("event_details_form"):
            name = st.text_input("イベント名", event.event_name)
            venue = st.text_input("会場", event.venue)
            start_date = st.date_input("開催日", event.start_at.date())
            c1, c2 = st.columns(2)
            start_time = c1.time_input("開始", event.start_at.time())
            end_time = c2.time_input("終了", event.end_at.time())
            deadline = st.date_input("提出期限", event.submission_deadline)
            reminder_due = st.date_input("催促期限", event.reminder_due)
            freeze = st.date_input("名簿確定日", event.roster_freeze_date)
            contact_department = st.text_input("問合せ部署", event.contact_department)
            contact_email = st.text_input("問合せメール", event.contact_email)
            contact_hours = st.text_input("受付時間", event.contact_hours)
            if st.form_submit_button("開催概要を編集状態へ反映", key="event_details_apply_button"):
                update = replace(data["event"], event_name=name, venue=venue,
                    start_at=datetime.combine(start_date, start_time, TOKYO),
                    end_at=datetime.combine(start_date, end_time, TOKYO), submission_deadline=deadline,
                    reminder_due=reminder_due, roster_freeze_date=freeze, contact_department=contact_department,
                    contact_email=contact_email, contact_hours=contact_hours)
                if update.end_at <= update.start_at:
                    st.error("終了時刻は開始時刻より後にしてください")
                else:
                    data["event"] = update
                    st.rerun()
    st.markdown("#### 会社代表・別名対応")
    edited_companies = st.data_editor(company_frame(data["companies"]), key="company_editor",
        disabled=["会社ID", "会社名"], num_rows="fixed", width="stretch",
        column_config={"提出状況": st.column_config.SelectboxColumn(options=["個別名簿に従う", *SUBMISSION_LABELS.values()])})
    try:
        update_companies_from_editor(edited_companies)
    except (KeyError, TypeError, ValueError) as exc:
        st.error(f"セルの値を確認してください: {exc}")
    st.caption("会社の実績がなくても代表・別名を保存できます。先頭の個人を代表と自動認定しません。")
    st.markdown("#### 名簿（参加者IDは変更不可、行の追加・削除は再取込）")
    edited = st.data_editor(roster_frame(data["participants"]), key="roster_editor", width="stretch",
        disabled=["参加者ID"], num_rows="fixed", height=430,
        column_config={
            "参加区分": st.column_config.SelectboxColumn(options=list(AUDIENCE_REVERSE)),
            "出欠": st.column_config.SelectboxColumn(options=list(RSVP_LABELS.values())),
            "提出状況": st.column_config.SelectboxColumn(options=["未提出", "提出済"]),
            "実参加": st.column_config.SelectboxColumn(options=list(ATTENDANCE_LABELS.values())),
            "除外": st.column_config.CheckboxColumn(help="元行を削除せず出力対象外にします"),
        })
    try:
        update_roster_from_editor(edited)
    except (KeyError, TypeError, ValueError) as exc:
        st.error(f"セルの値を確認してください: {exc}")
    result = data["validation"]
    for issue in result.issues:
        (st.error if issue.severity.value == "error" else st.warning)(issue.message)
    st.caption(f"重複候補 {len(result.duplicate_groups)} 組は自動統合していません。対象外にする場合は名簿の『除外』を明示してください。")
    st.markdown("#### 添付ファイルの状態と入力テンプレート")
    attachment_files = st.file_uploader("実添付ファイル（この画面は送信しません）", accept_multiple_files=True,
        key="attachment_files_uploader")
    if st.button("添付状態を更新", key="attachment_register_button"):
        st.session_state.attachments = {f.name: f.getvalue() for f in attachment_files}
    for name in data["event"].attachment_names:
        st.write(f"{'✅ 入力あり・送信前確認' if name in st.session_state.attachments else '⚠️ 実ファイル未提供'} — {name}")
    template = io.StringIO()
    csv.writer(template, lineterminator="\n").writerow(("参加者ID", "会社名", "部署", "役職", "氏名", "氏名カナ", "メールアドレス", "参加区分", "名札種別", "出欠", "提出状況", "更新日時", "備考"))
    st.download_button("名簿入力CSVテンプレート", template.getvalue().encode("utf-8-sig"),
        "roster_template.csv", "text/csv", key="roster_template_download")


def build_undetermined_previews(event: Event, kind: MailType,
                                message_parts: dict[str, Any], *,
                                email_template_version: int = 2,
                                send_absence_report: bool = False) -> dict[str, Draft]:
    """画面だけの4区分プレビュー。確定出力とは別の、区分別仮IDを使う。"""
    from exports import build_drafts
    from schemas import Recipient
    return build_drafts(event, [Recipient(
        mail_type=kind, participant_id=f"__undetermined_preview_{audience.value}__",
        audience=audience, name=f"宛先未確定（{AUDIENCE_LABELS[audience]}）",
        company_name="", address_status="needs_review",
    ) for audience in Audience], message_parts,
        email_template_version=email_template_version,
        send_absence_report=send_absence_report)


def mail_tab() -> None:
    st.subheader("③ メール下書きの確認")
    committed = st.session_state.committed
    if not committed:
        st.info("入力後、『変更・出力』タブから一括生成してください。")
        return
    st.caption(f"確定済み v{committed['version']}／モデル固有の名簿や日付は送信していません")
    kind = st.selectbox("表示する種類", list(MAIL_LABELS), format_func=lambda x: MAIL_LABELS[x], key="mail_type_preview_select")
    selected_drafts = [draft for draft in committed["drafts"].values() if draft.mail_type == kind]
    rows = [{"種類": MAIL_LABELS[draft.mail_type], "用途": draft.usage or MAIL_LABELS[draft.mail_type],
             "宛先": "、".join(draft.to) or "宛先要確認",
             "件名": draft.subject, "状態": draft.status, "生成元": committed["generation_source"]}
            for draft in selected_drafts]
    st.dataframe(rows, width="stretch", hide_index=True)
    options = [draft.key for draft in selected_drafts]
    if not options:
        st.info("この時点の宛先対象は0件です。以下は実在者を宛先にしない、4区分の宛先未確定プレビューです。")
        previews = build_undetermined_previews(
            committed["event"], kind, committed["message_parts"],
            email_template_version=committed.get("email_template_version", 1),
            send_absence_report=committed.get("send_absence_report", False),
        )
        for preview in previews.values():
            with st.expander(f"{AUDIENCE_LABELS[preview.recipient.audience]}／{preview.subject}"):
                st.caption("宛先未確定・出力件数0件。確定出力IDには含めません。")
                st.text(preview.body)
        return
    selected = st.selectbox("本文プレビュー", options, key="draft_preview_select")
    draft = committed["drafts"][selected]
    st.markdown(f"**宛先:** `{'、'.join(draft.to) or '宛先要確認'}`  ")
    st.markdown(f"**件名:** {draft.subject}")
    st.text_area(
        "本文", draft.body, height=430, disabled=True,
        key=f"draft_body_preview_v{committed['version']}_{selected}",
    )
    if draft.status != "ready":
        st.warning("代表連絡先またはメール形式を確認してください。実送信は行いません。")


def badge_tab() -> None:
    st.subheader("③ 名札・席札の確認")
    committed = st.session_state.committed
    if not committed:
        st.info("一括生成後に、A4縦2×2の現行台紙を表示します。")
        return
    rows = [{"参加者ID": r.participant_id, "種別": r.badge_type, "表示1": r.payload["line1"], "表示2": r.payload["line2"]}
            for r in committed["records"].values() if r.kind == "badge"]
    count = pd.Series([row["種別"] for row in rows]).value_counts() if rows else pd.Series(dtype=int)
    st.write({name: int(count.get(name, 0)) for name in ("パートナー用", "社員用", "登壇者席用")})
    st.dataframe(rows, width="stretch", hide_index=True)
    art = committed["badge_current"]
    for warning in art.get("warnings", []):
        st.warning(warning)
    st.caption(f"{art.get('pages', 0)}ページ／100%・A4縦・種類別改ページ")
    if art.get("content"):
        ext = art["extension"]
        st.download_button("現行の名札・席札をダウンロード", art["content"], f"badges_current{ext}",
            "application/pdf" if ext == ".pdf" else "text/html", key="badge_current_download")
        if ext == ".html":
            st.caption("PDFを利用できないため同寸HTMLです。ブラウザ印刷で倍率100%・余白なしを確認してください。")


def business_diff(previous: tuple[Participant, ...], current: tuple[Participant, ...]):
    from rules import diff_rosters
    return diff_rosters(previous, current)


def pending_output_changes(data: dict[str, Any], committed: dict[str, Any]) -> ChangeSet:
    from rules import diff_outputs
    records, _ = materialize_outputs(
        data["event"], data["companies"], data["participants"], committed["message_parts"],
        send_absence_report=data.get("send_absence_report", False),
        email_template_version=2,
    )
    return diff_outputs(committed["records"], records)


def badge_change_counts(changes: ChangeSet, current: dict[str, OutputRecord], previous: dict[str, OutputRecord]) -> tuple[int, int, int]:
    return (sum(current[key].kind == "badge" for key in changes.added),
            sum(current[key].kind == "badge" for key in changes.updated),
            sum(previous[key].kind == "badge" for key in changes.revoked))


def output_tab() -> None:
    st.subheader("③④⑤ 生成・差分・ZIP")
    data = st.session_state.editing
    committed = st.session_state.committed
    if not data:
        st.info("先に入力を読み込んでください。")
        return
    if committed:
        st.success(f"表示中の成功出力: v{committed['version']}（{committed['created_at']}）")
        previous = st.session_state.previous_committed
        if previous:
            st.caption(f"1つ前の成功版 v{previous['version']} も、更新実行が失敗してもセッション内に保持されます。")
        roster_diff = business_diff(committed["participants"], data["participants"])
        pending = pending_output_changes(data, committed)
        pending_badges = badge_change_counts(pending, materialize_outputs(
            data["event"], data["companies"], data["participants"], committed["message_parts"],
            send_absence_report=data.get("send_absence_report", False), email_template_version=2)[0], committed["records"])
        st.info(f"未確定の名札差分（新規 / 更新 / 失効）: **{pending_badges[0]} / {pending_badges[1]} / {pending_badges[2]}**")
        if roster_diff.changes:
            st.markdown(f"**未確定の名簿差分（業務 {roster_diff.business_change_count} 件／更新日時 {len(roster_diff.timestamp_changes)} 件）**")
            st.dataframe([{"参加者ID": change.participant_id, "変更": change.change_type,
                           "項目": ", ".join(change.field_changes)} for change in roster_diff.changes], hide_index=True)
        elif committed["event"] != data["event"]:
            st.info("開催概要に未確定の変更があります。固定ブロックのみ再構築し、文面生成はキャッシュを使います。")
        else:
            st.info("未確定の名簿変更はありません。")
    st.write("一括生成は4区分×4種類の共通文面を生成し、変更・新規の出力だけを作り直します。名簿・日時変更での追加推論は0回です。")
    if st.button("一括生成 / 変更を確定", key="apply_generate_button", type="primary"):
        generate_candidate()
        if st.session_state.last_error:
            st.error(st.session_state.last_error)
        elif st.session_state.committed:
            st.success(f"v{st.session_state.committed['version']} を確定しました")
            st.rerun()
    if st.session_state.last_error:
        st.error("直近の失敗: " + st.session_state.last_error + "／旧版・旧ZIPは保持しています")
    if not committed:
        return
    changes: ChangeSet = committed["changes"]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("新規", len(changes.added))
    c2.metric("更新", len(changes.updated))
    c3.metric("失効", len(changes.revoked))
    c4.metric("変更なし", len(changes.unchanged))
    previous = st.session_state.previous_committed
    badge_counts = badge_change_counts(changes, committed["records"], previous["records"] if previous else {})
    st.caption(f"この確定版の名札差分（新規 / 更新 / 失効）: {badge_counts[0]} / {badge_counts[1]} / {badge_counts[2]}")
    if changes.revoked:
        st.warning("失効する旧出力IDです。ダウンロード済みの紙・PDFからは自動回収できないため差し替えてください。")
        st.code("\n".join(changes.revoked), language=None)
        st.checkbox("失効IDと差し替え対象を確認しました", key="revoked_confirmation_checkbox")
    st.markdown("**変更出力**")
    st.dataframe([{"出力キー": key, "状態": "新規"} for key in changes.added] +
                 [{"出力キー": key, "状態": "更新"} for key in changes.updated] +
                 [{"出力キー": key, "状態": "失効"} for key in changes.revoked], hide_index=True)
    if st.session_state.metrics.get("api_calls") == 0:
        st.caption("今回のModel API呼出し0回：保存済み文面を再利用しました")
    else:
        st.caption(f"今回のModel API呼出し: {st.session_state.metrics.get('api_calls', 0)} 回")
    st.json(st.session_state.metrics, expanded=False)
    if st.session_state.zip_bytes:
        names = zipfile.ZipFile(io.BytesIO(st.session_state.zip_bytes)).namelist()
        st.caption("ZIP内訳: " + "、".join(names))
        st.download_button("確定版ZIPをダウンロード", st.session_state.zip_bytes, st.session_state.zip_name,
            "application/zip", key="zip_download_button")


def sidebar() -> None:
    st.sidebar.header("ファイルと再開")
    roster = st.sidebar.file_uploader("参加者CSV（v1/v2）", type=["csv"], key="roster_csv_uploader")
    event = st.sidebar.file_uploader("開催概要JSON（省略時は現在のEventを維持）", type=["json"], key="event_json_uploader")
    if st.sidebar.button("アップロードを編集状態へ読み込む", key="load_uploaded_inputs_button"):
        if roster is None and event is None:
            st.sidebar.warning("CSVまたは開催概要JSONを選択してください")
        else:
            try:
                roster_source = roster.getvalue() if roster else (st.session_state.editing["participants"] and None)
                if roster is None and st.session_state.editing:
                    # CSV未選択のときは現在の名簿を維持し、Eventだけを読み替える。
                    load_inputs_from_current_roster(event.getvalue())
                elif roster_source is not None:
                    load_inputs(roster_source, event.getvalue() if event else None)
                else:
                    load_inputs(DEMO / "roster_v1.csv", event.getvalue() if event else None)
                st.rerun()
            except Exception as exc:
                st.sidebar.error(f"入力を検証できません: {exc}")
    if st.session_state.editing:
        try:
            content = snapshot_bytes()
        except (AttributeError, KeyError, TypeError, ValueError):
            st.sidebar.warning("未入力・不明な区分を修正するまでスナップショットは保存できません")
        else:
            st.sidebar.download_button("再開用入力スナップショット", content, "event_input_snapshot.json",
                "application/json", key="snapshot_download_button")
    snapshot = st.sidebar.file_uploader("検証済み入力スナップショット", type=["json"], key="snapshot_uploader")
    if st.sidebar.button("スナップショットを復元", key="snapshot_restore_button"):
        if snapshot is None:
            st.sidebar.warning("JSONを選択してください")
        else:
            try:
                restore_snapshot(snapshot.getvalue())
                st.sidebar.success("型検証済みの入力を復元しました")
                st.rerun()
            except Exception as exc:
                st.sidebar.error(f"復元を中止しました: {exc}")
    st.sidebar.caption("APIキーはsnapshot・画面へ出力しません。メール実送信も行いません。")
    with st.sidebar.expander("開発用接続設定"):
        import os
        st.write(f"モデルID: `{os.getenv('AIAND_MODEL', 'moonshotai/kimi-k3.1-pro')}`")
        st.caption("接続先の秘密値・キーは表示しません。AMD配備確認は接続証跡が必要です。")


def load_inputs_from_current_roster(event_source: bytes) -> None:
    """Eventだけの更新でもCSVへ一旦戻さず、補助表・除外・実参加を保持する。"""
    if not st.session_state.editing:
        raise ValueError("先にCSVを読み込んでください")
    old_event = st.session_state.editing["event"]
    new_event = import_event(event_source, event_id=old_event.event_id, as_of=old_event.as_of, purpose=old_event.purpose)
    st.session_state.editing["event"] = new_event
    st.session_state.candidate = None


def render_summary() -> None:
    """入力タブで反映した基準日時・名簿編集を、同じ実行内の概要表示に使う。"""
    data = st.session_state.editing
    committed = st.session_state.committed
    if data:
        if committed:
            badge_count = sum(record.kind == "badge" for record in committed["records"].values())
            accepted_summary = (f"v{committed['version']}（下書き{len(committed['drafts'])}件／名札{badge_count}枚／"
                                f"失効出力{len(committed['changes'].revoked)}件）")
        else:
            accepted_summary = "未生成"
        st.caption(f"編集中の基準日時: {data['event'].effective_as_of.isoformat()} ｜ 確定版: {accepted_summary}")
        participants = data["participants"]
        missing_companies = len({p.company_name for p in participants if p.submission_status == SubmissionStatus.MISSING})
        roster_diff = business_diff(committed["participants"], participants) if committed else None
        cols = st.columns(6)
        for col, label, value in zip(cols,
            ("取込行数", "ID数", "重複候補", "出席行数", "未提出会社候補", "未確定の業務変更"),
            (len(participants), len({p.participant_id for p in participants}), len(data["validation"].duplicate_groups),
             sum(p.rsvp == RSVP.CONFIRMED for p in participants), missing_companies,
             roster_diff.business_change_count if roster_diff else 0)):
            col.metric(label, value)
        if committed:
            pending = pending_output_changes(data, committed)
            current_records, _ = materialize_outputs(
                data["event"], data["companies"], data["participants"], committed["message_parts"],
                send_absence_report=data.get("send_absence_report", False), email_template_version=2)
            counts = badge_change_counts(pending, current_records, committed["records"])
            st.caption(f"未確定の名札差分（新規 / 更新 / 失効）: {counts[0]} / {counts[1]} / {counts[2]}")
            accepted_previous = st.session_state.previous_committed
            accepted_counts = badge_change_counts(committed["changes"], committed["records"], accepted_previous["records"] if accepted_previous else {})
            st.caption(f"確定済み v{committed['version']} の名札実績（新規 / 更新 / 失効）: {accepted_counts[0]} / {accepted_counts[1]} / {accepted_counts[2]}")


def main() -> None:
    load_dotenv()
    st.set_page_config(page_title="パートナー会 事務局アシスタント", layout="wide")
    init_state()
    st.title("パートナー会 事務局アシスタント")
    st.caption("下書き作成と印刷準備のみ。実送信・提供原本の上書きは行いません。")
    sidebar()
    st.markdown("**操作の順序:** ① 取込 → ② 入力と業務確認 → ③ 一括生成・確定／下書き・台紙確認 → ④ 差分・失効確認 → ⑤ 確定版ZIP")
    # 概要はタブより上に表示するが、中身は input_tab() が入力値を反映した後に描画する。
    summary = st.container()
    tab_input, tab_mail, tab_badge, tab_output = st.tabs([
        "①② 取込・確認", "③ メール下書き", "③ 名札・席札", "③④⑤ 生成・差分・ZIP",
    ])
    with tab_input:
        input_tab()
    with tab_mail:
        mail_tab()
    with tab_badge:
        badge_tab()
    with tab_output:
        output_tab()
    with summary:
        render_summary()


if __name__ == "__main__":
    main()
