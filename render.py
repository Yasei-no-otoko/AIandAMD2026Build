"""名札印刷。受付後の日本語名簿行を同梱PDFレンダラーへ渡す。"""
from __future__ import annotations

import importlib.util
import json
import math
import sys
import tempfile
from html import escape
from pathlib import Path
from typing import Mapping, Sequence

BASE_DIR = Path(__file__).resolve().parent
PROVIDED_DIR = BASE_DIR / "demo" / "provided"
BADGE_MODULE = PROVIDED_DIR / "badge_render.py"
BADGE_SPEC = PROVIDED_DIR / "badge" / "badge_spec.json"
BADGE_TEMPLATE = BASE_DIR / "templates" / "badges.html"

def _with_title_line(
    line1: str, clean: Mapping[str, str], *, title_in_template: bool = False
) -> tuple[str, str]:
    """役職が未表示のline1にのみ改行して追加。戻り値は表示行と監査用の役職。"""
    title = clean.get("役職", "").strip()
    if not title or title_in_template:
        return line1, ""
    return f"{line1}\n{title}", title



def render_badges(
    rows: Sequence[Mapping[str, object]],
    *,
    title: str = "参加証",
) -> dict[str, object]:
    """名札本体を返す。rowsには受付資格をコード判定済みの有効行だけ渡す。

    必須キーは参加者ID・参加区分・名札種別・氏名。種別ごとに会社名、
    部署・役職を表示する。値は表示時に文字列化し、出欠・重複・失効の
    判定はここでは行わない。戻り値は content(bytes), extension, warnings,
    pages。対象0件ではcontentをb""、pagesを0にするので保存を省略できる。
    フォント欠落時だけ同寸HTMLへ切り替える。異体字の置換は行わない。
    """
    if not rows:
        return {"content": b"", "extension": ".pdf", "warnings": [], "pages": 0}
    try:
        module = _load_provided_renderer()
        spec = module.load_spec(BADGE_SPEC)
        base = module.BadgeRenderer(spec)
        renderer = _DeptBadgeRenderer(base, spec)
    except (Exception, SystemExit) as exc:
        return _render_badges_html(rows, f"PDFを利用できないためHTMLで出力: {exc}", title=title)
    prepared = [
        {key: "" if value is None else str(value).strip() for key, value in row.items()}
        for row in rows
    ]
    with tempfile.TemporaryDirectory(prefix="badge_") as tmp:
        destination = Path(tmp) / "badges.pdf"
        pages = renderer.render(prepared, destination, title)
        content = destination.read_bytes()
    return {
        "content": content,
        "extension": ".pdf",
        "warnings": renderer.warnings,
        "pages": pages,
    }


def _load_provided_renderer():
    spec = importlib.util.spec_from_file_location("_provided_app_badge_render", BADGE_MODULE)
    if spec is None or spec.loader is None:
        raise RuntimeError("同梱の名札レンダラーを読み込めません")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _DeptBadgeRenderer:
    """line1の複数行描画を足すアダプター。提供レンダラーは変更しない。"""

    def __init__(self, base, spec: dict, *, canvas_factory=None, text_measure=None, hex_color=None):
        self._base = base
        self.spec = spec
        self._canvas_factory = canvas_factory
        self._text_measure = text_measure
        self._hex_color = hex_color

    def _color(self, value: str):
        if self._hex_color is not None:
            return self._hex_color(value)
        from reportlab.lib.colors import HexColor
        return HexColor(value)

    @property
    def warnings(self) -> list[str]:
        return self._base.warnings

    def badge_fields(self, row: dict) -> dict:
        fields = self._base.badge_fields(row)
        clean = {k: (v or "").strip() for k, v in row.items()}
        type_spec = self.spec["types"][fields["type"]]
        template = type_spec["line1"]
        if (fields["type"] == "社員用" and clean.get("参加区分") in self.spec["show_title_categories"]
                and clean.get("役職")):
            template = type_spec["line1_with_title"]
        if fields["type"] == "登壇者席用" and not clean.get("役職"):
            template = type_spec["line1_without_title"]
        fields["line1"], fields["dept_title"] = _with_title_line(
            fields["line1"], clean, title_in_template="{役職}" in template,
        )
        return fields

    def draw_face(self, c, f: dict) -> None:
        line1 = f.get("line1", "")
        if "\n" not in line1:
            self._base.draw_face(c, f)
            return
        MM = 72.0 / 25.4
        base_face = dict(f)
        base_face["line1"] = ""
        self._base.draw_face(c, base_face)
        box = self.spec["line1"]
        face_w = MM * self.spec["fold"]["face_width_mm"]
        face_h = MM * self.spec["fold"]["face_height_mm"]
        font = self._base.font_r
        if self._text_measure is None:
            from reportlab.pdfbase import pdfmetrics
            measure = lambda text, size: pdfmetrics.stringWidth(text, font, size)
        else:
            measure = lambda text, size: self._text_measure(text, font, size)
        lines, size, overflow = _fit_multiline(line1, box, self.spec, measure)
        if overflow:
            self.warnings.append(
                f"{f['id']}: 「{line1}」が{len(lines)}行・{size:g}ptでは枠に収まりません"
            )
        self._base._check_glyphs(f["id"], line1, font)
        c.setFont(font, size)
        c.setFillColor(self._color(box["color"]))
        top = face_h - MM * box["top_from_fold_mm"]
        height = MM * box["height_mm"]
        lead = size * self.spec["line_spacing"]
        block = lead * len(lines)
        start = top - (height - block) / 2
        for index, line in enumerate(lines):
            baseline = start - lead * index - (lead - size) / 2 - size * 0.88
            c.drawCentredString(face_w / 2, baseline, line)

    def draw_cell(self, c, x: float, y: float, f: dict | None) -> None:
        spec = self.spec
        MM = 72.0 / 25.4
        w = MM * spec["grid"]["cell_width_mm"]
        h = MM * spec["grid"]["cell_height_mm"]
        fold_y = y + MM * spec["fold"]["position_from_cell_bottom_mm"]
        if f is not None:
            c.saveState()
            c.translate(x, y)
            self.draw_face(c, f)
            c.restoreState()
            c.saveState()
            c.translate(x + w, y + h)
            c.rotate(180)
            self.draw_face(c, f)
            c.restoreState()
        cut = spec["cut_line"]
        c.setStrokeColor(self._color(cut["color"]))
        c.setLineWidth(cut["width_pt"])
        c.setDash()
        c.rect(x, y, w, h, stroke=1, fill=0)
        line = spec["fold"]["line"]
        c.setStrokeColor(self._color(line["color"]))
        c.setLineWidth(line["width_pt"])
        c.setDash([MM * v for v in line["dash_mm"]])
        c.line(x, fold_y, x + w, fold_y)
        c.setDash()

    def render(self, rows: list[dict], out_path: Path, title: str) -> int:
        spec = self.spec
        fields = [self.badge_fields(r) for r in rows]
        order = {t: i for i, t in enumerate(spec["output_order"])}
        fields.sort(key=lambda f: (order.get(f["type"], 99), f["id"]))
        groups: list[list[dict]] = []
        for f in fields:
            if spec["new_page_per_type"] and groups and groups[-1][0]["type"] == f["type"]:
                groups[-1].append(f)
            elif spec["new_page_per_type"] or not groups:
                groups.append([f])
            else:
                groups[-1].append(f)
        MM = 72.0 / 25.4
        pw = MM * spec["paper"]["width_mm"]
        ph = MM * spec["paper"]["height_mm"]
        cw = MM * spec["grid"]["cell_width_mm"]
        ch = MM * spec["grid"]["cell_height_mm"]
        cols, rws = spec["grid"]["cols"], spec["grid"]["rows"]
        per_page = cols * rws
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if self._canvas_factory is not None:
            c = self._canvas_factory(str(out_path), pagesize=(pw, ph))
        else:
            from reportlab.pdfgen import canvas as rl_canvas
            c = rl_canvas.Canvas(str(out_path), pagesize=(pw, ph))
        c.setTitle(title)
        try:
            c.setViewerPreference("PrintScaling", "None")
        except Exception:
            pass
        pages = 0
        for group in groups:
            for start in range(0, len(group), per_page):
                chunk = group[start:start + per_page]
                for k in range(per_page):
                    col, row = k % cols, k // cols
                    x = col * cw
                    y = ph - (row + 1) * ch
                    self.draw_cell(c, x, y, chunk[k] if k < len(chunk) else None)
                c.showPage()
                pages += 1
        c.save()
        return pages


def _clean_rows(rows: Sequence[Mapping[str, object]], spec: dict) -> list[dict[str, str]]:
    fields: list[dict[str, str]] = []
    for row in rows:
        clean = {key: "" if value is None else str(value).strip() for key, value in row.items()}
        badge_type = clean.get("名札種別") or spec["type_mapping"].get(clean.get("参加区分", ""), "")
        if badge_type not in spec["types"]:
            raise ValueError(f"{clean.get('参加者ID', '')}: 名札種別「{badge_type}」がbadge_spec.jsonにありません")
        type_spec = spec["types"][badge_type]
        template = type_spec["line1"]
        if badge_type == "社員用" and clean.get("参加区分") in spec["show_title_categories"] and clean.get("役職"):
            template = type_spec["line1_with_title"]
        if badge_type == "登壇者席用" and not clean.get("役職"):
            template = type_spec["line1_without_title"]
        line1, dept_title = _with_title_line(
            template.format(**clean), clean, title_in_template="{役職}" in template,
        )
        fields.append({
            "id": clean.get("参加者ID", ""),
            "type": badge_type,
            "line1": line1,
            "line2": type_spec["line2"].format(**clean),
            "dept_title": dept_title,
        })
    order = {name: index for index, name in enumerate(spec["output_order"])}
    return sorted(fields, key=lambda field: (order.get(field["type"], 99), field["id"]))


def _html_lines(text: str, box: dict, spec: dict) -> tuple[list[str], float, bool]:
    # CSS測定に頼ると印刷実機で寸法が変わるため、全角基準で同じ縮小・2行分岐を行う。
    if "\n" in text:
        return _fit_multiline(text, box, spec, _html_width)
    width = (spec["fold"]["face_width_mm"] - 2 * spec["safe_margin_mm"]) * 72 / 25.4
    height = box["height_mm"] * 72 / 25.4
    size = float(box["max_pt"])
    while size >= box["min_pt"] - 1e-9:
        if _html_width(text, size) <= width and size * spec["line_spacing"] <= height:
            return [text], size, False
        size -= spec["shrink_step_pt"]
    size = float(box["min_pt"])
    if box["max_lines"] < 2 or len(text) < 2:
        return [text], size, True
    candidates = sorted(set(list(range(1, len(text)))), key=lambda i: (not (text[i - 1] in " 　・" or text[i] in " 　・"), abs(len(text[:i]) - len(text[i:]))))
    for index in candidates:
        lines = [text[:index].strip(), text[index:].strip()]
        if all(lines) and all(_html_width(line, size) <= width for line in lines) and 2 * size * spec["line_spacing"] <= height:
            return lines, size, False
    middle = len(text) // 2
    return [text[:middle], text[middle:]], size, True


def _fit_lines_at_size(text: str, box: dict, width: float, measure) -> list[str] | None:
    if measure(text) <= width:
        return [text]
    if box["max_lines"] < 2 or len(text) < 2:
        return None
    candidates = sorted(
        range(1, len(text)),
        key=lambda i: (not (text[i - 1] in " 　・" or text[i] in " 　・"),
                       abs(len(text[:i]) - len(text[i:]))),
    )
    for index in candidates:
        lines = [text[:index].strip(), text[index:].strip()]
        if all(lines) and all(measure(line) <= width for line in lines):
            return lines
    return None


def _fit_multiline(text: str, box: dict, spec: dict, measure) -> tuple[list[str], float, bool]:
    """明示改行を保ったまま、結合後の行数・高さも含めて文字を収める。"""
    width = (spec["fold"]["face_width_mm"] - 2 * spec["safe_margin_mm"]) * 72 / 25.4
    height = box["height_mm"] * 72 / 25.4
    allowed_lines = max(box["max_lines"], 3)
    parts = text.split("\n")
    size = float(box["max_pt"])
    last_groups = []
    while size >= box["min_pt"] - 1e-9:
        groups = [_fit_lines_at_size(part, box, width,
                                    lambda line: measure(line, size)) for part in parts]
        last_groups = groups
        if all(group is not None for group in groups):
            lines = [line for group in groups for line in group]
            if len(lines) <= allowed_lines and len(lines) * size * spec["line_spacing"] <= height:
                return lines, size, False
        size -= spec["shrink_step_pt"]
    size = float(box["min_pt"])
    lines = []
    for part, group in zip(parts, last_groups):
        if group is not None:
            lines.extend(group)
        elif box["max_lines"] < 2 or len(part) < 2:
            lines.append(part)
        else:
            middle = len(part) // 2
            lines.extend([part[:middle], part[middle:]])
    return lines, size, True


def _html_width(text: str, size: float) -> float:
    return sum(size if ord(char) > 0x2E7F else size * 0.55 for char in text)


def _render_badges_html(rows: Sequence[Mapping[str, object]], warning: str, *, title: str = "参加証") -> dict[str, object]:
    module = _load_html_spec()
    fields = _clean_rows(rows, module)
    warnings = [warning]
    groups: list[list[dict[str, str]]] = []
    for field in fields:
        if groups and (not module["new_page_per_type"] or groups[-1][0]["type"] == field["type"]):
            groups[-1].append(field)
        else:
            groups.append([field])
    per_page = module["grid"]["cols"] * module["grid"]["rows"]
    pages = []
    for group in groups:
        for start in range(0, len(group), per_page):
            pages.append(_html_page(group[start:start + per_page], module, warnings))
    template = BADGE_TEMPLATE.read_text(encoding="utf-8")
    content = template.replace("{{PAGES}}", "".join(pages)).replace("{{TITLE}}", escape(title))
    for key, value in {
        "PAPER_WIDTH": module["paper"]["width_mm"],
        "PAPER_HEIGHT": module["paper"]["height_mm"],
        "CELL_WIDTH": module["grid"]["cell_width_mm"],
        "CELL_HEIGHT": module["grid"]["cell_height_mm"],
        "FACE_HEIGHT": module["fold"]["face_height_mm"],
        "FOLD": module["fold"]["position_from_cell_bottom_mm"],
        "SAFE_MARGIN": module["safe_margin_mm"],
        "CUT_WIDTH": module["cut_line"]["width_pt"],
        "CUT_COLOR": module["cut_line"]["color"],
        "FOLD_WIDTH": module["fold"]["line"]["width_pt"],
        "FOLD_COLOR": module["fold"]["line"]["color"],
        "FOLD_DASH": f"{module['fold']['line']['dash_mm'][0]}mm, transparent {module['fold']['line']['dash_mm'][0]}mm, transparent {sum(module['fold']['line']['dash_mm'])}mm",
    }.items():
        content = content.replace("{{" + key + "}}", str(value))
    return {"content": content.encode("utf-8"), "extension": ".html", "warnings": warnings, "pages": len(pages)}


def _html_page(fields: list[dict[str, str]], spec: dict, warnings: list[str]) -> str:
    per_page = spec["grid"]["cols"] * spec["grid"]["rows"]
    cells = []
    for index in range(per_page):
        field = fields[index] if index < len(fields) else None
        faces = "" if field is None else _html_face(field, spec, warnings)
        cells.append('<div class="cell">' + faces + "</div>")
    return '<section class="sheet">' + "".join(cells) + "</section>"


def _html_face(field: dict[str, str], spec: dict, warnings: list[str]) -> str:
    face = []
    type_spec = spec["types"][field["type"]]
    band = spec["band"]
    band_height = band["speaker_height_mm"] if type_spec.get("label") else band["height_mm"]
    style = f"--band:{type_spec['band_color']};--band-height:{band_height}mm;--band-offset:{band['offset_from_fold_mm']}mm;--band-inset:{band['inset_left_right_mm']}mm"
    label = type_spec.get("label")
    if label:
        style += f";--label-size:{type_spec['label_pt']}pt;--label-color:{type_spec['label_color']}"
    for key in ("line1", "line2"):
        box = spec[key]
        lines, size, overflow = _html_lines(field[key], box, spec)
        if overflow:
            warnings.append(f"{field['id']}: 「{field[key]}」が{len(lines)}行・{size:g}ptでは枠に収まりません")
        body = "<br>".join(escape(line) for line in lines)
        face.append(f'<div class="{key}" style="--top:{box["top_from_fold_mm"]}mm;--box-height:{box["height_mm"]}mm;--font-size:{size:g}pt;--text-color:{box["color"]};--line-height:{spec["line_spacing"]};font-weight:{700 if box["bold"] else 400}">{body}</div>')
    label_html = f'<div class="label">{escape(label)}</div>' if label else ""
    face_html = '<div class="band"></div>' + label_html + "".join(face)
    return f'<div class="face" style="{style}">{face_html}</div><div class="face upper" style="{style}">{face_html}</div>'


def _load_html_spec() -> dict:
    # PDFと同じく、提供仕様の整合性確認を必ず通す。
    with BADGE_SPEC.open(encoding="utf-8") as file:
        spec = json.load(file)
    if spec["paper"]["name"] != "A4" or spec["paper"]["orientation"] != "portrait":
        raise ValueError("HTML代替はA4縦のbadge_spec.jsonだけを扱えます")
    if not math.isclose(spec["grid"]["cell_width_mm"] * spec["grid"]["cols"], spec["paper"]["width_mm"]):
        raise ValueError("badge_spec.json: 区画幅と用紙幅が一致しません")
    if not math.isclose(spec["grid"]["cell_height_mm"] * spec["grid"]["rows"], spec["paper"]["height_mm"]):
        raise ValueError("badge_spec.json: 区画高と用紙高が一致しません")
    return spec
