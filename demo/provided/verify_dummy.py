#!/usr/bin/env python3
"""ダミーデータの検証（依頼書D-1〜D-7＋追加確認）を実行し、結果を表で出す。

方針:
    誤りや差分の件数は、生成スクリプトの記録をそのまま信じず、
    名簿の中身から独立に数え直して突き合わせる。
    D-6（目視）は、PNGへの変換と、文字が安全余白の内側にあるかの自動判定までを行う。
    枠・折り目・180°回転の見た目は、出力したPNGを人が見て確認する。

使い方:
    python3 verify_dummy.py [--png-dir 画像の出力先]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA = BASE_DIR / "data"
BADGE = BASE_DIR / "badge"
RESULTS: list[tuple[str, str, bool, str]] = []  # (番号, 項目, 合否, 根拠)


def check(no: str, item: str, ok: bool, detail: str) -> None:
    RESULTS.append((no, item, bool(ok), detail))


def read_csv(path: Path) -> list[dict]:
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except (OSError, UnicodeDecodeError) as exc:
        sys.exit(f"[エラー] CSVを読めません: {path}（{exc}）")


def norm_company(s: str) -> str:
    """表記ゆれを吸収した社名（同じ社かどうかの判定用）。"""
    s = unicodedata.normalize("NFKC", s).strip()
    return s.replace("(株)", "株式会社")


def norm_name(s: str) -> str:
    return unicodedata.normalize("NFKC", s).replace(" ", "").strip()


# ---------------------------------------------------------------------------
# 誤りの独立検出（D-3）
# ---------------------------------------------------------------------------
ZEN_ALNUM = re.compile(r"[Ａ-Ｚａ-ｚ０-９]")
MAIL_OK = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]+$")
OLD_CHARS = set("髙﨑邊")
MACHINE_DEP = re.compile(r"[①-⓿Ⅰ-ⅿ㈠-㉏㊀-㋿]")  # 丸数字・ローマ数字・㈱など


def detect(rows: list[dict]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = defaultdict(set)
    seen: dict[tuple, str] = {}
    for r in rows:
        i = r["参加者ID"]
        if re.search(r"㈱|\(株\)|（株）", r["会社名"]):
            found["社名の表記ゆれ"].add(i)
        if any(ZEN_ALNUM.search(r[c]) for c in ("会社名", "部署", "氏名")) or r["氏名"] != r["氏名"].strip(" 　"):
            found["全角英数字・全角スペース"].add(i)
        if r["メールアドレス"] == "":
            found["メールアドレスの欠落"].add(i)
        elif not MAIL_OK.match(r["メールアドレス"]):
            found["メールアドレスの形式不正"].add(i)
        if OLD_CHARS & set(r["氏名"]):
            found["旧字・異体字"].add(i)
        if MACHINE_DEP.search(r["備考"]):
            found["機種依存文字"].add(i)
        key = (norm_name(r["氏名"]), norm_company(r["会社名"]))
        if key in seen:
            found["同一人物の重複登録"].add(i)  # 後から登録された方を重複とみなす
        else:
            seen[key] = i
    return found


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
def run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    except FileNotFoundError:
        sys.exit(f"[エラー] {cmd[0]} がありません。poppler-utils を導入してください")
    except subprocess.CalledProcessError as exc:
        sys.exit(f"[エラー] {' '.join(cmd)} が失敗しました: {exc.stderr}")


def pdf_page_sizes(pdf: Path) -> list[tuple[float, float]]:
    pages = int(re.search(r"Pages:\s+(\d+)", run(["pdfinfo", str(pdf)])).group(1))
    out = run(["pdfinfo", "-f", "1", "-l", str(pages), str(pdf)])
    return [(float(w), float(h)) for w, h in re.findall(r"Page\s+\d+ size:\s+([\d.]+) x ([\d.]+)", out)]


def words_outside_safe_area(pdf: Path, spec: dict) -> tuple[int, list[str]]:
    """全ての文字が、いずれかの面の安全余白の内側にあるかを確かめる。"""
    mm = 72 / 25.4
    cw, ch = spec["grid"]["cell_width_mm"] * mm, spec["grid"]["cell_height_mm"] * mm
    fh = spec["fold"]["face_height_mm"] * mm
    m = spec["safe_margin_mm"] * mm
    html = run(["pdftotext", "-bbox", str(pdf), "-"])
    bad, total, page = [], 0, 0
    for line in html.splitlines():
        if "<page " in line:
            page += 1
        mt = re.search(r'xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>', line)
        if not mt:
            continue
        x0, y0, x1, y1 = map(float, mt.groups()[:4])
        total += 1
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        col, row = int(cx // cw), int(cy // ch)
        fx0 = col * cw
        fy0 = row * ch + (fh if (cy - row * ch) >= fh else 0)  # 上の面か下の面か
        tol = 0.5
        if not (x0 >= fx0 + m - tol and x1 <= fx0 + cw - m + tol and y0 >= fy0 + m - tol and y1 <= fy0 + fh - m + tol):
            bad.append(f"p{page}:{mt.group(5)}")
    return total, bad


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--png-dir", type=Path, default=None, help="D-6用のPNG出力先（省略時は変換しない）")
    args = ap.parse_args()

    v1, v2 = read_csv(DATA / "roster_v1.csv"), read_csv(DATA / "roster_v2.csv")
    issues = read_csv(DATA / "expected_issues.csv")
    changes = read_csv(DATA / "changes_v1_to_v2.csv")
    try:
        spec = json.loads((BADGE / "badge_spec.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        sys.exit(f"[エラー] badge_spec.json を読めません: {exc}")

    dup_ids = {r["参加者ID"] for r in issues if r["誤りの種類"] == "同一人物の重複登録"}
    people = [r for r in v1 if r["参加者ID"] not in dup_ids]  # 重複行を除いた実人数

    # D-1 件数
    cat = Counter(r["参加区分"] for r in people)
    check("D-1", "参加区分の人数（重複行を除く）",
          cat == Counter({"パートナー": 140, "社員": 45, "部長": 10, "登壇者": 5}), dict(cat).__repr__())
    att = Counter(r["出欠"] for r in people)
    check("D-1", "出欠（出席75%・欠席10%・未回答15%）",
          att == Counter({"出席": 150, "欠席": 20, "未回答": 30}), repr(dict(att)))
    partners = [r for r in people if r["参加区分"] == "パートナー"]
    comp_status: dict[str, set] = defaultdict(set)
    for r in partners:
        comp_status[norm_company(r["会社名"])].add(r["提出状況"])
    n_comp = len(comp_status)
    unsub = [c for c, s in comp_status.items() if s == {"未提出"}]
    mixed = [c for c, s in comp_status.items() if len(s) > 1]
    sizes = Counter(norm_company(r["会社名"]) for r in partners)
    check("D-1", "パートナー70社×2名", n_comp == 70 and set(sizes.values()) == {2}, f"{n_comp}社、1社あたり{sorted(set(sizes.values()))}名")
    check("D-1", "未提出10社・同じ社の2名は同じ値", len(unsub) == 10 and not mixed,
          f"未提出{len(unsub)}社（{sum(sizes[c] for c in unsub)}名）、値が割れた社{len(mixed)}")
    check("D-1", "名札種別の割当（部長＝社員用）",
          all(r["名札種別"] == spec["type_mapping"][r["参加区分"]] for r in v1), "全行がbadge_spec.jsonの割当と一致")
    check("D-1", "主催企業の社名", all(r["会社名"] == "サンプルテクノソリューションズ株式会社"
                                  for r in people if r["参加区分"] in ("社員", "部長")), "社員・部長の全員")

    # D-2 ID
    ids = [r["参加者ID"] for r in v1]
    check("D-2", "参加者IDが一意", len(ids) == len(set(ids)) and all(re.fullmatch(r"P\d{4}", i) for i in ids),
          f"{len(ids)}行・重複なし・P0001形式")
    by_id = {r["参加者ID"]: r for r in v1}
    dup_pairs = [(r["参加者ID"], r["内容"][:5]) for r in issues if r["誤りの種類"] == "同一人物の重複登録"]
    ok = all(norm_name(by_id[d]["氏名"]) == norm_name(by_id[o]["氏名"]) and d != o for d, o in dup_pairs)
    check("D-2", "重複登録はIDが違う別行", ok and len(dup_pairs) == 2, ", ".join(f"{d}≒{o}" for d, o in dup_pairs))

    # D-3 誤りの件数
    found = detect(v1)
    expected: dict[str, set[str]] = defaultdict(set)
    for r in issues:
        expected[r["誤りの種類"]].add(r["参加者ID"])
    spec_counts = {"社名の表記ゆれ": 3, "全角英数字・全角スペース": 3, "メールアドレスの欠落": 2,
                   "メールアドレスの形式不正": 2, "同一人物の重複登録": 2, "旧字・異体字": 3, "機種依存文字": 2}
    for kind, n in spec_counts.items():
        check("D-3", f"誤り: {kind}", expected[kind] == found[kind] and len(found[kind]) == n,
              f"記録{len(expected[kind])}件 / 名簿から検出{len(found[kind])}件 / 指定{n}件")
    extra = set(found) - set(spec_counts)
    check("D-3", "誤りの合計（15〜20件）", 15 <= len(issues) <= 20 and not extra, f"{len(issues)}件")

    # D-4 差分
    a, b = {r["参加者ID"]: r for r in v1}, {r["参加者ID"]: r for r in v2}
    actual = set()
    for i in b.keys() - a.keys():
        actual.add((i, "（行追加）", "", ""))
    for i in a.keys() - b.keys():
        actual.add((i, "（行削除）", "", ""))
    stamp_changed = set()
    for i in a.keys() & b.keys():
        for col in a[i]:
            if col == "更新日時":
                if a[i][col] != b[i][col]:
                    stamp_changed.add(i)
            elif a[i][col] != b[i][col]:
                actual.add((i, col, a[i][col], b[i][col]))
    recorded = {(r["参加者ID"], r["項目"], r["変更前"], r["変更後"] if r["項目"] != "（行追加）" else "") for r in changes}
    check("D-4", "差分の記録と実際の差分が一致", recorded == actual, f"記録{len(recorded)}件 / 実差分{len(actual)}件")
    kinds = Counter((r["変更種別"], r["変更前"], r["変更後"]) if r["変更種別"] == "出欠変更" else r["変更種別"] for r in changes)
    check("D-4", "内訳（出席→欠席2・未回答→出席3・氏名修正1・新規1）",
          kinds[("出欠変更", "出席", "欠席")] == 2 and kinds[("出欠変更", "未回答", "出席")] == 3
          and kinds["氏名修正"] == 1 and kinds["新規追加"] == 1, repr(dict(kinds)))
    changed_ids = {r["参加者ID"] for r in changes if r["変更種別"] != "新規追加"}
    check("D-4", "更新日時が変わったのは変更行だけ", stamp_changed == changed_ids, f"{len(stamp_changed)}行")

    # D-5 PDFのページサイズ
    for name in ("badge_sample.pdf", "badge_roster_v1.pdf"):
        sizes_pt = pdf_page_sizes(BADGE / name)
        ok = all(abs(w * 25.4 / 72 - 210) < 0.1 and abs(h * 25.4 / 72 - 297) < 0.1 for w, h in sizes_pt)
        check("D-5", f"{name} のページサイズ", ok and sizes_pt, f"{len(sizes_pt)}ページすべて210×297mm" if ok else repr(sizes_pt[:3]))
    attend_v1 = sum(1 for r in v1 if r["出欠"] == "出席")
    text = run(["pdftotext", str(BADGE / "badge_roster_v1.pdf"), "-"])
    present = [r for r in v1 if r["氏名"].strip(" 　") in text]
    absent_in = [r["参加者ID"] for r in present if r["出欠"] != "出席"]
    attend_in = sum(1 for r in present if r["出欠"] == "出席")
    check("D-5", "badge_roster_v1.pdf は出席者のみ", attend_in == attend_v1 and not absent_in,
          f"出席{attend_v1}行（重複行1を含む）は全員あり、欠席・未回答の混入{len(absent_in)}名")

    # D-6 はみ出し（自動判定）＋PNG化
    for name in ("badge_sample.pdf", "badge_roster_v1.pdf"):
        total, bad = words_outside_safe_area(BADGE / name, spec)
        check("D-6", f"{name} の文字が安全余白5mmの内側", not bad and total > 0,
              f"{total}語中、はみ出し{len(bad)}語" + (f"（{', '.join(bad[:5])}）" if bad else ""))
    sample_text = run(["pdftotext", str(BADGE / "badge_sample.pdf"), "-"])
    check("D-6", "見本に旧字（髙・﨑・邊）と最長社名を含む",
          all(c in sample_text for c in "髙﨑邊") and "トランスフォーメーション" in sample_text, "pdftotextで抽出して確認")
    if args.png_dir:
        args.png_dir.mkdir(parents=True, exist_ok=True)
        run(["pdftoppm", "-r", "60", "-png", str(BADGE / "badge_sample.pdf"), str(args.png_dir / "sample")])
        run(["pdftoppm", "-r", "60", "-png", "-f", "1", "-l", "3", str(BADGE / "badge_roster_v1.pdf"), str(args.png_dir / "roster")])
        check("D-6", "PNG変換（目視用）", True, f"{args.png_dir} に出力。枠・折り目・180°回転は目視で確認する")

    # D-7 文字コード
    for path in sorted(DATA.glob("*.csv")):
        raw = path.read_bytes()
        try:
            txt = raw.decode("utf-8-sig", errors="strict")
            ok = raw.startswith(b"\xef\xbb\xbf") and "�" not in txt
            detail = "BOMあり・厳密デコード成功・置換文字なし"
        except UnicodeDecodeError as exc:
            ok, detail = False, str(exc)
        check("D-7", f"{path.name} の文字コード", ok, detail)
    joined = "".join(r["氏名"] + r["備考"] + r["会社名"] + r["メールアドレス"] for r in v1)
    check("D-7", "特殊文字が化けずに読める", all(c in joined for c in "髙﨑邊①②㈱＠Ａ"), "髙 﨑 邊 ① ② ㈱ Ａ を確認")

    # 追加確認: xlsxとCSVが同じ内容か、メールが予約済みドメインだけか
    try:
        from openpyxl import load_workbook
        for ver, rows in (("v1", v1), ("v2", v2)):
            ws = load_workbook(DATA / f"roster_{ver}.xlsx", read_only=False).active
            vals = [[("" if c.value is None else str(c.value)) for c in row] for row in ws.iter_rows()]
            same = vals[0] == list(rows[0].keys()) and vals[1:] == [list(r.values()) for r in rows]
            check("追加", f"roster_{ver}.xlsx とCSVが同内容・見出し固定", same and ws.freeze_panes == "A2",
                  f"{len(vals) - 1}行、freeze_panes={ws.freeze_panes}、filter={ws.auto_filter.ref}")
    except ImportError:
        check("追加", "xlsxの照合", False, "openpyxlが無いため未実施")
    domains = {r["メールアドレス"].replace("＠", "@").split("@")[-1] for r in v2 if "@" in r["メールアドレス"].replace("＠", "@")}
    ok = all(d in ("example.com", "example.co.jp") or d.endswith(".example") for d in domains)
    check("追加", "メールは予約済みドメインのみ", ok, f"{len(domains)}ドメイン（example.com / example.co.jp / *.example）")
    sys.path.insert(0, str(BASE_DIR))
    from generate_dummy import FAMOUS_NAMES
    comps = {norm_company(r["会社名"]) for r in v2}
    hits = [(c, f) for c in comps for f in FAMOUS_NAMES if f.upper() in c.upper()]
    check("追加", "社名が著名企業名を含まない", not hits, f"{len(comps)}社 × 照合語{len(FAMOUS_NAMES)}語で一致{len(hits)}件（手元リスト照合）")

    # 結果表
    lines = ["| No. | 確認項目 | 結果 | 根拠 |", "|---|---|---|---|"]
    for no, item, ok, detail in RESULTS:
        lines.append(f"| {no} | {item} | {'✅ 合格' if ok else '❌ 不合格'} | {detail} |")
    print("\n".join(lines))
    failed = [r for r in RESULTS if not r[2]]
    print(f"\n合格 {len(RESULTS) - len(failed)} / {len(RESULTS)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
