"""Adapters for the supplied Japanese BOM CSV and nested event/company JSON."""
from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, TextIO
from zoneinfo import ZoneInfo

from schemas import (
    Attendance,
    Audience,
    Company,
    DuplicateGroup,
    Event,
    ImportResult,
    IssueSeverity,
    Participant,
    RSVP,
    SubmissionStatus,
    ValidationIssue,
)

CSV_HEADERS = (
    "参加者ID", "会社名", "部署", "役職", "氏名", "氏名カナ", "メールアドレス",
    "参加区分", "名札種別", "出欠", "提出状況", "更新日時", "備考",
)
AUDIENCE_MAP = {
    "パートナー": Audience.PARTNER,
    "社員": Audience.EMPLOYEE,
    "部長": Audience.MANAGER,
    "登壇者": Audience.SPEAKER,
}
RSVP_MAP = {"未回答": RSVP.UNKNOWN, "出席": RSVP.CONFIRMED, "欠席": RSVP.DECLINED}
SUBMISSION_MAP = {"未提出": SubmissionStatus.MISSING, "提出済": SubmissionStatus.SUBMITTED}
ATTENDANCE_MAP = {"未確認": Attendance.UNKNOWN, "参加": Attendance.ATTENDED,
                  "実参加": Attendance.ATTENDED, "欠席": Attendance.ABSENT,
                  "attended": Attendance.ATTENDED, "absent": Attendance.ABSENT,
                  "unknown": Attendance.UNKNOWN}
TOKYO = ZoneInfo("Asia/Tokyo")
EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$"
)


def _read_text(source: str | Path | bytes | TextIO, encoding: str = "utf-8-sig") -> str:
    if isinstance(source, bytes):
        return source.decode(encoding)
    if hasattr(source, "read"):
        value = source.read()
        return value.decode(encoding) if isinstance(value, bytes) else value
    return Path(source).read_text(encoding=encoding)


def import_roster(source: str | Path | bytes | TextIO) -> ImportResult:
    """Read all rows without repairing values, merging people, or dropping bad emails."""
    text = _read_text(source)
    reader = csv.DictReader(io.StringIO(text, newline=""))
    headers = tuple(reader.fieldnames or ())
    issues: list[ValidationIssue] = []
    if headers != CSV_HEADERS:
        # Extra/missing columns are errors, but known columns can still be inspected.
        missing = [name for name in CSV_HEADERS if name not in headers]
        extra = [name for name in headers if name not in CSV_HEADERS]
        issues.append(ValidationIssue(
            "csv_headers", f"CSV列を確認してください。不足={missing}, 追加={extra}",
            IssueSeverity.ERROR,
        ))

    participants: list[Participant] = []
    rows: list[dict[str, str]] = []
    for row_number, supplied in enumerate(reader, start=2):
        row = {name: supplied.get(name) or "" for name in CSV_HEADERS}
        rows.append(row)
        audience = AUDIENCE_MAP.get(row["参加区分"].strip())
        rsvp = RSVP_MAP.get(row["出欠"].strip())
        submission = SUBMISSION_MAP.get(row["提出状況"].strip())
        participant = Participant(
            participant_id=row["参加者ID"],
            company_name=row["会社名"],
            department=row["部署"],
            title=row["役職"],
            name=row["氏名"],
            name_kana=row["氏名カナ"],
            email=row["メールアドレス"],
            audience=audience,  # type: ignore[arg-type] -- invalid input is retained for validation.
            source_badge_type=row["名札種別"],
            rsvp=rsvp,  # type: ignore[arg-type]
            submission_status=submission,  # type: ignore[arg-type]
            updated_at=row["更新日時"],
            notes=row["備考"],
            raw=row,
        )
        participants.append(participant)
        for field_name, value, code in (
            ("参加者ID", participant.participant_id, "missing_participant_id"),
            ("氏名", participant.name, "missing_name"),
            ("会社名", participant.company_name, "missing_company_name"),
            ("参加区分", row["参加区分"], "unknown_audience"),
            ("出欠", row["出欠"], "unknown_rsvp"),
            ("提出状況", row["提出状況"], "unknown_submission_status"),
        ):
            valid = (
                value.strip() if code.startswith("missing_") else
                audience if code == "unknown_audience" else
                rsvp if code == "unknown_rsvp" else submission
            )
            if not valid:
                issues.append(ValidationIssue(
                    code, f"{row_number}行: {field_name}が未入力または不明です。原値を保持しました。",
                    IssueSeverity.ERROR, (participant.participant_id,), row_numbers=(row_number,),
                ))
        email = participant.email.strip()
        if not email:
            issues.append(ValidationIssue(
                "missing_email", f"{row_number}行: メールアドレスが空欄です。補完せず宛先対象外にします。",
                participant_ids=(participant.participant_id,), row_numbers=(row_number,),
            ))
        elif not _valid_email(email):
            issues.append(ValidationIssue(
                "invalid_email", f"{row_number}行: メールアドレスの形式が不正です。原値を保持します。",
                participant_ids=(participant.participant_id,), row_numbers=(row_number,),
            ))

    ids = [p.participant_id for p in participants if p.participant_id]
    row_number_by_id = {
        participant.participant_id: row_number
        for row_number, participant in enumerate(participants, start=2)
    }
    duplicate_ids = sorted(participant_id for participant_id, count in Counter(ids).items() if count > 1)
    for participant_id in duplicate_ids:
        affected = tuple(p.participant_id for p in participants if p.participant_id == participant_id)
        affected_rows = tuple(
            row_number for row_number, p in enumerate(participants, start=2)
            if p.participant_id == participant_id
        )
        company_names = tuple(sorted({
            p.company_name for p in participants
            if p.participant_id == participant_id and p.company_name
        }))
        issues.append(ValidationIssue(
            "duplicate_participant_id",
            f"参加者ID {participant_id} がCSV行 {', '.join(map(str, affected_rows))} で重複しています。統合せず確認してください。",
            IssueSeverity.ERROR, affected, company_names=company_names, row_numbers=affected_rows,
        ))
    duplicate_groups = find_duplicate_people(participants)
    for group in duplicate_groups:
        affected_rows = tuple(
            row_number_by_id[participant_id]
            for participant_id in group.participant_ids if participant_id in row_number_by_id
        )
        issues.append(ValidationIssue(
            "possible_duplicate_person",
            f"別IDの同一人物候補: {', '.join(group.participant_ids)}"
            f"（{group.company_name}、CSV行 {', '.join(map(str, affected_rows))}）。自動統合はしません。",
            participant_ids=group.participant_ids, company_names=(group.company_name,),
            row_numbers=affected_rows,
        ))
    return ImportResult(
        issues=tuple(issues), duplicate_groups=duplicate_groups,
        participants=tuple(participants), row_count=len(participants),
        unique_id_count=len(set(ids)), headers=headers,
    )


def _valid_email(value: str) -> bool:
    return bool(EMAIL_RE.fullmatch(value))


def find_duplicate_people(participants: Iterable[Participant]) -> tuple[DuplicateGroup, ...]:
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for participant in participants:
        email = participant.email.strip()
        if participant.company_name and participant.name and email:
            groups[(participant.company_name, participant.name, email)].append(participant.participant_id)
    return tuple(
        DuplicateGroup(company, name, email, tuple(ids))
        for (company, name, email), ids in groups.items()
        if len({p for p in ids}) > 1
    )


def _iso_date(raw: dict[str, Any], key: str) -> date:
    return date.fromisoformat(raw[key]["日付"])


def import_event(
    source: str | Path | bytes | TextIO,
    *,
    event_id: str = "event-2027-partner-kai",
    as_of: datetime | None = None,
    purpose: str = "パートナー会の参加者対応",
) -> Event:
    """Convert the Japanese event JSON, attaching Tokyo time without editing the source."""
    text = _read_text(source, encoding="utf-8-sig")
    raw = json.loads(text)
    event_date = date.fromisoformat(raw["開催日"]["日付"])
    start = datetime.combine(event_date, datetime.strptime(raw["時間"]["開始"], "%H:%M").time(), TOKYO)
    end = datetime.combine(event_date, datetime.strptime(raw["時間"]["終了"], "%H:%M").time(), TOKYO)
    if end <= start:
        raise ValueError("開催終了日時は開始日時より後である必要があります")
    contact = raw["問い合わせ先"]
    dates = raw["日程"]
    return Event(
        event_id=event_id, event_name=raw["イベント名"], start_at=start, end_at=end,
        venue=raw["会場"], organizer_name=raw["主催"],
        contact_email=contact["メール"], contact_department=contact["部署"],
        contact_hours=contact["受付時間"], items_to_bring=tuple(raw.get("持ち物", ())),
        dress_code=raw.get("ドレスコード", ""),
        submission_deadline=_iso_date(dates, "参加者情報の提出期限"),
        reminder_due=_iso_date(dates, "未提出者へのリマインド期限"),
        roster_freeze_date=_iso_date(dates, "参加者情報の確定"),
        attachment_names=tuple(raw.get("添付ファイル", ())), as_of=as_of,
        purpose=purpose, sources=raw,
    )


def import_companies(source: str | Path | bytes | TextIO) -> tuple[Company, ...]:
    """Import explicitly confirmed supplemental company facts from JSON.

    Format: ``{"companies": [...], "note": "追加の検証用データ"}``.  A bare list
    is also accepted. ``aliases`` records mappings; no independent companies are
    generated for unconfirmed roster names.
    """
    raw = json.loads(_read_text(source, encoding="utf-8-sig"))
    records = raw.get("companies", ()) if isinstance(raw, dict) else raw
    companies: list[Company] = []
    for record in records:
        status_value = record.get("submission_status")
        status = SubmissionStatus(status_value) if status_value else None
        actual = {
            participant_id: Attendance(value)
            for participant_id, value in record.get("actual_attendance", {}).items()
        }
        companies.append(Company(
            company_name=record["company_name"], company_id=record.get("company_id") or None,
            aliases=tuple(record.get("aliases", ())), contact_name=record.get("contact_name") or None,
            contact_email=record.get("contact_email") or None, submission_status=status,
            not_required=bool(record.get("not_required", False)), actual_attendance=actual,
            raw=record,
        ))
    return tuple(companies)


def apply_company_supplementals(
    participants: Iterable[Participant], companies: Iterable[Company]
) -> tuple[Participant, ...]:
    """Apply only explicit company mappings and actual-attendance entries."""
    mappings: dict[str, Company] = {}
    attendance: dict[str, Attendance] = {}
    for company in companies:
        for name in (company.company_name, *company.aliases):
            mappings[name] = company
        attendance.update(company.actual_attendance)
    result: list[Participant] = []
    for participant in participants:
        company = mappings.get(participant.company_name)
        values: dict[str, Any] = {}
        if company and company.company_id:
            values["company_id"] = company.company_id
        if participant.participant_id in attendance:
            values["actual_attendance"] = attendance[participant.participant_id]
        if values:
            from dataclasses import replace
            participant = replace(participant, **values)
        result.append(participant)
    return tuple(result)
