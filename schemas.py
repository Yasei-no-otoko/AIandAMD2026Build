"""Shared, dependency-free domain models for the event operations app.

Import adapters own Japanese input values.  These models contain normalized enum
values while ``Participant.raw`` keeps every supplied CSV value verbatim.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Mapping


class StrEnum(str, Enum):
    def __str__(self) -> str:
        return self.value


class Audience(StrEnum):
    PARTNER = "partner"
    EMPLOYEE = "employee"
    MANAGER = "manager"
    SPEAKER = "speaker"


class RSVP(StrEnum):
    UNKNOWN = "unknown"
    CONFIRMED = "confirmed"
    DECLINED = "declined"


class SubmissionStatus(StrEnum):
    MISSING = "missing"
    SUBMITTED = "submitted"
    NOT_REQUIRED = "not_required"


class Attendance(StrEnum):
    UNKNOWN = "unknown"
    ATTENDED = "attended"
    ABSENT = "absent"


class MailType(StrEnum):
    INVITATION = "invitation"
    ATTENDANCE_CHECK = "attendance_check"
    REMINDER = "reminder"
    THANKS = "thanks"


class IssueSeverity(StrEnum):
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class Event:
    event_id: str
    event_name: str
    start_at: datetime
    end_at: datetime
    venue: str
    organizer_name: str
    contact_email: str
    contact_department: str
    contact_hours: str
    items_to_bring: tuple[str, ...]
    dress_code: str
    submission_deadline: date
    reminder_due: date
    roster_freeze_date: date
    attachment_names: tuple[str, ...] = ()
    as_of: datetime | None = None
    purpose: str = ""
    sources: Mapping[str, Any] = field(default_factory=dict, compare=False)

    @property
    def effective_as_of(self) -> datetime:
        return self.as_of or datetime.now(tz=self.start_at.tzinfo)


@dataclass(frozen=True)
class Participant:
    participant_id: str
    company_name: str
    department: str
    title: str
    name: str
    name_kana: str
    email: str
    audience: Audience
    source_badge_type: str
    rsvp: RSVP
    submission_status: SubmissionStatus
    updated_at: str
    notes: str = ""
    company_id: str | None = None
    actual_attendance: Attendance = Attendance.UNKNOWN
    excluded: bool = False
    raw: Mapping[str, str] = field(default_factory=dict, compare=False)

    @property
    def has_valid_email(self) -> bool:
        from rules import is_valid_email  # Avoid making schema serialization depend on import order.

        return is_valid_email(self.email)


@dataclass(frozen=True)
class Company:
    """Explicit supplemental facts; no facts are inferred from the first roster row."""

    company_name: str
    company_id: str | None = None
    aliases: tuple[str, ...] = ()
    contact_name: str | None = None
    contact_email: str | None = None
    submission_status: SubmissionStatus | None = None
    not_required: bool = False
    actual_attendance: Mapping[str, Attendance] = field(default_factory=dict)
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False)

    @property
    def effective_submission_status(self) -> SubmissionStatus | None:
        return SubmissionStatus.NOT_REQUIRED if self.not_required else self.submission_status


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    severity: IssueSeverity = IssueSeverity.WARNING
    participant_ids: tuple[str, ...] = ()
    company_names: tuple[str, ...] = ()
    row_numbers: tuple[int, ...] = ()


@dataclass(frozen=True)
class DuplicateGroup:
    company_name: str
    name: str
    email: str
    participant_ids: tuple[str, ...]


@dataclass(frozen=True)
class ValidationResult:
    issues: tuple[ValidationIssue, ...] = ()
    duplicate_groups: tuple[DuplicateGroup, ...] = ()

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == IssueSeverity.ERROR)

    @property
    def warnings(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == IssueSeverity.WARNING)


@dataclass(frozen=True)
class ImportResult(ValidationResult):
    participants: tuple[Participant, ...] = ()
    row_count: int = 0
    unique_id_count: int = 0
    headers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Recipient:
    mail_type: MailType
    audience: Audience | None = None
    participant_id: str | None = None
    company_id: str | None = None
    company_name: str | None = None
    department: str = ""
    participant_ids: tuple[str, ...] = ()
    name: str = ""
    email: str | None = None
    address_status: str = "confirmed"  # confirmed | needs_review | undeliverable
    participant_ids_needing_review: tuple[str, ...] = ()
    actual_attendance: Attendance | None = None

    def key_for(self, event_id: str) -> str | None:
        """Return a person/company key, or an explicitly unconfirmed candidate key.

        Candidate keys keep address-needs-review reminders visible without claiming
        that a roster company name is a confirmed permanent company ID.
        """
        if self.participant_id:
            return f"{event_id}|{self.participant_id}|{self.mail_type.value}"
        if self.company_id:
            return f"{event_id}|{self.company_id}|{self.mail_type.value}"
        if self.company_name:
            return f"{event_id}|candidate:{self.company_name}|{self.mail_type.value}"
        return None


@dataclass(frozen=True)
class Draft:
    key: str
    mail_type: MailType
    recipient: Recipient
    to: tuple[str, ...]
    subject: str
    body: str
    status: str = "ready"  # ready | address_needs_review
    # None keeps legacy callers' manifest-based attachment behavior. A tuple is
    # the actual selection, including an explicitly empty selection.
    attachments: tuple[str, ...] | None = None
    usage: str | None = None


@dataclass(frozen=True)
class BadgeSpec:
    key: str
    participant_id: str
    badge_type: str
    line1: str
    line2: str
    source_badge_type: str
    matches_source_type: bool
    label: str | None = None
    dept_title: str = ""


@dataclass(frozen=True)
class OutputRecord:
    """Stable output identity and business payload (timestamps deliberately excluded)."""

    key: str
    kind: str  # mail | badge
    participant_id: str | None = None
    company_id: str | None = None
    mail_type: MailType | None = None
    badge_type: str | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ParticipantChange:
    participant_id: str
    change_type: str  # added | removed | changed | timestamp_only
    field_changes: Mapping[str, tuple[Any, Any]] = field(default_factory=dict)
    updated_at_changed: bool = False


@dataclass(frozen=True)
class RosterDiff:
    changes: tuple[ParticipantChange, ...] = ()

    @property
    def business_changes(self) -> tuple[ParticipantChange, ...]:
        return tuple(change for change in self.changes if change.change_type != "timestamp_only")

    @property
    def timestamp_changes(self) -> tuple[ParticipantChange, ...]:
        return tuple(change for change in self.changes if change.updated_at_changed)

    @property
    def business_change_count(self) -> int:
        return len(self.business_changes)


@dataclass(frozen=True)
class ChangeSet:
    added: tuple[str, ...] = ()
    updated: tuple[str, ...] = ()
    revoked: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()

    def for_kind(
        self,
        previous: Mapping[str, OutputRecord],
        current: Mapping[str, OutputRecord],
        kind: str,
    ) -> "ChangeSet":
        """Filter both sides, classifying revoked records from the old snapshot."""
        return ChangeSet(
            tuple(key for key in self.added if current[key].kind == kind),
            tuple(key for key in self.updated if current[key].kind == kind),
            tuple(key for key in self.revoked if previous[key].kind == kind),
            tuple(key for key in self.unchanged if current[key].kind == kind),
        )
