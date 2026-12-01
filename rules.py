"""Recipient eligibility, badge semantics, stable output identities, and diffs."""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Iterable, Mapping

import import_adapter
from schemas import (
    Attendance,
    Audience,
    BadgeSpec,
    ChangeSet,
    Company,
    Event,
    IssueSeverity,
    MailType,
    OutputRecord,
    Participant,
    ParticipantChange,
    Recipient,
    RSVP,
    RosterDiff,
    SubmissionStatus,
    ValidationIssue,
    ValidationResult,
)
from import_adapter import find_duplicate_people


AUDIENCE_FOR_BADGE = {
    Audience.PARTNER: ("パートナー", "パートナー用"),
    Audience.EMPLOYEE: ("社員", "社員用"),
    Audience.MANAGER: ("部長", "社員用"),
    Audience.SPEAKER: ("登壇者", "登壇者席用"),
}
WEEKDAYS = ("月", "火", "水", "木", "金", "土", "日")
BUSINESS_FIELDS = (
    "company_name", "department", "title", "name", "name_kana", "email",
    "audience", "source_badge_type", "rsvp", "submission_status", "notes",
    "company_id", "actual_attendance", "excluded",
)


def is_valid_email(value: str | None) -> bool:
    """Validate without changing the supplied address (no correction or completion)."""
    return bool(value and import_adapter._valid_email(value.strip()))


def validate_inputs(
    event: Event, companies: Iterable[Company], participants: Iterable[Participant]
) -> ValidationResult:
    companies = tuple(companies)
    participants = tuple(participants)
    issues: list[ValidationIssue] = []
    expected_dates = {
        "submission_deadline": event.start_at.date() - timedelta(days=45),
        "reminder_due": event.start_at.date() - timedelta(days=24),
        "roster_freeze_date": event.start_at.date() - timedelta(days=21),
    }
    for field_name, expected in expected_dates.items():
        actual = getattr(event, field_name)
        if actual != expected:
            issues.append(ValidationIssue(
                "event_date_mismatch", f"{field_name}: 開催日からの計算値 {expected} と入力 {actual} が異なります。"
            ))
    weekday = event.sources.get("開催日", {}).get("曜日") if event.sources else None
    if weekday and weekday != WEEKDAYS[event.start_at.weekday()]:
        issues.append(ValidationIssue("event_weekday_mismatch", "開催日の曜日表示が日付と一致しません。"))

    seen_ids: set[str] = set()
    duplicate_ids: set[str] = set()
    for participant in participants:
        if not participant.participant_id:
            issues.append(ValidationIssue("missing_participant_id", "参加者IDが空です。", IssueSeverity.ERROR))
        elif participant.participant_id in seen_ids:
            duplicate_ids.add(participant.participant_id)
        seen_ids.add(participant.participant_id)
        if not participant.name:
            issues.append(ValidationIssue(
                "missing_name", "氏名が空のため名札を作りません。", IssueSeverity.ERROR,
                (participant.participant_id,),
            ))
        if not participant.email.strip():
            issues.append(ValidationIssue(
                "missing_email", "メールアドレスが空欄です。原値のまま宛先対象外にします。",
                participant_ids=(participant.participant_id,),
            ))
        elif not is_valid_email(participant.email):
            issues.append(ValidationIssue(
                "invalid_email", "メールアドレスの形式が不正です。補完しません。",
                participant_ids=(participant.participant_id,),
            ))
        expected_badge = AUDIENCE_FOR_BADGE.get(participant.audience)
        if expected_badge and participant.source_badge_type != expected_badge[1]:
            issues.append(ValidationIssue(
                "badge_type_mismatch", "名札種別が参加区分の割当と一致しません。",
                participant_ids=(participant.participant_id,),
            ))
    for participant_id in sorted(duplicate_ids):
        issues.append(ValidationIssue(
            "duplicate_participant_id", f"参加者ID {participant_id} が重複しています。",
            IssueSeverity.ERROR, (participant_id,),
        ))
    duplicates = find_duplicate_people(participants)
    issues.extend(ValidationIssue(
        "possible_duplicate_person",
        f"別IDの同一人物候補: {', '.join(group.participant_ids)}"
        f"（{group.company_name}／{group.name}）。自動統合・削除しません。",
        participant_ids=group.participant_ids, company_names=(group.company_name,),
    ) for group in duplicates)

    groups = _company_groups(companies, participants)
    for group in groups.values():
        if group.status == "needs_review":
            issues.append(ValidationIssue(
                "company_submission_mismatch", "同一会社内の提出状況が不一致です。出欠から推定せず確認してください。",
                participant_ids=group.participant_ids, company_names=(group.display_name,),
            ))
    return ValidationResult(tuple(issues), duplicates)


def _invited(participant: Participant) -> bool:
    return (
        not participant.excluded
        and participant.rsvp != RSVP.DECLINED
        and isinstance(participant.audience, Audience)
    )


def _company_aliases(companies: Iterable[Company]) -> dict[str, Company]:
    return {
        name: company
        for company in companies
        for name in (company.company_name, *company.aliases)
    }


class _CompanyGroup:
    def __init__(self, company: Company | None, name: str) -> None:
        self.company = company
        self.display_name = company.company_name if company else name
        self.company_id = company.company_id if company else None
        self.member_names = {name}
        self.participants: list[Participant] = []
        self.status: SubmissionStatus | str | None = company.effective_submission_status if company else None

    @property
    def participant_ids(self) -> tuple[str, ...]:
        return tuple(sorted(participant.participant_id for participant in self.participants))

    def add(self, participant: Participant) -> None:
        self.participants.append(participant)
        # Explicit supplemental not_required is authoritative over participant rows.
        if self.company and self.company.effective_submission_status == SubmissionStatus.NOT_REQUIRED:
            return
        status = participant.submission_status
        if self.status is None:
            self.status = status
        elif status is not None and self.status != status:
            self.status = "needs_review"


def _company_groups(
    companies: Iterable[Company], participants: Iterable[Participant]
) -> dict[str, _CompanyGroup]:
    companies = tuple(companies)
    aliases = _company_aliases(companies)
    groups: dict[str, _CompanyGroup] = {}
    for company in companies:
        key = company.company_id or f"candidate:{company.company_name}"
        groups[key] = _CompanyGroup(company, company.company_name)
    for participant in participants:
        company = aliases.get(participant.company_name)
        if company is None and participant.company_id:
            company = next((item for item in companies if item.company_id == participant.company_id), None)
        if company:
            key = company.company_id or f"candidate:{company.company_name}"
            group = groups[key]
        else:
            key = f"candidate:{participant.company_name}"
            group = groups.setdefault(key, _CompanyGroup(None, participant.company_name))
        group.add(participant)
    return groups


def select_recipients(
    event: Event,
    companies: Iterable[Company],
    participants: Iterable[Participant],
    mail_type: MailType | str,
    *,
    send_absence_report: bool = False,
) -> list[Recipient]:
    """Select business recipients; unconfirmed company addresses remain reviewable drafts."""
    mail_type = MailType(mail_type)
    if type(send_absence_report) is not bool:
        raise TypeError("send_absence_report は真偽値である必要があります")
    companies = tuple(companies)
    participants = tuple(participants)
    if mail_type == MailType.REMINDER and event.effective_as_of.date() <= event.submission_deadline:
        return []
    if mail_type == MailType.THANKS and event.effective_as_of <= event.end_at:
        return []

    if mail_type == MailType.REMINDER:
        recipients: list[Recipient] = []
        groups = _company_groups(companies, participants)
        for key in sorted(groups):
            group = groups[key]
            if group.status in (SubmissionStatus.SUBMITTED, SubmissionStatus.NOT_REQUIRED,
                                "needs_review", None):
                continue
            # Explicit absence of roster participants is allowed for supplemental companies.
            contact_email = group.company.contact_email if group.company else None
            contact_name = group.company.contact_name if group.company else None
            confirmed = bool(group.company_id and is_valid_email(contact_email))
            recipients.append(Recipient(
                mail_type=mail_type, company_id=group.company_id,
                company_name=group.display_name, participant_ids=group.participant_ids,
                name=contact_name or group.display_name,
                email=contact_email.strip() if confirmed and contact_email else None,
                address_status="confirmed" if confirmed else "needs_review",
                participant_ids_needing_review=() if confirmed else group.participant_ids,
            ))
        return recipients

    aliases = _company_aliases(companies)
    recipients = []
    for participant in sorted(participants, key=lambda item: item.participant_id):
        if participant.excluded or not is_valid_email(participant.email):
            continue
        if mail_type == MailType.INVITATION:
            eligible = _invited(participant)
        elif mail_type == MailType.ATTENDANCE_CHECK:
            eligible = _invited(participant) and participant.rsvp == RSVP.UNKNOWN
        else:
            company = aliases.get(participant.company_name)
            attendance = participant.actual_attendance
            if company and participant.participant_id in company.actual_attendance:
                attendance = company.actual_attendance[participant.participant_id]
            eligible = attendance == Attendance.ATTENDED or (
                send_absence_report
                and attendance == Attendance.ABSENT
                and participant.audience == Audience.PARTNER
            )
            eligible = eligible and isinstance(participant.audience, Audience)
        if eligible:
            recipients.append(Recipient(
                mail_type=mail_type, audience=participant.audience,
                participant_id=participant.participant_id, company_id=participant.company_id,
                company_name=participant.company_name, department=participant.department,
                participant_ids=(participant.participant_id,),
                name=participant.name, email=participant.email.strip(),
                actual_attendance=attendance if mail_type == MailType.THANKS else None,
            ))
    return recipients


def build_badge_specs(
    event: Event,
    companies: Iterable[Company],
    participants: Iterable[Participant],
    badge_spec: Mapping[str, Any] | None = None,
) -> dict[str, BadgeSpec]:
    """Build render-ready values only for valid, confirmed participants."""
    del companies  # Company submission/contact state never decides personal badge eligibility.
    specification = badge_spec or {}
    mapping = specification.get("type_mapping", {})
    types = specification.get("types", {})
    show_title = set(specification.get("show_title_categories", ("部長",)))
    badges: dict[str, BadgeSpec] = {}
    for participant in sorted(participants, key=lambda item: item.participant_id):
        badge_defaults = AUDIENCE_FOR_BADGE.get(participant.audience)
        if participant.excluded or participant.rsvp != RSVP.CONFIRMED or not participant.name.strip() or not badge_defaults:
            continue
        category, default_type = badge_defaults
        badge_type = mapping.get(category, default_type)
        type_spec = types.get(badge_type, {})
        company = participant.company_name.strip()
        name = participant.name.strip()
        department = participant.department.strip()
        title = participant.title.strip()
        title_in_template = False
        if badge_type == "パートナー用":
            line1, line2 = company, f"{name} 様"
        elif badge_type == "社員用":
            title_in_template = category in show_title and bool(title)
            line1 = f"{department}　{title}" if title_in_template else department
            line2 = name
        elif badge_type == "登壇者席用":
            title_in_template = bool(title)
            line1 = f"{company}・{title}" if title else company
            line2 = f"{name} 様"
        else:
            # A customized type map may provide its own fixed templates.
            template = str(type_spec.get("line1", "{会社名}"))
            title_in_template = "{役職}" in template
            line1 = template.format(会社名=company, 部署=department, 役職=title)
            line2 = str(type_spec.get("line2", "{氏名}")).format(氏名=name)
        key = f"{event.event_id}|{participant.participant_id}|{badge_type}"
        dept_title = title if title and not title_in_template else ""
        if dept_title:
            line1 = f"{line1}\n{dept_title}"
        badges[key] = BadgeSpec(
            key=key, participant_id=participant.participant_id, badge_type=badge_type,
            line1=line1, line2=line2, source_badge_type=participant.source_badge_type,
            matches_source_type=participant.source_badge_type == badge_type,
            label=type_spec.get("label"), dept_title=dept_title,
        )
    return badges


def diff_rosters(previous: Iterable[Participant], current: Iterable[Participant]) -> RosterDiff:
    """Compare by supplied participant ID, not CSV position or updated timestamp."""
    before = {participant.participant_id: participant for participant in previous}
    after = {participant.participant_id: participant for participant in current}
    changes: list[ParticipantChange] = []
    for participant_id in sorted(before.keys() | after.keys()):
        old, new = before.get(participant_id), after.get(participant_id)
        if old is None:
            changes.append(ParticipantChange(participant_id, "added"))
            continue
        if new is None:
            changes.append(ParticipantChange(participant_id, "removed"))
            continue
        changed = {
            field_name: (getattr(old, field_name), getattr(new, field_name))
            for field_name in BUSINESS_FIELDS
            if getattr(old, field_name) != getattr(new, field_name)
        }
        timestamp_changed = old.updated_at != new.updated_at
        if changed:
            changes.append(ParticipantChange(participant_id, "changed", changed, timestamp_changed))
        elif timestamp_changed:
            changes.append(ParticipantChange(participant_id, "timestamp_only", updated_at_changed=True))
    return RosterDiff(tuple(changes))


def diff_outputs(
    previous: Mapping[str, OutputRecord], current: Mapping[str, OutputRecord]
) -> ChangeSet:
    """Return semantic output changes; record ordering and update timestamps do not matter."""
    added = tuple(sorted(current.keys() - previous.keys()))
    revoked = tuple(sorted(previous.keys() - current.keys()))
    updated = tuple(sorted(
        key for key in current.keys() & previous.keys() if current[key].payload != previous[key].payload
    ))
    unchanged = tuple(sorted(
        key for key in current.keys() & previous.keys() if current[key].payload == previous[key].payload
    ))
    return ChangeSet(added, updated, revoked, unchanged)


def build_output_records(
    event: Event, companies: Iterable[Company], participants: Iterable[Participant],
    badge_spec: Mapping[str, Any] | None = None,
    *,
    send_absence_report: bool = False,
) -> dict[str, OutputRecord]:
    """Create deterministic semantic fingerprints for renderer integration.

    Message prose is intentionally absent.  When rendering, its subject/body/to
    can replace ``payload`` while retaining these keys.  This allows a roster
    update to be compared without invoking an LLM.
    """
    companies = tuple(companies)
    participants = tuple(participants)
    event_payload = {
        "event_name": event.event_name, "start_at": event.start_at.isoformat(),
        "end_at": event.end_at.isoformat(), "venue": event.venue,
        "organizer_name": event.organizer_name, "contact_email": event.contact_email,
        "contact_department": event.contact_department, "contact_hours": event.contact_hours,
        "items_to_bring": event.items_to_bring, "dress_code": event.dress_code,
        "submission_deadline": event.submission_deadline.isoformat(),
        "reminder_due": event.reminder_due.isoformat(),
        "roster_freeze_date": event.roster_freeze_date.isoformat(),
        "attachment_names": event.attachment_names,
    }
    outputs: dict[str, OutputRecord] = {}
    for mail_type in MailType:
        recipients = select_recipients(
            event, companies, participants, mail_type,
            send_absence_report=send_absence_report,
        )
        for recipient in recipients:
            key = recipient.key_for(event.event_id)
            if key is None:
                continue  # A person or company/candidate identity is mandatory.
            payload = {"event": event_payload, "mail_type": mail_type.value,
                       "to": recipient.email, "name": recipient.name,
                       "company_name": recipient.company_name,
                       "company_id": recipient.company_id,
                       "address_status": recipient.address_status,
                       "participant_ids": recipient.participant_ids}
            if recipient.participant_id:
                participant = next(p for p in participants if p.participant_id == recipient.participant_id)
                payload.update(name=participant.name, name_kana=participant.name_kana,
                               audience=participant.audience.value if participant.audience else None)
            outputs[key] = OutputRecord(
                key, "mail", participant_id=recipient.participant_id,
                company_id=recipient.company_id, mail_type=mail_type, payload=payload,
            )
    for key, badge in build_badge_specs(event, companies, participants, badge_spec).items():
        outputs[key] = OutputRecord(
            key, "badge", participant_id=badge.participant_id, badge_type=badge.badge_type,
            payload={"line1": badge.line1, "line2": badge.line2,
                     "badge_type": badge.badge_type, "label": badge.label,
                     "dept_title": badge.dept_title},
        )
    return outputs
