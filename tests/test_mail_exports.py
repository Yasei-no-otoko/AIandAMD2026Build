from __future__ import annotations

import csv
import io
import json
import zipfile
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from exports import build_drafts, render_exports
from import_adapter import import_event, import_roster
from rules import select_recipients
from schemas import Attendance, Audience, Company, Draft, MailType, Recipient, RSVP, SubmissionStatus


DATA_DIR = Path(__file__).resolve().parents[1] / "demo" / "provided" / "data"
TOKYO = ZoneInfo("Asia/Tokyo")


def _messages() -> dict[str, dict[str, dict[str, str]]]:
    return {
        audience.value: {
            mail_type.value: {
                "subject_fragment": f"{mail_type.value}の件",
                "opening": "モックの前文です。",
                "closing": "モックの結文です。",
            }
            for mail_type in MailType
        }
        for audience in Audience
    }


def _event(as_of: datetime | None = None):
    return import_event(
        DATA_DIR / "event.json",
        as_of=as_of or datetime(2027, 2, 4, 12, 0, tzinfo=TOKYO),
    )


def _recipient(
    pid: str | None = "P0001",
    *,
    mail_type: MailType = MailType.INVITATION,
    name: str = "髙橋 裕子",
    email: str | None = "yuko.takahashi@example.com",
    address_status: str = "confirmed",
    company_id: str | None = None,
    company_name: str = "朝凪アーク電子株式会社",
    audience: Audience = Audience.PARTNER,
    department: str = "",
    actual_attendance: Attendance | None = None,
) -> Recipient:
    return Recipient(
        mail_type=mail_type,
        audience=audience if pid else None,
        participant_id=pid,
        company_id=company_id,
        company_name=company_name,
        department=department,
        name=name,
        email=email,
        address_status=address_status,
        actual_attendance=actual_attendance,
    )


def _zip_bytes(
    *,
    current: dict[str, Draft] | None = None,
    changed: dict[str, Draft] | None = None,
    revoked: tuple[str, ...] = (),
    event=None,
    empty_badges: bool = False,
) -> bytes:
    badges = (
        {"content": b"", "pages": 0, "extension": ".pdf"}
        if empty_badges
        else {"content": b"%PDF-mock", "pages": 1, "extension": ".pdf"}
    )
    return render_exports(
        current_drafts=current or {},
        changed_drafts=changed or {},
        current_badges=badges,
        changed_badges=badges,
        revoked=revoked,
        snapshot={"event": event or _event()},
        manifest={},
        metrics={},
    )


def _rows(archive: bytes, filename: str) -> list[dict[str, str]]:
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        text = bundle.read(filename).decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def _json(archive: bytes, filename: str):
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        return json.loads(bundle.read(filename))


def test_csv_is_utf8_bom_and_preserves_japanese_variant_and_circled_number():
    event = _event()
    object.__setattr__(event, "event_name", "① パートナー会")
    drafts = build_drafts(event, [_recipient()], _messages())
    archive = _zip_bytes(current=drafts, event=event)

    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        raw = bundle.read("drafts_current.csv")
    assert raw.startswith(b"\xef\xbb\xbf")
    row = _rows(archive, "drafts_current.csv")[0]
    assert row["対象ID"] == "P0001"
    assert row["宛名"] == "髙橋 裕子"
    assert "① パートナー会" in row["件名"]
    assert "髙橋 裕子 様" in row["本文"]


@pytest.mark.parametrize(
    "value",
    ["=1+1", "+SUM(A1:A2)", "-2+3", "@cmd", "  =1+1", "\t+1", "\n-1", "\r\n@cmd"],
)
def test_csv_formula_guard_does_not_mutate_draft(value):
    recipient = _recipient(name=value, email="safe@example.com")
    key = "formula"
    draft = build_drafts(_event(), [recipient], _messages())[recipient.key_for(_event().event_id)]
    draft = Draft(
        key=key,
        mail_type=draft.mail_type,
        recipient=draft.recipient,
        to=draft.to,
        subject=value,
        body=value,
        status=draft.status,
    )
    before = deepcopy(asdict(draft))

    row = _rows(_zip_bytes(current={key: draft}), "drafts_current.csv")[0]

    assert row["宛名"] == "'" + value
    assert row["件名"] == "'" + value
    assert row["本文"] == "'" + value
    assert asdict(draft) == before
    assert draft.recipient.name == value
    assert draft.subject == value
    assert draft.body == value


def test_participant_and_company_ids_addresses_and_review_status():
    recipients = [
        _recipient("P0001", email="  person@example.com  "),
        _recipient("P0002", email="invalid＠example.com"),
        _recipient("P0003", email="review@example.com", address_status="needs_review"),
        _recipient(
            None,
            mail_type=MailType.REMINDER,
            company_id="C0001",
            company_name="株式会社確認",
            name="株式会社確認",
            email=None,
            address_status="needs_review",
        ),
    ]
    drafts = build_drafts(_event(), recipients, _messages())
    archive = _zip_bytes(current=drafts)
    rows = {row["出力ID"]: row for row in _rows(archive, "drafts_current.csv")}

    by_key = {draft.key: draft for draft in drafts.values()}
    participant = by_key[_event().event_id + "|P0001|invitation"]
    assert participant.to == ("person@example.com",)
    assert participant.status == "ready"
    assert rows[participant.key]["対象ID"] == "P0001"
    assert rows[participant.key]["宛先"] == "person@example.com"

    for pid in ("P0002", "P0003"):
        draft = by_key[_event().event_id + f"|{pid}|invitation"]
        assert draft.to == ()
        assert draft.status == "address_needs_review"
        assert rows[draft.key]["状態"] == "address_needs_review"
        assert rows[draft.key]["宛先"] == ""

    company = by_key[_event().event_id + "|C0001|reminder"]
    assert company.to == ()
    assert company.status == "address_needs_review"
    assert rows[company.key]["対象ID"] == "C0001"
    assert rows[company.key]["状態"] == "address_needs_review"
    assert company.body.startswith("株式会社確認 御中\n")


def test_participant_and_company_names_match_between_drafts_and_csv():
    recipients = [
        _recipient("P0001", name="髙橋 裕子", company_name="朝凪アーク電子株式会社"),
        _recipient(
            None,
            mail_type=MailType.REMINDER,
            company_id="C0001",
            company_name="株式会社確認",
            name="株式会社確認",
            address_status="needs_review",
        ),
    ]
    drafts = build_drafts(_event(), recipients, _messages())
    participant = drafts[_event().event_id + "|P0001|invitation"]
    company = drafts[_event().event_id + "|C0001|reminder"]

    assert participant.body.startswith("朝凪アーク電子株式会社\n髙橋 裕子 様\n")
    assert company.body.startswith("株式会社確認 御中\n")
    rows = {row["出力ID"]: row for row in _rows(_zip_bytes(current=drafts), "drafts_current.csv")}
    for draft in (participant, company):
        assert rows[draft.key]["本文"] == draft.body


def test_reminder_deadlines_and_overdue_message():
    within = _event(datetime(2027, 2, 9, 23, 59, tzinfo=TOKYO))
    overdue = _event(datetime(2027, 2, 10, 0, 0, tzinfo=TOKYO))
    reminder = _recipient(
        None,
        mail_type=MailType.REMINDER,
        company_id="C0001",
        company_name="株式会社確認",
        name="株式会社確認",
        address_status="needs_review",
    )
    within_body = build_drafts(within, [reminder], _messages())[reminder.key_for(within.event_id)].body
    overdue_body = build_drafts(overdue, [reminder], _messages())[reminder.key_for(overdue.event_id)].body

    for body in (within_body, overdue_body):
        assert "当初の提出期限：2027年01月19日（火）" in body
        assert "催促期限：2027年02月09日（火）" in body
    assert "期限までにご提出をお願いいたします。" in within_body
    assert "催促期限を過ぎています" not in within_body
    assert "催促期限を過ぎています。速やかにご提出をお願いいたします。" in overdue_body
    assert "期限までにご提出をお願いいたします。" not in overdue_body


def test_unprovided_attachments_match_body_and_csv():
    invitation = build_drafts(_event(), [_recipient()], _messages())
    reminder_recipient = _recipient(
        None,
        mail_type=MailType.REMINDER,
        company_id="C0001",
        company_name="株式会社確認",
        name="株式会社確認",
        address_status="needs_review",
    )
    reminder = build_drafts(_event(), [reminder_recipient], _messages())
    archive = _zip_bytes(current={**invitation, **reminder})
    for row in _rows(archive, "drafts_current.csv"):
        selected = (
            _event().attachment_names if row["種類"] == MailType.INVITATION.value
            else ("参加者情報登録シート.xlsx",)
        )
        expected = "、".join(f"{name}（実ファイル未提供）" for name in selected)
        assert row["必要添付"] == expected
        assert "【添付予定】\n" in row["本文"]
        for name in selected:
            assert f"・{name}（実ファイル未提供）" in row["本文"]


def test_changed_csv_uses_current_draft_when_changed_draft_is_stale():
    current = build_drafts(_event(), [_recipient()], _messages())
    key, current_draft = next(iter(current.items()))
    stale_draft = replace(current_draft, subject="古い件名", body="古い本文")

    archive = _zip_bytes(current=current, changed={key: stale_draft})

    current_row = _rows(archive, "drafts_current.csv")[0]
    changed_row = _rows(archive, "drafts_changed.csv")[0]
    assert changed_row == current_row
    assert changed_row["件名"] == current_draft.subject
    assert changed_row["本文"] == current_draft.body
    assert "古い本文" not in changed_row["本文"]


def test_zip_files_counts_rows_revoked_filtering_and_empty_badge_omissions():
    current = build_drafts(_event(), [_recipient("P0001"), _recipient("P0002")], _messages())
    current_key = next(iter(current))
    changed = {current_key: current[current_key], "outside|invitation": current[current_key]}
    revoked = (current_key, "revoked-b", "revoked-a", "revoked-b")
    archive = _zip_bytes(
        current=current,
        changed=changed,
        revoked=revoked,
        empty_badges=True,
    )

    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        assert bundle.namelist() == [
            "drafts_current.csv",
            "drafts_changed.csv",
            "revoked.csv",
            "snapshot.json",
            "metrics.json",
            "manifest.json",
        ]
    current_rows = _rows(archive, "drafts_current.csv")
    changed_rows = _rows(archive, "drafts_changed.csv")
    revoked_rows = _rows(archive, "revoked.csv")
    manifest = _json(archive, "manifest.json")
    assert len(current_rows) == manifest["counts"]["drafts_current"] == 2
    assert [row["出力ID"] for row in changed_rows] == [current_key]
    assert manifest["counts"]["drafts_changed"] == 1
    assert [row["失効ID"] for row in revoked_rows] == ["revoked-a", "revoked-b"]
    assert manifest["counts"]["revoked"] == 2
    assert current_key not in {row["失効ID"] for row in revoked_rows}
    assert {item["file"] for item in manifest["omissions"]} == {
        "badges_current.pdf", "badges_changed.pdf"
    }
    assert manifest["files"] == [
        "drafts_current.csv",
        "drafts_changed.csv",
        "revoked.csv",
        "snapshot.json",
        "metrics.json",
        "manifest.json",
    ]


def test_legacy_committed_snapshot_fingerprints_are_restorable(monkeypatch):
    import app
    from llm import AudienceGeneration

    # origin/codex/team-integration の build_drafts() で事前計算した旧版の固定値。
    legacy_output_fingerprints = {
        "event-2027-partner-kai|P0011|invitation":
            "9ff544a5b6483bc732425b0597086c7cf647a7f68759236e2704bda266099bfd",
        "event-2027-partner-kai|P0011|attendance_check":
            "b6aafb5186bcbc0ca357c8bb742e3312ede6e62832cd6582cd02f8b78e045128",
        "event-2027-partner-kai|candidate: 朝凪アーク電子株式会社 |reminder":
            "468998358ab1e16cbfb168ea0dd3d3ca9917aee707f4e44d92391bff3237689b",
    }
    event = _event(datetime(2027, 2, 10, 12, 0, tzinfo=TOKYO))
    base_participant = next(
        participant
        for participant in import_roster(DATA_DIR / "roster_v1.csv").participants
        if participant.participant_id == "P0011"
    )
    participants = (replace(
        base_participant,
        name="　髙橋 裕子　様　",
        company_name=" 朝凪アーク電子株式会社 ",
        rsvp=RSVP.UNKNOWN,
        submission_status=SubmissionStatus.MISSING,
    ),)
    parts = app.decode_accepted_parts(_messages())
    records, _ = app.materialize_outputs(event, (), participants, parts)
    committed = {
        "event": event,
        "participants": participants,
        "companies": (),
        "records": records,
        "message_parts": parts,
        "version": 1,
        "model_id": "legacy-model",
        "generation_source": "実モデル生成",
        "created_at": "2027-02-04T12:00:00+09:00",
        "tone": app.TONES[0],
        "source_label": "旧版確定版",
    }
    class SessionState(dict):
        __getattr__ = dict.__getitem__
        __setattr__ = dict.__setitem__

    monkeypatch.setattr(app.st, "session_state", SessionState())
    app.st.session_state.editing = {
        "event": event,
        "participants": participants,
        "companies": (),
        "tone": app.TONES[0],
    }
    app.st.session_state.committed = committed
    app.st.session_state.message_cache = {
        audience.value: AudienceGeneration(
            audience=audience.value, messages=parts[audience.value]
        )
        for audience in Audience
    }
    snapshot = json.loads(json.dumps(app.snapshot_for_committed(committed)))
    snapshot["accepted"]["output_fingerprints"] = legacy_output_fingerprints

    # E以後のbadge.dept_titleを模擬しても、旧ZIPではその1項目だけを全件照合で除外する。
    original_materialize = app.materialize_outputs
    def with_era_badge_payload(*args, **kwargs):
        records, drafts = original_materialize(*args, **kwargs)
        return ({
            key: replace(record, payload={**record.payload, "dept_title": record.payload["line1"]})
            if record.kind == "badge" else record
            for key, record in records.items()
        }, drafts)
    monkeypatch.setattr(app, "materialize_outputs", with_era_badge_payload)

    app.st.session_state.clear()
    app.restore_snapshot(json.dumps(snapshot, ensure_ascii=False).encode("utf-8"))

    restored = app.st.session_state.committed
    assert restored is not None
    assert {
        key: app.output_fingerprint(record) for key, record in restored["records"].items()
    } == legacy_output_fingerprints
    invitation = restored["drafts"]["event-2027-partner-kai|P0011|invitation"]
    company = restored["drafts"][
        "event-2027-partner-kai|candidate: 朝凪アーク電子株式会社 |reminder"
    ]
    assert invitation.body.startswith(" 朝凪アーク電子株式会社 \n　髙橋 裕子　様　 様\n")
    assert "・会場地図.pdf（実ファイル未提供）" in invitation.body
    assert company.body.startswith(" 朝凪アーク電子株式会社  様\n")
    assert app.st.session_state.metrics == {
        "api_calls": 0,
        "message_reuse": True,
        "restored": True,
        "response_metadata": {},
    }
    assert all("dept_title" not in record.payload for record in restored["records"].values())

    # 保存し直したlegacy Recordsも同じ厳密経路で再度復元できる。
    saved_again = json.dumps(app.snapshot_for_committed(restored), ensure_ascii=False)
    app.st.session_state.clear()
    app.restore_snapshot(saved_again.encode("utf-8"))
    assert app.st.session_state.committed["records"] == restored["records"]

    # 非空名札を含む旧acceptedでfallbackを実証する。
    confirmed_person = replace(participants[0], rsvp=RSVP.CONFIRMED)
    badge_records, badge_drafts = original_materialize(
        event, (), (confirmed_person,), parts, email_template_version=1,
    )
    badge_records = {
        key: replace(record, payload={
            field: value for field, value in record.payload.items() if field != "dept_title"
        }) if record.kind == "badge" else record
        for key, record in badge_records.items()
    }
    assert any(record.kind == "badge" for record in badge_records.values())
    with_badge = {
        "event": event, "participants": (confirmed_person,), "companies": (),
        "records": badge_records, "drafts": badge_drafts, "message_parts": parts,
        "version": 1, "model_id": "legacy-model", "generation_source": "実モデル生成",
        "created_at": "2027-02-04T12:00:00+09:00", "tone": app.TONES[0],
        "source_label": "名札あり旧版", "email_template_version": 1,
        "send_absence_report": False,
    }
    app.st.session_state.editing = {
        "event": event, "participants": (confirmed_person,), "companies": (),
        "tone": app.TONES[0], "send_absence_report": False,
    }
    app.st.session_state.committed = with_badge
    with_badge_snapshot = json.loads(json.dumps(
        app.snapshot_for_committed(with_badge), ensure_ascii=False
    ))
    app.st.session_state.clear()
    app.restore_snapshot(json.dumps(with_badge_snapshot, ensure_ascii=False).encode("utf-8"))
    restored_badges = app.st.session_state.committed["records"]
    assert any(record.kind == "badge" for record in restored_badges.values())
    assert all("dept_title" not in record.payload for record in restored_badges.values())

    # badgeだけの救済で、変更されたmail指紋を見過ごしてはいけない。
    mail_key = next(key for key, record in badge_records.items() if record.kind == "mail")
    with_badge_snapshot["accepted"]["output_fingerprints"][mail_key] = "0" * 64
    app.st.session_state.clear()
    with pytest.raises(ValueError, match="出力指紋"):
        app.restore_snapshot(json.dumps(with_badge_snapshot, ensure_ascii=False).encode("utf-8"))


def test_sample_invitation_actions_salutations_and_participant_ids():
    partner = build_drafts(_event(), [_recipient()], _messages())
    partner_body = next(iter(partner.values())).body
    assert "参加者ID：P0001" in partner_body
    assert "出欠のご返信" in partner_body
    assert "参加者情報登録シートへのご記入" in partner_body
    assert "2027年01月19日" in partner_body and "2027年02月12日" in partner_body
    assert "持ち物：名刺、参加者ID（P0001形式）" in partner_body

    for audience in (Audience.EMPLOYEE, Audience.MANAGER):
        recipient = _recipient(
            audience=audience, name="山﨑 奈々 さん", department="",
        )
        body = build_drafts(_event(), [recipient], _messages())[recipient.key_for(_event().event_id)].body
        assert body.startswith("山﨑 奈々 さん\n")
        assert "さん さん" not in body
        assert "担当パートナーの確認" in body
        assert "参加者ID：P0001" in body
        assert not body.startswith("　")
    employee = _recipient(audience=Audience.EMPLOYEE, name="渡邊 翔太", department="企画部")
    body = build_drafts(_event(), [employee], _messages())[employee.key_for(_event().event_id)].body
    assert body.startswith("企画部　渡邊 翔太 さん\n")

    speaker = _recipient(audience=Audience.SPEAKER, name="髙橋 裕子 様")
    body = build_drafts(_event(), [speaker], _messages())[speaker.key_for(_event().event_id)].body
    assert body.startswith("朝凪アーク電子株式会社\n髙橋 裕子 様\n")
    assert "様 様" not in body
    assert "ご出席の可否、名札（会社・所属・氏名）の表記、機材の希望" in body


def test_each_mail_sample_purpose_and_fixed_thanks_feedback():
    event = _event()
    attendance = _recipient(mail_type=MailType.ATTENDANCE_CHECK)
    body = build_drafts(event, [attendance], _messages())[attendance.key_for(event.event_id)].body
    assert "出席または欠席のご返信" in body
    assert "返信期限（催促期限）：2027年02月09日（火）" in body
    assert "名簿確定日：2027年02月12日（金）" in body
    assert "行き違いで失礼いたしました" in body
    assert "返信をもって確認" not in body

    for audience, appreciation, request in (
        (Audience.PARTNER, "ご参加いただき、誠にありがとうございました。", "当日のご感想"),
        (Audience.EMPLOYEE, "運営にご協力いただき、誠にありがとうございました。", "運営改善"),
        (Audience.MANAGER, "運営にご協力いただき、誠にありがとうございました。", "運営改善"),
        (Audience.SPEAKER, "登壇者としてご協力いただき、誠にありがとうございました。", "進行や機材"),
    ):
        recipient = _recipient(
            mail_type=MailType.THANKS, audience=audience,
            actual_attendance=Attendance.ATTENDED,
        )
        draft = build_drafts(event, [recipient], _messages())[recipient.key_for(event.event_id)]
        assert "開催日：2027年03月05日（金）" in draft.body
        assert f"会場：{event.venue}" in draft.body
        assert appreciation in draft.body and request in draft.body
        assert "モックの前文です。" in draft.body and "モックの結文です。" in draft.body
        assert draft.attachments == ()


def test_attachment_selection_is_shared_by_body_and_csv_and_never_inferred():
    event = _event()
    event = replace(event, attachment_names=(*event.attachment_names, "未分類メモ.txt"))
    recipients = [
        _recipient("P0001"),
        _recipient("P0002", audience=Audience.EMPLOYEE),
        _recipient("P0003", audience=Audience.SPEAKER),
        _recipient("P0004", mail_type=MailType.ATTENDANCE_CHECK),
        _recipient("P0005", mail_type=MailType.THANKS, actual_attendance=Attendance.ATTENDED),
        _recipient(None, mail_type=MailType.REMINDER, company_id="C1", name="会社"),
    ]
    drafts = build_drafts(event, recipients, _messages())
    expected = {
        (None, MailType.INVITATION): _event().attachment_names,
        (Audience.PARTNER, MailType.INVITATION): _event().attachment_names,
        (Audience.EMPLOYEE, MailType.INVITATION): ("会場地図.pdf", "プログラム.pdf"),
        (Audience.SPEAKER, MailType.INVITATION): ("会場地図.pdf", "プログラム.pdf"),
        (Audience.PARTNER, MailType.ATTENDANCE_CHECK): (),
        (Audience.PARTNER, MailType.THANKS): (),
        (None, MailType.REMINDER): ("参加者情報登録シート.xlsx",),
    }
    for draft in drafts.values():
        key = (draft.recipient.audience, draft.mail_type)
        assert draft.attachments == expected[key]
        assert "未分類メモ.txt" not in draft.body
        for name in _event().attachment_names:
            assert (name in draft.body) == (name in draft.attachments)
    for row in _rows(_zip_bytes(current=drafts), "drafts_current.csv"):
        draft = drafts[row["出力ID"]]
        listed = tuple(draft.attachments or ())
        assert row["必要添付"] == "、".join(f"{name}（実ファイル未提供）" for name in listed)
        assert (row["種類"] != MailType.THANKS.value) or not row["必要添付"]


def test_absence_report_is_fixed_transparent_and_without_attachments_or_kimi_prose():
    event = _event()
    recipient = _recipient(
        mail_type=MailType.THANKS, actual_attendance=Attendance.ABSENT,
    )
    assert build_drafts(event, [recipient], _messages()) == {}
    draft = build_drafts(
        event, [recipient], _messages(), send_absence_report=True,
    )[recipient.key_for(event.event_id)]
    assert "【開催報告】" in draft.subject
    assert "モックの前文です。" not in draft.body and "モックの結文です。" not in draft.body
    assert "お礼" not in draft.body and "次回" not in draft.body
    assert "お約束するものではありません" not in draft.body
    assert draft.attachments == ()
    row = _rows(_zip_bytes(current={draft.key: draft}), "drafts_current.csv")[0]
    assert row["用途"] == "開催報告（実参加欠席確認済み）"
    assert row["必要添付"] == ""

    # Direct legacy calls cannot accidentally turn an absence into attendee thanks.
    legacy = build_drafts(
        event, [recipient], _messages(), email_template_version=1,
        send_absence_report=True,
    )[recipient.key_for(event.event_id)]
    assert "開催内容の記録としてご確認ください" in legacy.body
    assert "モックの前文です。" not in legacy.body


def test_absence_policy_uses_only_explicit_actual_attendance_and_event_boundary():
    base = next(p for p in import_roster(DATA_DIR / "roster_v1.csv").participants
                if p.participant_id == "P0011")
    absent = replace(base, actual_attendance=Attendance.ABSENT, rsvp=RSVP.UNKNOWN)
    at_end = _event(datetime(2027, 3, 5, 18, 0, tzinfo=TOKYO))
    after = _event(datetime(2027, 3, 5, 18, 1, tzinfo=TOKYO))
    assert not select_recipients(at_end, (), (absent,), MailType.THANKS, send_absence_report=True)
    assert not select_recipients(after, (), (absent,), MailType.THANKS)
    selected = select_recipients(after, (), (absent,), MailType.THANKS, send_absence_report=True)
    assert len(selected) == 1 and selected[0].actual_attendance == Attendance.ABSENT
    assert not select_recipients(
        after, (), (replace(base, rsvp=RSVP.DECLINED),), MailType.THANKS,
        send_absence_report=True,
    )
    assert not select_recipients(
        after, (), (replace(absent, actual_attendance=Attendance.UNKNOWN),), MailType.THANKS,
        send_absence_report=True,
    )
    assert not select_recipients(
        after, (), (replace(absent, audience=Audience.EMPLOYEE),), MailType.THANKS,
        send_absence_report=True,
    )
    assert not select_recipients(
        after, (), (replace(absent, excluded=True),), MailType.THANKS,
        send_absence_report=True,
    )
    company = Company(base.company_name, company_id="C1", actual_attendance={"P0011": Attendance.ATTENDED})
    attended = select_recipients(
        after, (company,), (absent,), MailType.THANKS, send_absence_report=True,
    )
    assert len(attended) == 1 and attended[0].actual_attendance == Attendance.ATTENDED


def test_new_template_sanitizes_only_cached_attachment_claims():
    parts = deepcopy(_messages())
    parts[Audience.PARTNER.value][MailType.INVITATION.value].update(
        opening="資料を添付いたしました。", closing="同封の資料をご確認ください。",
    )
    event = _event()
    recipient = _recipient()
    new = build_drafts(event, [recipient], parts)[recipient.key_for(event.event_id)]
    assert "添付いたしました" not in new.body and "同封の資料" not in new.body
    assert new.body.count("平素よりお世話になっております。") == 1
    assert new.body.count("ご確認のほど、よろしくお願いいたします。") >= 1
    legacy = build_drafts(
        event, [recipient], parts, email_template_version=1,
    )[recipient.key_for(event.event_id)]
    assert "資料を添付いたしました。" in legacy.body
    assert "同封の資料をご確認ください。" in legacy.body


def test_missing_registration_sheet_does_not_assume_sheet_submission():
    event = replace(_event(), attachment_names=("会場地図.pdf", "プログラム.pdf"))
    for recipient in (
        _recipient(),
        _recipient(None, mail_type=MailType.REMINDER, company_id="C1", name="会社"),
    ):
        draft = build_drafts(event, [recipient], _messages())[recipient.key_for(event.event_id)]
        assert "登録シート" not in draft.body
        assert "事務局へ" in draft.body


def _all_drafts(event, participants):
    drafts = {}
    for mail_type in MailType:
        recipients = select_recipients(event, (), participants, mail_type)
        drafts.update(build_drafts(event, recipients, _messages()))
    return drafts


def test_provided_roster_v1_and_v1_to_v2_diff_use_mock_message_parts():
    event_v1 = _event()
    roster_v1 = import_roster(DATA_DIR / "roster_v1.csv").participants
    roster_v2 = import_roster(DATA_DIR / "roster_v2.csv").participants
    drafts_v1 = _all_drafts(event_v1, roster_v1)
    drafts_v2 = _all_drafts(event_v1, roster_v2)

    assert len(drafts_v1) == 219
    changed = {
        key: draft for key, draft in drafts_v2.items()
        if key not in drafts_v1 or drafts_v1[key] != draft
    }
    revoked = tuple(key for key in drafts_v1 if key not in drafts_v2)
    assert set(changed) == {
        event_v1.event_id + "|P0081|invitation",
        event_v1.event_id + "|P0081|attendance_check",
        event_v1.event_id + "|P0203|invitation",
    }
    assert set(revoked) == {
        event_v1.event_id + "|P0039|invitation",
        event_v1.event_id + "|P0057|attendance_check",
        event_v1.event_id + "|P0096|attendance_check",
        event_v1.event_id + "|P0136|attendance_check",
        event_v1.event_id + "|P0184|invitation",
    }
    assert any(draft.recipient.name == "髙橋 裕子" for draft in drafts_v1.values())

    archive_v1 = _zip_bytes(current=drafts_v1, event=event_v1)
    manifest_v1 = _json(archive_v1, "manifest.json")
    assert len(_rows(archive_v1, "drafts_current.csv")) == manifest_v1["counts"]["drafts_current"] == 219
    assert _rows(archive_v1, "drafts_changed.csv") == []

    archive_diff = _zip_bytes(
        current=drafts_v2,
        changed=changed,
        revoked=revoked,
        event=event_v1,
    )
    manifest_diff = _json(archive_diff, "manifest.json")
    assert manifest_diff["counts"] == {
        "drafts_current": len(drafts_v2),
        "drafts_changed": 3,
        "revoked": 5,
    }
    assert len(_rows(archive_diff, "drafts_current.csv")) == len(drafts_v2)
    assert {row["出力ID"] for row in _rows(archive_diff, "drafts_changed.csv")} == set(changed)
    assert {row["失効ID"] for row in _rows(archive_diff, "revoked.csv")} == set(revoked)
