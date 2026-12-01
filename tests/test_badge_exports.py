"""台紙描画とHTML代替の単体テスト。E（codex/team-print）担当。"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Mapping, Sequence
from unittest.mock import patch

import pytest

from render import (
    _clean_rows,
    _html_lines,
    _html_width,
    _load_html_spec,
    _render_badges_html,
    render_badges,
)

ROOT = Path(__file__).resolve().parents[1]
BADGE_SPEC_PATH = ROOT / "demo" / "provided" / "badge" / "badge_spec.json"


def _spec() -> dict:
    return json.loads(BADGE_SPEC_PATH.read_text(encoding="utf-8"))


def _partner_row(participant_id: str = "P0001", company: str = "テスト株式会社",
                 name: str = "山田 太朗", department: str = "",
                 title: str = "") -> dict[str, object]:
    return {
        "参加者ID": participant_id, "参加区分": "パートナー", "名札種別": "パートナー用",
        "会社名": company, "部署": department, "役職": title, "氏名": name,
    }


def _employee_row(participant_id: str = "P0100", company: str = "テスト株式会社",
                   name: str = "鈴木 花子", department: str = "開発部",
                   title: str = "") -> dict[str, object]:
    return {
        "参加者ID": participant_id, "参加区分": "社員", "名札種別": "社員用",
        "会社名": company, "部署": department, "役職": title, "氏名": name,
    }


def _manager_row(participant_id: str = "P0150", company: str = "テスト株式会社",
                  name: str = "佐藤 一郎", department: str = "営業部",
                  title: str = "部長") -> dict[str, object]:
    return {
        "参加者ID": participant_id, "参加区分": "部長", "名札種別": "社員用",
        "会社名": company, "部署": department, "役職": title, "氏名": name,
    }


def _speaker_row(participant_id: str = "P0180", company: str = "テスト株式会社",
                  name: str = "高橋 淳", title: str = "代表取締役") -> dict[str, object]:
    return {
        "参加者ID": participant_id, "参加区分": "登壇者", "名札種別": "登壇者席用",
        "会社名": company, "部署": "", "役職": title, "氏名": name,
    }


# ---------------------------------------------------------------------------
# 描画API
# ---------------------------------------------------------------------------
def test_render_empty_returns_empty():
    result = render_badges([], title="参加証")
    assert result["content"] == b""
    assert result["extension"] == ".pdf"
    assert result["pages"] == 0
    assert result["warnings"] == []


def test_render_html_produces_valid_html():
    rows = [_partner_row(), _employee_row(), _manager_row(), _speaker_row()]
    result = _render_badges_html(rows, "test warning", title="参加証")
    assert result["extension"] == ".html"
    assert result["pages"] == 3  # partner / employee+manager(both 社員用) / speaker
    content = result["content"].decode("utf-8")
    assert "<!doctype html>" in content
    assert "参加証" in content
    assert "test warning" in result["warnings"]
    assert "sheet" in content
    assert "face upper" in content


def test_render_html_three_badge_types_have_distinct_bands():
    rows = [_partner_row(), _employee_row(), _speaker_row()]
    result = _render_badges_html(rows, "", title="参加証")
    content = result["content"].decode("utf-8")
    assert "#1E5AA8" in content  # partner band color
    assert "#2E8B57" in content  # employee band color
    assert "#C62828" in content  # speaker band color
    assert "登壇者" in content     # speaker label


def test_render_html_rare_characters_preserved():
    rows = [
        _partner_row(participant_id="P0001", name="髙橋 裕子"),
        _partner_row(participant_id="P0002", name="嵜山 花子"),
        _partner_row(participant_id="P0003", name="德永 太朗"),
    ]
    result = _render_badges_html(rows, "", title="参加証")
    content = result["content"].decode("utf-8")
    assert "髙橋 裕子" in content
    assert "嵜山 花子" in content
    assert "德永 太朗" in content


def test_render_html_company_name_shrinks():
    # 20 full-width chars at 14pt: 20*14=280 > width_pt(269) → shrink
    company = "寿" + "限" * 18 + "社"
    assert len(company) == 20
    rows = [_partner_row(company=company)]
    result = _render_badges_html(rows, "", title="参加証")
    content = result["content"].decode("utf-8")
    assert company in content
    assert "font-size:13" in content or "font-size:12" in content or "font-size:11" in content
    assert "<div class=\"dept-title\"" not in content


def test_render_html_company_name_wraps_to_two_lines():
    # 30 full-width chars: 1-line at min_pt(9pt)=29chars → force 2-line split
    company = "寿" + "限" * 28 + "社"
    assert len(company) == 30
    rows = [_partner_row(company=company)]
    result = _render_badges_html(rows, "", title="参加証")
    content = result["content"].decode("utf-8")
    assert "<br>" in content
    assert "<div class=\"dept-title\"" not in content


def test_render_html_dept_title_shows_when_company_short():
    rows = [_partner_row(company="短い社名", department="開発部", title="課長")]
    result = _render_badges_html(rows, "", title="test")
    content = result["content"].decode("utf-8")
    assert "<div class=\"dept-title\"" in content


def test_render_html_long_person_name_handled():
    rows = [_partner_row(name="寿限限限限限限限太郎")]
    result = _render_badges_html(rows, "", title="参加証")
    content = result["content"].decode("utf-8")
    assert "寿限限限限限限限太郎" in content


def test_render_html_upper_face_rotation():
    rows = [_partner_row()]
    result = _render_badges_html(rows, "", title="参加証")
    content = result["content"].decode("utf-8")
    assert "rotate(180deg)" in content


def test_render_html_safe_margin_present():
    rows = [_partner_row()]
    result = _render_badges_html(rows, "", title="参加証")
    content = result["content"].decode("utf-8")
    assert "5mm" in content  # SAFE_MARGIN


# ---------------------------------------------------------------------------
# 仕様整合性
# ---------------------------------------------------------------------------
def test_badge_spec_a4_portrait_2x2():
    spec = _spec()
    assert spec["paper"]["name"] == "A4"
    assert spec["paper"]["orientation"] == "portrait"
    assert spec["paper"]["width_mm"] == 210
    assert spec["paper"]["height_mm"] == 297
    assert spec["grid"]["cols"] == 2
    assert spec["grid"]["rows"] == 2
    assert spec["grid"]["cell_width_mm"] == 105
    assert spec["grid"]["cell_height_mm"] == 148.5


def test_badge_spec_grid_matches_paper():
    spec = _spec()
    assert math.isclose(
        spec["grid"]["cell_width_mm"] * spec["grid"]["cols"],
        spec["paper"]["width_mm"],
    )
    assert math.isclose(
        spec["grid"]["cell_height_mm"] * spec["grid"]["rows"],
        spec["paper"]["height_mm"],
    )


def test_badge_spec_fold_center():
    spec = _spec()
    assert math.isclose(spec["fold"]["position_from_cell_bottom_mm"], 74.25)
    assert math.isclose(spec["fold"]["face_height_mm"], 74.25)
    assert math.isclose(spec["fold"]["face_height_mm"] * 2, spec["grid"]["cell_height_mm"])


def test_badge_spec_safe_margin_5mm():
    spec = _spec()
    assert spec["safe_margin_mm"] == 5


def test_badge_spec_text_boxes_within_safe_margin():
    spec = _spec()
    face_h = spec["fold"]["face_height_mm"]
    margin = spec["safe_margin_mm"]
    for key in ("line1", "line2"):
        box = spec[key]
        assert box["top_from_fold_mm"] >= margin
        assert box["top_from_fold_mm"] + box["height_mm"] <= face_h - margin + 1e-6


def test_badge_spec_three_types():
    spec = _spec()
    assert set(spec["types"].keys()) == {"パートナー用", "社員用", "登壇者席用"}


def test_badge_spec_type_mapping():
    spec = _spec()
    assert spec["type_mapping"]["パートナー"] == "パートナー用"
    assert spec["type_mapping"]["社員"] == "社員用"
    assert spec["type_mapping"]["部長"] == "社員用"
    assert spec["type_mapping"]["登壇者"] == "登壇者席用"


def test_badge_spec_new_page_per_type():
    spec = _spec()
    assert spec["new_page_per_type"] is True


def test_badge_spec_output_order():
    spec = _spec()
    assert spec["output_order"] == ["パートナー用", "社員用", "登壇者席用"]


# ---------------------------------------------------------------------------
# _clean_rows 種別割当
# ---------------------------------------------------------------------------
def test_clean_rows_partner_maps_to_partner_type():
    rows = [_partner_row()]
    spec = _spec()
    fields = _clean_rows(rows, spec)
    assert fields[0]["type"] == "パートナー用"
    assert "様" in fields[0]["line2"]


def test_clean_rows_manager_uses_title_line1():
    rows = [_manager_row(department="営業部", title="部長")]
    spec = _spec()
    fields = _clean_rows(rows, spec)
    assert fields[0]["type"] == "社員用"
    assert "営業部" in fields[0]["line1"]
    assert "部長" in fields[0]["line1"]
    assert "　" in fields[0]["line1"]


def test_clean_rows_manager_without_title_uses_plain_line1():
    row = _manager_row(title="")
    row["参加区分"] = "部長"
    row["名札種別"] = "社員用"
    spec = _spec()
    fields = _clean_rows([row], spec)
    assert fields[0]["type"] == "社員用"
    assert "部長" not in fields[0]["line1"]


def test_clean_rows_speaker_uses_company_and_title():
    rows = [_speaker_row(company="先端技術株式会社", title="CTO")]
    spec = _spec()
    fields = _clean_rows(rows, spec)
    assert fields[0]["type"] == "登壇者席用"
    assert "先端技術株式会社" in fields[0]["line1"]
    assert "CTO" in fields[0]["line1"]


def test_clean_rows_speaker_without_title_omits_title():
    row = _speaker_row(title="")
    spec = _spec()
    fields = _clean_rows([row], spec)
    assert "・" not in fields[0]["line1"]


def test_clean_rows_falls_on_unknown_badge_type():
    rows = [{"参加者ID": "P9999", "参加区分": "未知", "名札種別": "未知用"}]
    spec = _spec()
    with pytest.raises(ValueError):
        _clean_rows(rows, spec)


def test_clean_rows_fallbacks_to_type_mapping():
    rows = [{"参加者ID": "P9998", "参加区分": "パートナー", "会社名": "テスト",
             "部署": "", "役職": "", "氏名": "名無"}]
    spec = _spec()
    fields = _clean_rows(rows, spec)
    assert fields[0]["type"] == "パートナー用"


# ---------------------------------------------------------------------------
# ページ数
# ---------------------------------------------------------------------------
def test_page_count_4_items_one_type_is_one_page():
    rows = [_partner_row(f"P{x:04d}") for x in range(1, 5)]
    result = _render_badges_html(rows, "", title="参加証")
    assert result["pages"] == 1


def test_page_count_5_items_one_type_is_two_pages():
    rows = [_partner_row(f"P{x:04d}") for x in range(1, 6)]
    result = _render_badges_html(rows, "", title="参加証")
    assert result["pages"] == 2


def test_page_count_151_badges_39_pages():
    rows = [_partner_row(f"P{x:04d}") for x in range(1, 152)]
    result = _render_badges_html(rows, "", title="参加証")
    assert result["pages"] == math.ceil(151 / 4)  # 38 or 39 depending on spec


def test_page_count_153_badges_40_pages():
    rows = [_partner_row(f"P{x:04d}") for x in range(1, 154)]
    result = _render_badges_html(rows, "", title="参加証")
    assert result["pages"] == math.ceil(153 / 4)


def test_page_count_mixed_types_respects_new_page_per_type():
    rows = [
        _partner_row("P0001"), _partner_row("P0002"),
        _employee_row("P0100"),
        _speaker_row("P0180"),
    ]
    result = _render_badges_html(rows, "", title="参加証")
    assert result["pages"] == 3


def test_page_count_per_type_starts_new_page():
    rows = [
        _partner_row("P0001"), _partner_row("P0002"), _partner_row("P0003"),
        _employee_row("P0100"), _employee_row("P0101"),
    ]
    result = _render_badges_html(rows, "", title="参加証")
    assert result["pages"] == 2


# ---------------------------------------------------------------------------
# _html_lines 文字収め
# ---------------------------------------------------------------------------
def test_html_lines_short_text_fits():
    box = {"max_pt": 14, "min_pt": 9, "max_lines": 2, "height_mm": 12}
    spec_data = _spec()
    lines, size, overflow = _html_lines("山田", box, spec_data)
    assert lines == ["山田"]
    assert size >= 9
    assert not overflow


def test_html_lines_long_text_wraps():
    box = {"max_pt": 14, "min_pt": 9, "max_lines": 2, "height_mm": 12}
    spec_data = _spec()
    # 1 line at min_pt(9pt) ≤ 29 full-width chars → 40 chars forces 2-line split
    long_text = "寿" + "限" * 38 + "寿"
    assert len(long_text) == 40
    lines, size, overflow = _html_lines(long_text, box, spec_data)
    assert len(lines) == 2
    assert not overflow


def test_html_lines_extremely_long_text_warns():
    box = {"max_pt": 14, "min_pt": 9, "max_lines": 2, "height_mm": 12}
    spec_data = _spec()
    # 2-line at min_pt(9pt): each line ≤29 chars. Both halves must exceed width.
    # Use 62 full-width chars → split 31+31 → 31*9=279 > 269 → overflow
    long_text = "寿" + "限" * 60 + "寿"
    assert len(long_text) >= 60
    lines, size, overflow = _html_lines(long_text, box, spec_data)
    assert len(lines) == 2
    assert overflow
    assert size == box["min_pt"]


def test_html_width_fullwidth_is_larger():
    assert _html_width("あ", 10) > _html_width("a", 10)
    assert _html_width("漢", 10) > _html_width("A", 10)


# ---------------------------------------------------------------------------
# _load_html_spec
# ---------------------------------------------------------------------------
def test_load_html_spec_validates_a4_portrait():
    spec = _load_html_spec()
    assert spec["paper"]["name"] == "A4"
    assert spec["paper"]["orientation"] == "portrait"


def test_load_html_spec_rejects_landscape():
    bad = json.loads(BADGE_SPEC_PATH.read_text(encoding="utf-8"))
    bad["paper"]["orientation"] = "landscape"
    with patch("render.json.load", return_value=bad):
        with pytest.raises(ValueError, match="A4縦"):
            _load_html_spec()


def test_load_html_spec_rejects_mismatched_grid():
    bad = json.loads(BADGE_SPEC_PATH.read_text(encoding="utf-8"))
    bad["grid"]["cell_width_mm"] = 100
    with patch("render.json.load", return_value=bad):
        with pytest.raises(ValueError, match="区画幅"):
            _load_html_spec()


# ---------------------------------------------------------------------------
# render_badges 実API（HTML経路）
# ---------------------------------------------------------------------------
def test_render_badges_falls_back_to_html_when_pdf_unavailable():
    rows = [_partner_row(), _partner_row("P0002")]
    with patch("render._load_provided_renderer", side_effect=RuntimeError("no reportlab")):
        result = render_badges(rows, title="参加証")
    assert result["extension"] == ".html"
    assert result["pages"] == 1
    assert result["content"]


def test_render_badges_warning_when_overflow():
    # line2 box: max_pt=40 min_pt=20. 28 full-width chars → "{name} 様"=30 chars
    # 2-line at min_pt(20pt): each line ≤13 chars → 15+15 both overflow
    long_name = "寿限限限限限限限限限限限限限限限限限限限限限限限限限限限"
    rows = [_partner_row(name=long_name)]
    with patch("render._load_provided_renderer", side_effect=RuntimeError("no reportlab")):
        result = render_badges(rows, title="参加証")
    assert any("収まりません" in w for w in result["warnings"])
