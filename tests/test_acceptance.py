from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from import_adapter import apply_company_supplementals, import_companies, import_event, import_roster
from rules import (
    build_badge_specs,
    build_output_records,
    diff_outputs,
    diff_rosters,
    select_recipients,
)
from schemas import Company, MailType, SubmissionStatus

ROOT = Path(__file__).resolve().parents[1]
PROVIDED = ROOT / "demo" / "provided"
SUPPLEMENTAL = ROOT / "demo" / "supplemental"
BADGE_SPEC = json.loads((PROVIDED / "badge" / "badge_spec.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def v1():
    return import_roster(PROVIDED / "data" / "roster_v1.csv").participants


@pytest.fixture(scope="module")
def v2():
    return import_roster(PROVIDED / "data" / "roster_v2.csv").participants


def event_on(day: int, month: int = 2):
    return import_event(
        PROVIDED / "data" / "event.json",
        event_id="acceptance-event",
        as_of=datetime(2027, month, day, 10, 0, tzinfo=ZoneInfo("Asia/Tokyo")),
    )


def badges(records):
    return {key: value for key, value in records.items() if value.kind == "badge"}


def mails(records):
    return {key: value for key, value in records.items() if value.kind == "mail"}


def test_a4_import_original_values_and_exact_provided_issues(v1):
    v1 = import_roster(PROVIDED / "data" / "roster_v1.csv")
    assert (v1.row_count, v1.unique_id_count) == (202, 202)
    assert v1.headers[0] == "参加者ID"
    codes = {}
    for issue in v1.issues:
        codes.setdefault(issue.code, []).append(issue.participant_ids)
    assert set(codes["missing_email"]) == {("P0046",), ("P0179",)}
    assert set(codes["invalid_email"]) == {("P0063",), ("P0125",)}
    assert {group.participant_ids for group in v1.duplicate_groups} == {
        ("P0016", "P0202"), ("P0104", "P0201")
    }
    by_id = {p.participant_id: p for p in v1.participants}
    assert by_id["P0011"].name == "髙橋 裕子"
    assert by_id["P0046"].email == ""
    assert by_id["P0046"].raw["メールアドレス"] == ""
    assert len(v1.participants) == 202  # Duplicate candidates have not been merged or removed.


def test_a4_invalid_supplemental_keeps_rows_and_rejects_badge_only_for_empty_name(v1):
    invalid = import_roster(SUPPLEMENTAL / "invalid_roster.csv")
    assert invalid.row_count == 2
    assert invalid.participants[1].name == "　"
    assert build_badge_specs(event_on(10), (), (invalid.participants[1],), BADGE_SPEC) == {}
    assert {issue.code for issue in invalid.issues} == {"missing_name", "duplicate_participant_id"}
    # A whitespace-only name is blank for display, while its original raw value remains intact.
    assert not invalid.participants[1].name.strip()


def test_a4_email_defect_does_not_prevent_badge(v1):
    invalid_email = next(p for p in v1 if p.participant_id == "P0063")
    assert invalid_email.rsvp.value == "confirmed"
    specs = build_badge_specs(event_on(10), (), (invalid_email,), BADGE_SPEC)
    assert len(specs) == 1
    assert not select_recipients(event_on(10), (), (invalid_email,), MailType.INVITATION)


def test_a2_reminder_deadline_candidates_and_confirmation_boundary(v1):
    before = event_on(19, month=1)
    after = event_on(10)
    assert select_recipients(before, (), v1, MailType.REMINDER) == []
    candidates = select_recipients(after, (), v1, MailType.REMINDER)
    assert len(candidates) == 10
    assert all(item.address_status == "needs_review" and item.email is None for item in candidates)
    assert all("candidate:" in item.key_for(after.event_id) for item in candidates)
    output = build_output_records(after, (), v1)
    reminders = [record for record in output.values() if record.mail_type == MailType.REMINDER]
    assert len(reminders) == 10
    assert all(record.payload["address_status"] == "needs_review" for record in reminders)

    target = candidates[0]
    # Valid contact without a confirmed company ID is still not a confirmed destination.
    no_id = Company(target.company_name, contact_name="代表", contact_email="rep@example.com")
    only_contact = select_recipients(after, (no_id,), v1, MailType.REMINDER)
    current = next(item for item in only_contact if item.company_name == target.company_name)
    assert (current.address_status, current.email) == ("needs_review", None)

    confirmed = Company(
        target.company_name, company_id="C001", contact_name="代表", contact_email="rep@example.com"
    )
    resolved = select_recipients(after, (confirmed,), v1, MailType.REMINDER)
    current = next(item for item in resolved if item.company_name == target.company_name)
    assert (current.address_status, current.email, current.company_id) == ("confirmed", "rep@example.com", "C001")
    assert current.key_for(after.event_id) == "acceptance-event|C001|reminder"
    assert len(resolved) == 10


def test_a2_company_member_ids_sorted_and_row_reordering_is_zero(v1):
    shuffled = tuple(reversed(v1))
    assert diff_rosters(v1, shuffled).business_change_count == 0
    before = build_output_records(event_on(10), (), v1)
    after = build_output_records(event_on(10), (), shuffled)
    for key in before.keys() & after.keys():
        if before[key].mail_type == MailType.REMINDER:
            assert before[key].payload["participant_ids"] == after[key].payload["participant_ids"]
            assert before[key].payload["participant_ids"] == tuple(sorted(before[key].payload["participant_ids"]))
    assert diff_outputs(before, after) == type(diff_outputs(before, after))(
        unchanged=tuple(sorted(before))
    )


def test_a2_unregistered_not_required_and_actual_attendance(v1):
    companies = import_companies(SUPPLEMENTAL / "companies.json")
    after = event_on(10)
    reminders = select_recipients(after, companies, v1, MailType.REMINDER)
    assert len(reminders) == 11  # Ten roster candidates + one explicitly registered missing company.
    unregistered = next(item for item in reminders if item.company_id == "TEST-C001")
    assert unregistered.participant_ids == ()
    assert unregistered.address_status == "confirmed"
    assert not any(item.company_id == "TEST-C002" for item in reminders)

    during_event = select_recipients(event_on(5, month=3), apply_company_supplementals(v1, companies), companies, MailType.THANKS)
    assert during_event == []
    after_event = event_on(6, month=3)
    thanks = select_recipients(after_event, companies, v1, MailType.THANKS)
    assert [item.participant_id for item in thanks] == ["P0002"]
    assert build_badge_specs(after_event, companies, v1, BADGE_SPEC)  # Actual attendance does not change badge rules.


def test_a2_not_required_is_not_overridden_by_missing_participant_rows(v1):
    first_missing = next(p for p in v1 if p.submission_status == SubmissionStatus.MISSING)
    company = Company(first_missing.company_name, company_id="TEST-NR", not_required=True)
    other_company = Company("検証用提出不要会社株式会社", company_id="TEST-C002", not_required=True)
    reminders = select_recipients(event_on(10), (company, other_company), v1, MailType.REMINDER)
    assert len(reminders) == 9
    assert not any(item.company_id == "TEST-NR" for item in reminders)


def test_a2_personal_recipient_types(v1):
    event = event_on(10)
    invitations = select_recipients(event, (), v1, MailType.INVITATION)
    checks = select_recipients(event, (), v1, MailType.ATTENDANCE_CHECK)
    thanks = select_recipients(event, (), v1, MailType.THANKS)
    assert len(invitations) == 179  # Declined and defective personal destinations are excluded independently.
    assert len(checks) == 30  # One of 31 unknown participants has a defective personal destination.
    assert thanks == []
    assert all(p.email and "＠" not in p.email for p in invitations + checks)


def test_a3_exact_provided_roster_and_badge_changes(v1, v2):
    roster_change = diff_rosters(v1, v2)
    assert roster_change.business_change_count == 7
    assert len(roster_change.timestamp_changes) == 6
    assert {c.participant_id for c in roster_change.business_changes} == {
        "P0039", "P0184", "P0057", "P0096", "P0136", "P0081", "P0203"
    }
    assert {c.participant_id for c in roster_change.timestamp_changes} == {
        "P0039", "P0184", "P0057", "P0096", "P0136", "P0081"
    }
    before = build_output_records(event_on(10), (), v1)
    after = build_output_records(event_on(10), (), v2)
    changes = diff_outputs(before, after)
    badge_changes = changes.for_kind(before, after, "badge")
    assert len(badge_changes.added) == 4
    assert len(badge_changes.updated) == 0
    assert len(badge_changes.revoked) == 2
    assert not any("P0081" in key for key in badge_changes.added + badge_changes.updated + badge_changes.revoked)
    assert not set(changes.added) & set(changes.revoked)


def test_badge_fingerprint_ignores_nonprinting_source_type_check(v1):
    participant = next(p for p in v1 if p.rsvp.value == "confirmed")
    changed_source = replace(participant, source_badge_type="未確認の台紙種別", updated_at="2099-01-01 00:00")
    before = build_output_records(event_on(10), (), (participant,), BADGE_SPEC)
    after = build_output_records(event_on(10), (), (changed_source,), BADGE_SPEC)
    changes = diff_outputs(before, after).for_kind(before, after, "badge")
    assert (changes.added, changes.updated, changes.revoked) == ((), (), ())
    assert next(iter(build_badge_specs(event_on(10), (), (changed_source,), BADGE_SPEC).values())).matches_source_type is False


def test_a3_supplemental_delete_email_and_confirmed_name_changes():
    before_roster = import_roster(SUPPLEMENTAL / "change_roster_v1.csv")
    after_roster = import_roster(SUPPLEMENTAL / "change_roster_v2.csv")
    before = build_output_records(event_on(10), (), before_roster.participants)
    after = build_output_records(event_on(10), (), after_roster.participants)
    changes = diff_outputs(before, after)
    assert any(record.participant_id == "T0001" for key, record in before.items() if key in changes.revoked)
    assert any(key.startswith("acceptance-event|T0002|") for key in changes.updated)
    badge_changes = changes.for_kind(before, after, "badge")
    assert [key for key in badge_changes.updated if "T0003" in key]
    assert not any("T0002" in key for key in badge_changes.updated)
    mail_changes = changes.for_kind(before, after, "mail")
    assert any("T0001" in key for key in mail_changes.revoked)
    assert all(key in before and before[key].kind == "mail" for key in mail_changes.revoked)


def test_badge_lines_preserve_person_text_and_use_type_mapping(v1):
    managers = [p for p in v1 if p.audience.value == "manager"]
    confirmed_managers = [p for p in managers if p.rsvp.value == "confirmed"]
    specs = build_badge_specs(event_on(10), (), managers, BADGE_SPEC)
    assert len(specs) == len(confirmed_managers)
    for spec in specs.values():
        assert spec.line2 == next(p.name for p in managers if p.participant_id == spec.participant_id)
        assert "部長" in spec.line1
        assert "　" in spec.line1


def test_dept_title_in_badge_spec_has_no_duplicate_operator(v1):
    event = event_on(10)
    specs = build_badge_specs(event, (), v1, BADGE_SPEC)
    for spec in specs.values():
        participant = next(p for p in v1 if p.participant_id == spec.participant_id)
        title = participant.title.strip()
        if participant.audience.value in {"manager", "speaker"} or not title:
            assert spec.dept_title == ""
        else:
            assert spec.dept_title == title
            assert spec.line1.endswith(f"\n{title}")
        if title:
            assert spec.line1.count(title) == 1


def test_dept_title_has_same_line1_rule_for_short_and_long_company(v1):
    event = event_on(10)
    participant = next(p for p in v1 if p.rsvp.value == "confirmed" and p.audience.value == "partner" and p.title)
    for company in ("短い社名", "寿" + "限" * 18 + "社"):
        changed = replace(participant, company_name=company)
        specs = build_badge_specs(event, (), (changed,), BADGE_SPEC)
        spec = next(iter(specs.values()))
        assert spec.line1 == f"{company}\n{participant.title}"
        assert spec.dept_title == participant.title


def test_role_only_change_triggers_badge_reprint(v1):
    event = event_on(10)
    participant = next(p for p in v1 if p.rsvp.value == "confirmed" and p.audience.value == "partner" and p.title)
    changed = replace(participant, title="新役職", updated_at="2099-01-01 00:00")
    before = build_output_records(event, (), (participant,), BADGE_SPEC)
    after = build_output_records(event, (), (changed,), BADGE_SPEC)
    changes = diff_outputs(before, after).for_kind(before, after, "badge")
    assert len(changes.updated) == 1
    key = changes.updated[0]
    assert before[key].payload["dept_title"] == participant.title
    assert after[key].payload["dept_title"] == "新役職"


def test_new_and_legacy_badge_fingerprints_restore_and_reject_tampering():
    from app import output_fingerprint, output_fingerprints_match
    from schemas import OutputRecord
    old_payload = {"line1": "会社名", "line2": "山田 太朗 様", "badge_type": "パートナー用", "label": None}
    new_payload = {**old_payload, "line1": "会社名\n部長", "dept_title": "部長"}
    current = {"badge": OutputRecord("badge", "badge", payload=new_payload)}
    assert output_fingerprints_match(current, {"badge": output_fingerprint(current["badge"])})
    old = OutputRecord("badge", "badge", payload=old_payload)
    assert output_fingerprints_match(current, {"badge": output_fingerprint(old)})
    assert not output_fingerprints_match(current, {"badge": "a" * 64})


def test_pdf_rendering_produces_valid_output_when_dependencies_available():
    import render
    try:
        module = render._load_provided_renderer()
        module.BadgeRenderer(module.load_spec(render.BADGE_SPEC))
    except (Exception, SystemExit) as exc:
        pytest.skip(f"ReportLabまたは日本語フォントを利用できません: {exc}")
    rows = [
        {"参加者ID": "P0001", "参加区分": "パートナー", "名札種別": "パートナー用",
         "会社名": "テスト株式会社", "部署": "開発部", "役職": "課長", "氏名": "山田 太朗"},
    ]
    result = render.render_badges(rows, title="test")
    assert result["extension"] == ".pdf"
    assert result["pages"] == 1
    assert len(result["content"]) > 1000
