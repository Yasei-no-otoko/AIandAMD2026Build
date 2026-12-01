#!/usr/bin/env python3
"""卓上名札台紙（A4に4名分・二つ折り）のPDFを作るモジュール。

目的:
    パートナー会の受付で使う名札を、名簿から機械的に作れるようにする。
    寸法・色・文字サイズはすべて badge/badge_spec.json から読み込み、
    ここには直接書かない。仕様変更をJSONの修正だけで済ませるため。

使い方（例）:
    python3 badge_render.py --roster data/roster_v1.csv --out badge/badge_roster_v1.pdf
    python3 badge_render.py --roster data/roster_v1.csv --out x.pdf --status all
    python3 badge_render.py --roster data/roster_v1.csv --out x.pdf --ids P0001,P0002
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import unicodedata
from pathlib import Path

try:
    from reportlab.lib.colors import HexColor
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas as rl_canvas
except ImportError as exc:  # ライブラリ未導入なら、何をすればよいかを示して止める
    sys.exit(f"[エラー] reportlab が見つかりません。`pip install --user reportlab` で導入してください。詳細: {exc}")

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SPEC = BASE_DIR / "badge" / "badge_spec.json"
MM = 72.0 / 25.4  # 1mmあたりのpt


class BadgeError(Exception):
    """名札作成で利用者に原因を伝えるべき失敗。"""


def mm(value: float) -> float:
    """mmをptに換算する。"""
    return float(value) * MM


# ---------------------------------------------------------------------------
# 仕様・名簿の読み込み
# ---------------------------------------------------------------------------
def load_spec(path: Path) -> dict:
    """寸法仕様JSONを読み、用紙と区画の寸法が矛盾していないかを確かめる。"""
    try:
        with open(path, encoding="utf-8") as f:
            spec = json.load(f)
    except FileNotFoundError as exc:
        raise BadgeError(f"寸法仕様ファイルが見つかりません: {path}") from exc
    except json.JSONDecodeError as exc:
        raise BadgeError(f"寸法仕様ファイルのJSONが壊れています: {path}（{exc}）") from exc

    paper, grid, fold = spec["paper"], spec["grid"], spec["fold"]
    # 区画×列数が用紙幅と一致しないと、切り取り線が用紙からずれる
    if abs(grid["cell_width_mm"] * grid["cols"] - paper["width_mm"]) > 0.01:
        raise BadgeError("badge_spec.json: cell_width_mm × cols が用紙幅と一致しません")
    if abs(grid["cell_height_mm"] * grid["rows"] - paper["height_mm"]) > 0.01:
        raise BadgeError("badge_spec.json: cell_height_mm × rows が用紙高さと一致しません")
    if abs(fold["face_height_mm"] * 2 - grid["cell_height_mm"]) > 0.01:
        raise BadgeError("badge_spec.json: face_height_mm × 2 が区画の高さと一致しません")
    # 文字枠が安全余白の内側にあるかを、描画前に確かめる
    face_h = fold["face_height_mm"]
    margin = spec["safe_margin_mm"]
    for key in ("line1", "line2"):
        box = spec[key]
        if box["top_from_fold_mm"] < margin or box["top_from_fold_mm"] + box["height_mm"] > face_h - margin + 1e-6:
            raise BadgeError(f"badge_spec.json: {key} の文字枠が安全余白（{margin}mm）の外に出ています")
    return spec


def load_roster(path: Path) -> list[dict]:
    """BOM付きUTF-8の名簿CSVを読む。"""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError as exc:
        raise BadgeError(f"名簿ファイルが見つかりません: {path}") from exc
    except UnicodeDecodeError as exc:
        raise BadgeError(f"名簿ファイルをUTF-8として読めません: {path}（{exc}）") from exc


# ---------------------------------------------------------------------------
# フォント
# ---------------------------------------------------------------------------
def register_fonts(spec: dict) -> tuple[str, str, str]:
    """仕様の優先順でフォントを探して登録する。

    BIZ UDゴシック → IPAexゴシック の順に探す。どちらも無ければ止める。
    名札は配布物なので、代替の不明なフォントで黙って出力しない。
    戻り値: (通常体の登録名, 太字の登録名, ファミリー名)
    """
    tried: list[str] = []
    for family in spec["fonts"]:
        regular = _first_loadable(family["regular"], f"{family['family']}-R", tried)
        if regular is None:
            continue
        bold = _first_loadable(family.get("bold", []), f"{family['family']}-B", tried) or regular
        return regular, bold, family["family"]
    raise BadgeError(
        "名札用フォントが見つかりません。BIZ UDゴシック または IPAexゴシック を導入してください。\n"
        "  例（Ubuntu）: sudo apt install fonts-ipaexfont-gothic\n"
        "  探した場所:\n    " + "\n    ".join(tried)
    )


def _first_loadable(candidates: list[dict], reg_name: str, tried: list[str]) -> str | None:
    """候補パスを順に試し、最初に読めたフォントを登録して名前を返す。"""
    for cand in candidates:
        path = Path(cand["path"]).expanduser()
        tried.append(str(path))
        if not path.is_file():
            continue
        try:
            pdfmetrics.registerFont(TTFont(reg_name, str(path), subfontIndex=cand.get("subfont_index", 0)))
            return reg_name
        except Exception as exc:  # 壊れたフォントは次の候補へ進む
            tried.append(f"  └ 読み込み失敗: {exc}")
    return None


# ---------------------------------------------------------------------------
# 文字の収め方
# ---------------------------------------------------------------------------
def _script(ch: str) -> str:
    """文字種（漢字／かな／英数字など）を返す。改行位置の候補づくりに使う。"""
    if ch in " 　・":
        return "sep"
    name = unicodedata.name(ch, "")
    if "KATAKANA" in name or ch == "ー":
        return "kata"
    if "HIRAGANA" in name:
        return "hira"
    if "CJK" in name:
        return "kanji"
    return "other"


def _break_candidates(text: str) -> list[int]:
    """読みやすい改行位置（空白・中黒・株式会社の前後・文字種の切れ目）を返す。"""
    cands: set[int] = set()
    for i in range(1, len(text)):
        a, b = _script(text[i - 1]), _script(text[i])
        if a == "sep" or b == "sep" or a != b:
            cands.add(i)
    for token in ("株式会社", "㈱", "(株)", "（株）"):
        pos = text.find(token)
        if pos > 0:
            cands.add(pos)
        if pos >= 0 and pos + len(token) < len(text):
            cands.add(pos + len(token))
    return sorted(cands)


class Fitter:
    """文字を枠に収める。収まらなければ縮小し、下限でも無理なら2行に折り返す。"""

    def __init__(self, step: float, spacing: float):
        self.step = step
        self.spacing = spacing

    def _max_size(self, lines: list[str], font: str, width: float, height: float, max_pt: float, min_pt: float):
        size = max_pt
        while size >= min_pt - 1e-9:
            widest = max(pdfmetrics.stringWidth(s, font, size) for s in lines)
            if widest <= width and len(lines) * size * self.spacing <= height:
                return size
            size -= self.step
        return None

    def fit(self, text: str, font: str, width: float, height: float, box: dict):
        """戻り値: (行のリスト, 文字サイズpt, はみ出したか)"""
        max_pt, min_pt = box["max_pt"], box["min_pt"]
        size = self._max_size([text], font, width, height, max_pt, min_pt)
        if size is not None or box["max_lines"] < 2 or len(text) < 2:
            return [text], (size or min_pt), size is None

        # 2行に折る。読みやすい位置を優先し、だめなら任意の文字位置で折る
        best = None
        for cands in (_break_candidates(text), list(range(1, len(text)))):
            for i in cands:
                lines = [text[:i].strip(), text[i:].strip()]
                if not all(lines):
                    continue
                s = self._max_size(lines, font, width, height, max_pt, min_pt)
                # 大きく表示できる位置を選ぶ。同じ大きさなら左右の長さが近い方
                balance = abs(len(lines[0]) - len(lines[1]))
                if s is not None and (best is None or (s, -balance) > (best[1], -best[2])):
                    best = (lines, s, balance)
            if best:
                return best[0], best[1], False
        # 2行・下限サイズでも入らない。下限で描いて、はみ出しとして報告する
        mid = len(text) // 2
        return [text[:mid], text[mid:]], min_pt, True


# ---------------------------------------------------------------------------
# 描画
# ---------------------------------------------------------------------------
class BadgeRenderer:
    def __init__(self, spec: dict):
        self.spec = spec
        self.font_r, self.font_b, self.font_family = register_fonts(spec)
        self.fitter = Fitter(spec["shrink_step_pt"], spec["line_spacing"])
        self.warnings: list[str] = []
        self.placed: list[dict] = []  # 検証用: 描いた文字の情報

    # 名簿の1行 → 名札の表示内容
    def badge_fields(self, row: dict) -> dict:
        spec = self.spec
        clean = {k: (v or "").strip() for k, v in row.items()}  # 前後の空白だけは除く
        badge_type = clean.get("名札種別") or spec["type_mapping"].get(clean.get("参加区分", ""), "")
        if badge_type not in spec["types"]:
            raise BadgeError(f"{clean.get('参加者ID')}: 名札種別「{badge_type}」が badge_spec.json にありません")
        t = spec["types"][badge_type]
        template = t["line1"]
        if badge_type == "社員用" and clean.get("参加区分") in spec["show_title_categories"] and clean.get("役職"):
            template = t["line1_with_title"]
        if badge_type == "登壇者席用" and not clean.get("役職"):
            template = t["line1_without_title"]
        dept = clean.get("部署", "")
        title = clean.get("役職", "")
        if dept and title:
            dept_title = f"{dept}　{title}"
        elif dept:
            dept_title = dept
        elif title:
            dept_title = title
        else:
            dept_title = ""
        return {
            "id": clean.get("参加者ID", ""),
            "type": badge_type,
            "line1": template.format(**clean),
            "line2": t["line2"].format(**clean),
            "dept_title": dept_title,
        }

    def _check_glyphs(self, fid: str, text: str, font: str) -> None:
        """フォントに無い文字（豆腐）を警告する。旧字の欠落を見逃さないため。"""
        face = pdfmetrics.getFont(font).face
        missing = [ch for ch in text if ch.strip() and ord(ch) not in face.charWidths]
        if missing:
            self.warnings.append(f"{fid}: フォント「{self.font_family}」に無い文字 {''.join(missing)}")

    def _draw_text_box(self, c, fid: str, text: str, box: dict, font: str, face_w: float, face_h: float) -> None:
        margin = mm(self.spec["safe_margin_mm"])
        width = face_w - 2 * margin
        top = face_h - mm(box["top_from_fold_mm"])
        height = mm(box["height_mm"])
        lines, size, overflow = self.fitter.fit(text, font, width, height, box)
        if overflow:
            self.warnings.append(f"{fid}: 「{text}」が下限{box['min_pt']}ptの2行でも枠に収まりません")
        self._check_glyphs(fid, text, font)
        c.setFont(font, size)
        c.setFillColor(HexColor(box["color"]))
        lead = size * self.spec["line_spacing"]
        block = lead * len(lines)
        start = top - (height - block) / 2  # 枠の中で上下中央にそろえる
        for k, line in enumerate(lines):
            baseline = start - lead * k - (lead - size) / 2 - size * 0.88
            c.drawCentredString(face_w / 2, baseline, line)
        self.placed.append({"id": fid, "text": text, "lines": lines, "size": size, "overflow": overflow})

    def draw_face(self, c, f: dict) -> None:
        """1面（105×74.25mm）を描く。座標は面の左下が原点、上端が折り目。"""
        spec = self.spec
        face_w = mm(spec["fold"]["face_width_mm"])
        face_h = mm(spec["fold"]["face_height_mm"])
        t = spec["types"][f["type"]]
        band = spec["band"]
        band_h = mm(band["speaker_height_mm"] if t.get("label") else band["height_mm"])
        band_top = face_h - mm(band["offset_from_fold_mm"])
        inset = mm(band["inset_left_right_mm"])
        # 種別の色帯（上端＝折り目側）
        c.setFillColor(HexColor(t["band_color"]))
        c.rect(inset, band_top - band_h, face_w - 2 * inset, band_h, stroke=0, fill=1)
        if t.get("label"):
            size = t["label_pt"]
            c.setFont(self.font_b, size)
            c.setFillColor(HexColor(t["label_color"]))
            c.drawCentredString(face_w / 2, band_top - band_h / 2 - size * 0.35, t["label"])
        # 部署・役職（名前の直上6px、中央寄せ）
        dept_title = f.get("dept_title", "")
        if dept_title:
            dept_size = 13.5
            c.setFont(self.font_r, dept_size)
            c.setFillColor(HexColor("#666666"))
            line2_top = face_h - mm(spec["line2"]["top_from_fold_mm"])
            c.drawCentredString(face_w / 2, line2_top + mm(6 * 25.4 / 96), dept_title)
        self._draw_text_box(c, f["id"], f["line1"], spec["line1"], self.font_b if spec["line1"]["bold"] else self.font_r, face_w, face_h)
        self._draw_text_box(c, f["id"], f["line2"], spec["line2"], self.font_b if spec["line2"]["bold"] else self.font_r, face_w, face_h)

    def draw_cell(self, c, x: float, y: float, f: dict | None) -> None:
        """1区画（105×148.5mm）を描く。下の面は正立、上の面は180°回転。"""
        spec = self.spec
        w = mm(spec["grid"]["cell_width_mm"])
        h = mm(spec["grid"]["cell_height_mm"])
        fold_y = y + mm(spec["fold"]["position_from_cell_bottom_mm"])
        if f is not None:
            # 下の面: 折って立てたとき手前側。上端が折り目
            c.saveState()
            c.translate(x, y)
            self.draw_face(c, f)
            c.restoreState()
            # 上の面: 区画の右上を原点にして180°回すと、上端が折り目に来る
            c.saveState()
            c.translate(x + w, y + h)
            c.rotate(180)
            self.draw_face(c, f)
            c.restoreState()
        # 切り取り線（外周の実線）
        cut = spec["cut_line"]
        c.setStrokeColor(HexColor(cut["color"]))
        c.setLineWidth(cut["width_pt"])
        c.setDash()
        c.rect(x, y, w, h, stroke=1, fill=0)
        # 折り目（区画の高さ中央の破線）
        line = spec["fold"]["line"]
        c.setStrokeColor(HexColor(line["color"]))
        c.setLineWidth(line["width_pt"])
        c.setDash([mm(v) for v in line["dash_mm"]])
        c.line(x, fold_y, x + w, fold_y)
        c.setDash()

    def render(self, rows: list[dict], out_path: Path, title: str) -> int:
        """名札PDFを書き出し、ページ数を返す。"""
        spec = self.spec
        fields = [self.badge_fields(r) for r in rows]
        # 種別ごとにまとめる（種別ごとに印刷・仕分けしやすくするため）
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

        pw, ph = mm(spec["paper"]["width_mm"]), mm(spec["paper"]["height_mm"])
        cw, ch = mm(spec["grid"]["cell_width_mm"]), mm(spec["grid"]["cell_height_mm"])
        cols, rws = spec["grid"]["cols"], spec["grid"]["rows"]
        per_page = cols * rws
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            c = rl_canvas.Canvas(str(out_path), pagesize=(pw, ph))
            c.setTitle(title)
            try:  # 印刷ダイアログの既定を「拡大縮小なし」にする（対応ビューアのみ）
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
                        y = ph - (row + 1) * ch  # 上の行から埋める
                        self.draw_cell(c, x, y, chunk[k] if k < len(chunk) else None)
                    c.showPage()
                    pages += 1
            c.save()
        except OSError as exc:
            raise BadgeError(f"PDFを書き出せません: {out_path}（{exc}）") from exc
        return pages


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="名簿CSVから卓上名札PDFを作る")
    ap.add_argument("--roster", required=True, type=Path, help="名簿CSV（BOM付きUTF-8）")
    ap.add_argument("--out", required=True, type=Path, help="出力PDF")
    ap.add_argument("--spec", type=Path, default=DEFAULT_SPEC, help="寸法仕様JSON")
    ap.add_argument("--status", default="出席", help="対象にする出欠の値。all で全員")
    ap.add_argument("--ids", default="", help="参加者IDをカンマ区切りで指定（指定時は --status を無視）")
    args = ap.parse_args(argv)
    try:
        spec = load_spec(args.spec)
        rows = load_roster(args.roster)
        if args.ids:
            wanted = [s.strip() for s in args.ids.split(",") if s.strip()]
            by_id = {r["参加者ID"]: r for r in rows}
            lost = [i for i in wanted if i not in by_id]
            if lost:
                raise BadgeError(f"名簿に無い参加者ID: {', '.join(lost)}")
            rows = [by_id[i] for i in wanted]
        elif args.status != "all":
            rows = [r for r in rows if r.get("出欠") == args.status]
        renderer = BadgeRenderer(spec)
        pages = renderer.render(rows, args.out, title=args.out.stem)
    except BadgeError as exc:
        print(f"[エラー] {exc}", file=sys.stderr)
        return 1
    print(f"[完了] {args.out} を出力しました（{len(rows)}名・{pages}ページ・フォント: {renderer.font_family}）")
    for w in renderer.warnings:
        print(f"[警告] {w}", file=sys.stderr)
    return 2 if renderer.warnings else 0


if __name__ == "__main__":
    sys.exit(main())
