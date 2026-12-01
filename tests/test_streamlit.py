from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

import app
import llm
from schemas import RSVP, Audience, MailType

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app.py"
ROSTER_V1 = ROOT / "demo" / "provided" / "data" / "roster_v1.csv"
UNDETERMINED_IDS = {f"__undetermined_preview_{audience.value}__" for audience in Audience}


def payload(audience: str) -> str:
    return json.dumps({
        "audience": audience,
        "messages": {
            kind: {
                "subject_fragment": f"{audience}-{kind}",
                "opening": f"{audience}向けの丁寧な導入文です。",
                "closing": "よろしくお願いいたします。",
            }
            for kind in llm.MESSAGE_KINDS
        },
    }, ensure_ascii=False)


class StubClient:
    """公開APIを呼ばず、正常JSONまたは不正JSONを返すAppTest用の非同期client。"""

    def __init__(self, mode: dict[str, bool]):
        self.mode = mode
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        audience = kwargs["messages"][0]["content"].split("区分 ")[1].split(" ")[0]
        content = "not-json" if self.mode["invalid_json"] else payload(audience)
        return SimpleNamespace(
            _request_id=f"req-{audience}",
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=20, total_tokens=30),
            choices=[SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=content),
            )],
        )


@pytest.fixture
def model_mode():
    return {"invalid_json": False}


@pytest.fixture
def at(monkeypatch, model_mode):
    real_generate = llm.generate_message_parts

    def mocked_generate(context=None, audiences=llm.AUDIENCES, **kwargs):
        kwargs["client"] = StubClient(model_mode)
        return real_generate(context, audiences, **kwargs)

    monkeypatch.setattr(llm, "generate_message_parts", mocked_generate)
    return AppTest.from_file(str(APP), default_timeout=120).run()


def load_v1(at: AppTest) -> None:
    at.button(key="load_demo_v1_button").click().run()
    at.date_input(key="as_of_date_input").set_value(date(2027, 2, 4)).run()
    assert not at.exception


def generate_v1(at: AppTest) -> bytes:
    load_v1(at)
    at.button(key="apply_generate_button").click().run()
    assert not at.exception
    committed = at.session_state["committed"]
    assert committed["version"] == 1
    assert at.session_state["metrics"]["api_calls"] == 4
    return at.session_state["zip_bytes"]


def test_apptest_v1_to_v2_and_real_data_summary(at):
    first_zip = generate_v1(at)
    committed = at.session_state["committed"]
    assert len(committed["drafts"]) == 219
    assert sum(record.kind == "badge" for record in committed["records"].values()) == 151
    assert metric_values(at)["取込行数"] == "202"
    assert any("2027-02-04" in caption.value for caption in at.caption)
    assert any("確定版: v1（下書き219件／名札151枚／失効出力0件）" in caption.value for caption in at.caption)
    assert any("取込" in markdown.value and "ZIP" in markdown.value for markdown in at.markdown)

    with zipfile.ZipFile(io.BytesIO(first_zip)) as archive:
        current_drafts = list(csv.DictReader(io.StringIO(archive.read("drafts_current.csv").decode("utf-8-sig"))))
        assert len(current_drafts) == 219
        assert json.loads(archive.read("snapshot.json"))["version"] == 1

    at.button(key="load_demo_v2_button").click().run()
    assert metric_values(at)["取込行数"] == "203"
    assert metric_values(at)["未確定の業務変更"] == "7"
    assert any("4 / 0 / 2" in caption.value for caption in at.caption)

    at.button(key="apply_generate_button").click().run()
    assert not at.exception
    current = at.session_state["committed"]
    previous = at.session_state["previous_committed"]
    assert current["version"] == 2
    assert at.session_state["metrics"]["api_calls"] == 0
    badge_counts = app.badge_change_counts(current["changes"], current["records"], previous["records"])
    assert badge_counts == (4, 0, 2)
    assert all(any(participant_id in key for key in current["changes"].revoked)
               for participant_id in ("P0039", "P0184"))
    assert any("v2" in success.value for success in at.success)
    assert metric_values(at)["失効"] == str(len(current["changes"].revoked))
    assert any("4 / 0 / 2" in caption.value for caption in at.caption)
    assert any("P0039" in code.value and "P0184" in code.value for code in at.code)


def metric_values(at: AppTest) -> dict[str, str]:
    return {metric.label: metric.value for metric in at.metric}


def roster_rows() -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(ROSTER_V1.read_text(encoding="utf-8-sig"))))


def roster_csv(rows: list[dict[str, str]]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def upload_roster(at: AppTest, rows: list[dict[str, str]], name: str = "roster.csv") -> None:
    at.file_uploader(key="roster_csv_uploader").upload(name, roster_csv(rows), "text/csv")
    at.button(key="load_uploaded_inputs_button").click().run()
    assert not at.exception


@pytest.mark.parametrize(("column", "value", "field_name", "label"), [
    ("参加区分", "顧問", "audience", "参加区分"),
    ("出欠", "保留", "rsvp", "出欠"),
    ("提出状況", "確認中", "submission_status", "提出状況"),
])
def test_apptest_unknown_value_is_retained_and_generation_stopped(at, column, value, field_name, label):
    rows = roster_rows()
    rows[0][column] = value
    upload_roster(at, rows, "unknown_value.csv")
    assert getattr(at.session_state["editing"]["participants"][0], field_name) is None
    assert any(label in error.value for error in at.error)

    at.button(key="apply_generate_button").click().run()
    assert not at.exception
    assert at.session_state["committed"] is None
    assert at.session_state["zip_bytes"] is None
    assert any(label in error.value for error in at.error)


def test_apptest_as_of_caption_follows_input_in_same_run(at):
    load_v1(at)
    at.date_input(key="as_of_date_input").set_value(date(2027, 2, 10)).run()
    assert not at.exception
    assert any("編集中の基準日時: 2027-02-10" in caption.value for caption in at.caption)
    assert not any("編集中の基準日時: 2027-02-04" in caption.value for caption in at.caption)


def unanswered_attendance_check_ids(committed: dict) -> list[str]:
    ids = sorted({
        draft.recipient.participant_id for draft in committed["drafts"].values()
        if draft.recipient.mail_type == MailType.ATTENDANCE_CHECK
        and draft.recipient.address_status == "confirmed"
    })
    participants = {p.participant_id: p for p in committed["participants"]}
    return [pid for pid in ids
            if participants[pid].rsvp == RSVP.UNKNOWN and not participants[pid].excluded]


@pytest.mark.parametrize("pick", ["first", "last"])
def test_apptest_one_unanswered_to_attending_adds_one_badge_without_inference(at, pick):
    generate_v1(at)
    v1 = at.session_state["committed"]
    candidates = unanswered_attendance_check_ids(v1)
    assert candidates
    target = candidates[0] if pick == "first" else candidates[-1]

    rows = roster_rows()
    changed = [row for row in rows if row["参加者ID"] == target]
    assert len(changed) == 1 and changed[0]["出欠"] == "未回答"
    changed[0]["出欠"] = "出席"
    upload_roster(at, rows, "one_row_change.csv")
    assert metric_values(at)["未確定の業務変更"] == "1"
    assert any("未確定の名札差分（新規 / 更新 / 失効）: 1 / 0 / 0" in caption.value for caption in at.caption)

    at.button(key="apply_generate_button").click().run()
    assert not at.exception
    current = at.session_state["committed"]
    previous = at.session_state["previous_committed"]
    assert current["version"] == 2
    assert at.session_state["metrics"]["api_calls"] == 0
    assert app.badge_change_counts(current["changes"], current["records"], previous["records"]) == (1, 0, 0)
    revoked = list(current["changes"].revoked)
    assert revoked and all(target in key for key in revoked)
    assert any(target in key and MailType.ATTENDANCE_CHECK.value in key for key in revoked)

    with zipfile.ZipFile(io.BytesIO(at.session_state["zip_bytes"])) as archive:
        assert json.loads(archive.read("snapshot.json"))["version"] == 2


def test_apptest_invalid_json_preserves_previous_version_and_zip(at, model_mode):
    old_zip = generate_v1(at)
    old_committed = at.session_state["committed"]
    old_cache = at.session_state["message_cache"].copy()

    at.selectbox(key="tone_select").select("要点中心").run()
    model_mode["invalid_json"] = True
    at.button(key="apply_generate_button").click().run()

    assert not at.exception
    assert at.session_state["committed"] is old_committed
    assert at.session_state["committed"]["version"] == 1
    assert at.session_state["zip_bytes"] == old_zip
    assert at.session_state["previous_committed"] is None
    assert at.session_state["message_cache"] == old_cache
    assert at.session_state["metrics"]["api_calls"] == 4
    assert "不正" in at.session_state["last_error"] or "JSON" in at.session_state["last_error"]
    assert any("旧版・旧ZIPは保持しています" in error.value for error in at.error)


def test_apptest_snapshot_restore_supports_cached_diff_update(at):
    with zipfile.ZipFile(io.BytesIO(generate_v1(at))) as archive:
        snapshot = archive.read("snapshot.json")

    restored = AppTest.from_file(str(APP), default_timeout=120).run()
    restored.file_uploader(key="snapshot_uploader").upload("snapshot.json", snapshot, "application/json")
    restored.button(key="snapshot_restore_button").click().run()
    assert not restored.exception
    assert restored.session_state["committed"]["version"] == 1
    assert restored.session_state["metrics"]["restored"] is True

    restored.button(key="load_demo_v2_button").click().run()
    restored.button(key="apply_generate_button").click().run()
    assert not restored.exception
    assert restored.session_state["committed"]["version"] == 2
    assert restored.session_state["metrics"]["api_calls"] == 0
    assert restored.session_state["metrics"]["message_reuse"] is True
    previous = restored.session_state["previous_committed"]
    current = restored.session_state["committed"]
    assert app.badge_change_counts(current["changes"], current["records"], previous["records"]) == (4, 0, 2)


def test_apptest_four_audience_previews_have_distinct_ids_and_stay_out_of_zip(at):
    archive_bytes = generate_v1(at)
    committed = at.session_state["committed"]
    original_keys = set(committed["drafts"])

    at.selectbox(key="mail_type_preview_select").select(MailType.THANKS).run()
    assert not at.exception
    previews = app.build_undetermined_previews(
        committed["event"], MailType.THANKS, committed["message_parts"]
    )
    assert len(previews) == 4
    assert {draft.recipient.participant_id for draft in previews.values()} == UNDETERMINED_IDS
    assert len(set(previews)) == 4
    assert not set(previews) & original_keys
    preview_expanders = [expander for expander in at.expander if "／" in expander.label]
    assert len(preview_expanders) == 4
    assert {expander.label.split("／", 1)[0] for expander in preview_expanders} == set(app.AUDIENCE_LABELS.values())

    # プレビュー表示後に実際にダウンロードされるZIPを読み直す。
    assert at.session_state["zip_bytes"] == archive_bytes
    with zipfile.ZipFile(io.BytesIO(at.session_state["zip_bytes"])) as archive:
        for name in archive.namelist():
            if name.endswith((".csv", ".json")):
                text = archive.read(name).decode("utf-8-sig")
                assert "__undetermined_preview_" not in text
    assert set(at.session_state["committed"]["drafts"]) == original_keys


def test_apptest_preview_body_tracks_selected_id_and_matches_csv(at):
    archive_bytes = generate_v1(at)
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        rows = {row["出力ID"]: row for row in csv.DictReader(io.StringIO(
            archive.read("drafts_current.csv").decode("utf-8-sig")
        ))}
    committed = at.session_state["committed"]
    keys = sorted(
        key for key, draft in committed["drafts"].items()
        if draft.mail_type == MailType.INVITATION
    )
    assert len(keys) >= 2
    for key in keys[:2]:
        at.selectbox(key="draft_preview_select").select(key).run()
        assert not at.exception
        draft = committed["drafts"][key]
        widget = next(item for item in at.text_area
                      if item.key == f"draft_body_preview_v1_{key}")
        assert widget.value == rows[key]["本文"] == draft.body
        assert rows[key]["件名"] == draft.subject
        assert rows[key]["宛先"] == "、".join(draft.to)
        assert any(f"**件名:** {draft.subject}" in item.value for item in at.markdown)


def test_apptest_absence_option_default_v1_to_v2_and_repeated_snapshot_restore(at):
    load_v1(at)
    option = at.checkbox(key="absence_report_checkbox")
    assert option.value is False and option.disabled is True
    at.date_input(key="as_of_date_input").set_value(date(2027, 3, 6)).run()
    at.checkbox(key="absence_report_checkbox").check().run()
    at.button(key="apply_generate_button").click().run()
    assert not at.exception
    committed = at.session_state["committed"]
    assert committed["send_absence_report"] is True
    assert committed["email_template_version"] == 2
    assert at.session_state["metrics"]["api_calls"] == 4
    first_snapshot = None
    with zipfile.ZipFile(io.BytesIO(at.session_state["zip_bytes"])) as archive:
        first_snapshot = archive.read("snapshot.json")
        decoded = json.loads(first_snapshot)
        assert decoded["send_absence_report"] is True
        assert decoded["accepted"]["send_absence_report"] is True
        assert decoded["accepted"]["email_template_version"] == 2

    at.button(key="load_demo_v2_button").click().run()
    assert at.session_state["editing"]["send_absence_report"] is True
    at.button(key="apply_generate_button").click().run()
    assert not at.exception
    assert at.session_state["metrics"]["api_calls"] == 0
    assert at.session_state["committed"]["send_absence_report"] is True
    with zipfile.ZipFile(io.BytesIO(at.session_state["zip_bytes"])) as archive:
        saved_again = archive.read("snapshot.json")

    for content in (first_snapshot, saved_again):
        restored = AppTest.from_file(str(APP), default_timeout=120).run()
        restored.file_uploader(key="snapshot_uploader").upload("snapshot.json", content, "application/json")
        restored.button(key="snapshot_restore_button").click().run()
        assert not restored.exception
        assert restored.session_state["editing"]["send_absence_report"] is True
        assert restored.session_state["committed"]["send_absence_report"] is True
        assert restored.checkbox(key="absence_report_checkbox").value is True


def test_apptest_legacy_template_plus_absence_option_is_rejected(at):
    with zipfile.ZipFile(io.BytesIO(generate_v1(at))) as archive:
        snapshot = json.loads(archive.read("snapshot.json"))
    snapshot["send_absence_report"] = True
    snapshot["accepted"]["email_template_version"] = 1
    snapshot["accepted"]["send_absence_report"] = True
    restored = AppTest.from_file(str(APP), default_timeout=120).run()
    restored.file_uploader(key="snapshot_uploader").upload(
        "snapshot.json", json.dumps(snapshot, ensure_ascii=False).encode("utf-8"), "application/json"
    )
    restored.button(key="snapshot_restore_button").click().run()
    assert any("旧メールテンプレート版では開催報告" in item.value for item in restored.error)
    assert restored.session_state["committed"] is None
