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
from schemas import Audience, MailType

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


def test_apptest_unknown_audience_is_retained_and_generation_stopped(at):
    rows = list(csv.DictReader(io.StringIO(ROSTER_V1.read_text(encoding="utf-8-sig"))))
    rows[0]["参加区分"] = "顧問"
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)

    at.file_uploader(key="roster_csv_uploader").upload("unknown_audience.csv", output.getvalue().encode("utf-8"), "text/csv")
    at.button(key="load_uploaded_inputs_button").click().run()
    assert not at.exception
    assert at.session_state["editing"]["participants"][0].audience is None
    assert any("参加区分が未入力または不明" in error.value for error in at.error)

    at.button(key="apply_generate_button").click().run()
    assert not at.exception
    assert at.session_state["committed"] is None
    assert any("不明な参加区分" in error.value for error in at.error)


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

    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        for name in archive.namelist():
            if name.endswith((".csv", ".json")):
                text = archive.read(name).decode("utf-8-sig")
                assert "__undetermined_preview_" not in text
    assert set(at.session_state["committed"]["drafts"]) == original_keys
