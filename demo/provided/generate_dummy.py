#!/usr/bin/env python3
"""AMD × ai& Build Day 用のダミー名簿・開催概要・名札PDFを生成する。

目的:
    ハッカソンで「パートナー会の参加者対応の自動化」を作る開発者に、
    実在の企業・個人を含まない入力データを渡す。
    点検機能のデモ用に、記録付きの誤りをわざと混ぜる。

再現性:
    乱数シードを固定している。何度実行しても同じファイルができる
    （名札PDFの作成日時メタデータだけは実行ごとに変わる）。

出力（このスクリプトと同じフォルダ配下）:
    data/roster_v1.csv / .xlsx, data/roster_v2.csv / .xlsx
    data/expected_issues.csv, data/changes_v1_to_v2.csv, data/event.json
    badge/badge_sample.pdf, badge/badge_roster_v1.pdf
    ※ badge/badge_spec.json は手で管理する正本。ここでは読むだけ。
"""
from __future__ import annotations

import copy
import csv
import datetime as dt
import json
import random
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
BADGE_DIR = BASE_DIR / "badge"
SPEC_PATH = BADGE_DIR / "badge_spec.json"

SEED = 20261201  # Build Day の開催日。値を変えると全データが変わる
HOST = "サンプルテクノソリューションズ株式会社"  # 主催企業（架空）
HOST_DOMAIN = "example.co.jp"
SPEAKER_DOMAIN = "example.com"

COLUMNS = ["参加者ID", "会社名", "部署", "役職", "氏名", "氏名カナ", "メールアドレス",
           "参加区分", "名札種別", "出欠", "提出状況", "更新日時", "備考"]

# 区分ごとの人数（依頼の指定どおり）
N_PARTNER_COMPANIES = 70
N_EMPLOYEE, N_MANAGER = 45, 10
N_ATTEND, N_ABSENT, N_NOREPLY = 150, 20, 30  # 出席75%・欠席10%・未回答15%（200名基準）
N_UNSUBMITTED_COMPANIES = 10

# ---------------------------------------------------------------------------
# 架空データの素材
# ---------------------------------------------------------------------------
# 姓（漢字, カナ, ローマ字）。旧字デモと混同しないよう 高橋・山崎・渡辺 は入れない
SURNAMES = [
    ("佐藤", "サトウ", "sato"), ("鈴木", "スズキ", "suzuki"), ("田中", "タナカ", "tanaka"),
    ("伊藤", "イトウ", "ito"), ("中村", "ナカムラ", "nakamura"), ("小林", "コバヤシ", "kobayashi"),
    ("加藤", "カトウ", "kato"), ("吉田", "ヨシダ", "yoshida"), ("山田", "ヤマダ", "yamada"),
    ("佐々木", "ササキ", "sasaki"), ("山口", "ヤマグチ", "yamaguchi"), ("松本", "マツモト", "matsumoto"),
    ("井上", "イノウエ", "inoue"), ("木村", "キムラ", "kimura"), ("林", "ハヤシ", "hayashi"),
    ("清水", "シミズ", "shimizu"), ("山本", "ヤマモト", "yamamoto"), ("森", "モリ", "mori"),
    ("池田", "イケダ", "ikeda"), ("橋本", "ハシモト", "hashimoto"), ("阿部", "アベ", "abe"),
    ("石川", "イシカワ", "ishikawa"), ("山下", "ヤマシタ", "yamashita"), ("中島", "ナカジマ", "nakajima"),
    ("石井", "イシイ", "ishii"), ("小川", "オガワ", "ogawa"), ("前田", "マエダ", "maeda"),
    ("岡田", "オカダ", "okada"), ("長谷川", "ハセガワ", "hasegawa"), ("藤田", "フジタ", "fujita"),
    ("後藤", "ゴトウ", "goto"), ("近藤", "コンドウ", "kondo"), ("村上", "ムラカミ", "murakami"),
    ("遠藤", "エンドウ", "endo"), ("青木", "アオキ", "aoki"), ("坂本", "サカモト", "sakamoto"),
    ("斉藤", "サイトウ", "saito"), ("福田", "フクダ", "fukuda"), ("太田", "オオタ", "ota"),
    ("西村", "ニシムラ", "nishimura"), ("藤井", "フジイ", "fujii"), ("岡本", "オカモト", "okamoto"),
    ("松田", "マツダ", "matsuda"), ("中川", "ナカガワ", "nakagawa"), ("原田", "ハラダ", "harada"),
    ("小野", "オノ", "ono"), ("竹内", "タケウチ", "takeuchi"), ("金子", "カネコ", "kaneko"),
    ("和田", "ワダ", "wada"), ("中野", "ナカノ", "nakano"),
]
GIVEN_NAMES = [
    ("太郎", "タロウ", "taro"), ("健一", "ケンイチ", "kenichi"), ("翔太", "ショウタ", "shota"),
    ("大輔", "ダイスケ", "daisuke"), ("拓也", "タクヤ", "takuya"), ("直樹", "ナオキ", "naoki"),
    ("博之", "ヒロユキ", "hiroyuki"), ("和也", "カズヤ", "kazuya"), ("誠", "マコト", "makoto"),
    ("隆", "タカシ", "takashi"), ("健太郎", "ケンタロウ", "kentaro"), ("亮", "リョウ", "ryo"),
    ("悠斗", "ユウト", "yuto"), ("蓮", "レン", "ren"), ("修", "オサム", "osamu"),
    ("剛", "ツヨシ", "tsuyoshi"), ("俊介", "シュンスケ", "shunsuke"), ("洋平", "ヨウヘイ", "yohei"),
    ("雄一", "ユウイチ", "yuichi"), ("慎也", "シンヤ", "shinya"), ("花子", "ハナコ", "hanako"),
    ("陽子", "ヨウコ", "yoko"), ("裕子", "ユウコ", "yuko"), ("美穂", "ミホ", "miho"),
    ("由美", "ユミ", "yumi"), ("真理", "マリ", "mari"), ("恵", "メグミ", "megumi"),
    ("彩", "アヤ", "aya"), ("美咲", "ミサキ", "misaki"), ("優子", "ユウコ", "yuko"),
    ("奈々", "ナナ", "nana"), ("智子", "トモコ", "tomoko"), ("麻衣", "マイ", "mai"),
    ("理恵", "リエ", "rie"), ("香織", "カオリ", "kaori"), ("千尋", "チヒロ", "chihiro"),
    ("結衣", "ユイ", "yui"), ("沙織", "サオリ", "saori"), ("舞", "マイ", "mai"),
    ("菜摘", "ナツミ", "natsumi"),
]
# 社名の部品。「自然語＋カタカナ語＋業種」の3語を組み合わせ、実在名と重なりにくくする
NAME_PREFIX = [
    ("青葉", "aoba"), ("若潮", "wakashio"), ("白樺", "shirakaba"), ("朝凪", "asanagi"),
    ("翠嶺", "suirei"), ("紅葉", "momiji"), ("碧海", "hekikai"), ("桜丘", "sakuragaoka"),
    ("緑風", "ryokufu"), ("星影", "hoshikage"), ("清流", "seiryu"), ("春霞", "harugasumi"),
    ("東雲", "shinonome"), ("夕凪", "yunagi"),
]
NAME_MIDDLE = [
    ("リンク", "link"), ("ブリッジ", "bridge"), ("ネクサス", "nexus"), ("フォレスト", "forest"),
    ("クレスト", "crest"), ("ウェーブ", "wave"), ("スクエア", "square"), ("ベース", "base"),
    ("ノード", "node"), ("アーク", "arc"),
]
# 英字入りの業種（IT・DX・AI）は、全角英数字の誤りを入れる対象になる
BUSINESS = ["システム工業", "情報サービス", "ITサービス", "ソリューションズ", "テクノロジー",
            "データ工房", "ネットワーク", "エンジニアリング", "DXパートナーズ", "電子",
            "AIラボ", "ソフト開発", "情報システム", "クラウド"]
# 名札の縮小・折り返しを試すための最長社名
LONGEST_COMPANY = ("東日本広域デジタルトランスフォーメーション推進ソリューションズ株式会社", "higashinihon-dx")

PARTNER_DEPTS = ["営業本部 第一営業部", "ソリューション営業部", "システム開発部", "技術推進部",
                 "経営企画室", "パートナー営業部", "カスタマーサクセス部", "情報システム部",
                 "マーケティング部", "事業開発部"]
PARTNER_TITLES = (["部長", "課長", "係長", "主任", "マネージャー", "担当", ""], [2, 3, 2, 3, 2, 3, 2])
HOST_DEPTS = ["パートナー推進部", "クラウドソリューション部", "DX推進部", "システム基盤部",
              "アプリケーション開発部", "営業企画部", "セキュリティ技術部", "データ活用推進部",
              "ネットワーク技術部", "品質管理部"]
EMPLOYEE_TITLES = (["担当", "主任", "課長代理", "課長"], [5, 3, 1, 1])
NORMAL_NOTES = (["", "懇親会のみ欠席", "16時頃に遅れて参加", "駐車場の利用を希望", "名刺交換を希望"],
                [20, 1, 1, 1, 1])

# 実在の著名企業・ブランド名の照合リスト。生成した社名に含まれていたら止める。
# 外部APIは使わない方針のため、手元のリストとの照合に限る（網羅ではない）
FAMOUS_NAMES = [
    "日立", "富士通", "日本電気", "NEC", "NTT", "東芝", "ソニー", "パナソニック", "三菱", "三井",
    "住友", "伊藤忠", "丸紅", "トヨタ", "ホンダ", "日産", "キヤノン", "リコー", "京セラ", "シャープ",
    "楽天", "ソフトバンク", "KDDI", "野村", "大塚商会", "SCSK", "TIS", "ユニシス", "BIPROGY",
    "富士ソフト", "オービック", "IIJ", "GMO", "CTC", "アクセンチュア", "アビーム", "デロイト",
    "IBM", "オラクル", "マイクロソフト", "グーグル", "アマゾン", "AMD", "インテル", "デル",
    "レノボ", "シスコ", "ネットワン", "ユニアデックス", "日鉄", "JFE", "セコム", "サイボウズ",
    "みずほ", "りそな", "第一生命", "日本生命", "東京海上", "電通", "博報堂", "リクルート",
    "ヤフー", "LINE", "メルカリ", "サイバーエージェント", "DeNA", "オムロン", "キーエンス",
    "村田製作所", "TDK", "アルプス", "ブラザー", "エプソン", "ニコン", "オリンパス", "コニカ",
    "日本ユニシス", "ネットワンシステムズ", "日鉄ソリューションズ", "NSSOL", "SAP", "セールスフォース",
]


class GenerateError(Exception):
    """生成処理で利用者に原因を伝えるべき失敗。"""


def pid(n: int) -> str:
    """参加者IDを P0001 形式にする。差分判定の鍵になる。"""
    return f"P{n:04d}"


# ---------------------------------------------------------------------------
# 名簿の生成
# ---------------------------------------------------------------------------
def build_companies(rng: random.Random) -> list[dict]:
    """架空のパートナー企業70社を作る。前株・後株を混ぜて実務の名簿に近づける。"""
    pairs = rng.sample([(p, m) for p in NAME_PREFIX for m in NAME_MIDDLE], N_PARTNER_COMPANIES)
    businesses = BUSINESS * (N_PARTNER_COMPANIES // len(BUSINESS) + 1)
    rng.shuffle(businesses)
    companies = []
    for i, ((pj, pr), (mj, mr)) in enumerate(pairs):
        base = pj + mj + businesses[i]
        name = f"株式会社{base}" if rng.random() < 0.3 else f"{base}株式会社"
        companies.append({"name": name, "domain": f"{pr}-{mr}.example"})
    # 1社を最長社名に差し替える（名札の折り返し確認用）
    companies[17] = {"name": LONGEST_COMPANY[0], "domain": f"{LONGEST_COMPANY[1]}.example"}
    return companies


def check_fictional(names: list[str]) -> None:
    """生成した社名に著名企業名が含まれていないかを照合する。"""
    hits = [(n, f) for n in names for f in FAMOUS_NAMES if f.upper() in n.upper()]
    if hits:
        raise GenerateError("著名企業名と重なる社名があります: " + ", ".join(f"{n}（{f}）" for n, f in hits))


class NamePool:
    """氏名を重複なく払い出す。重複登録の誤り以外で同姓同名が出ないようにするため。"""

    def __init__(self, rng: random.Random):
        combos = [(s, g) for s in SURNAMES for g in GIVEN_NAMES]
        rng.shuffle(combos)
        self.combos = combos
        self.used: set[str] = set()

    def take(self) -> tuple[tuple, tuple]:
        while self.combos:
            s, g = self.combos.pop()
            if s[0] + g[0] not in self.used:
                self.used.add(s[0] + g[0])
                return s, g
        raise GenerateError("氏名の組み合わせが足りません")


class MailBook:
    """メールアドレスを払い出す。同じドメインで重なったら連番を付ける。"""

    def __init__(self):
        self.used: set[str] = set()

    def make(self, given_r: str, sur_r: str, domain: str) -> str:
        local = f"{given_r}.{sur_r}"
        addr, n = f"{local}@{domain}", 2
        while addr in self.used:
            addr, n = f"{local}{n}@{domain}", n + 1
        self.used.add(addr)
        return addr


def rand_time(rng: random.Random, start: dt.datetime, end: dt.datetime) -> str:
    """業務時間帯（9〜18時）の更新日時を返す。"""
    days = (end.date() - start.date()).days
    d = start.date() + dt.timedelta(days=rng.randint(0, days))
    t = dt.datetime.combine(d, dt.time(rng.randint(9, 17), rng.randint(0, 59)))
    return t.strftime("%Y-%m-%d %H:%M")


def make_person(rng, names: NamePool, mails: MailBook, *, company, dept, title, category,
                domain, mapping, surname=None) -> dict:
    s, g = names.take()
    if surname is not None:  # 旧字デモなど、姓を指定したい場合
        s = surname
        names.used.add(s[0] + g[0])
    return {
        "会社名": company, "部署": dept, "役職": title,
        "氏名": f"{s[0]} {g[0]}", "氏名カナ": f"{s[1]} {g[1]}",
        "メールアドレス": mails.make(g[2], s[2], domain),
        "参加区分": category, "名札種別": mapping[category],
        "出欠": "", "提出状況": "", "更新日時": "", "備考": "",
        "_sur": s, "_given": g,  # 内部用（出力しない）
    }


def build_roster(rng: random.Random, mapping: dict) -> tuple[list[dict], dict]:
    """誤りを入れる前の正しい名簿（200名）を作る。"""
    names, mails = NamePool(rng), MailBook()
    companies = build_companies(rng)
    check_fictional([c["name"] for c in companies])
    people: list[dict] = []
    titles, weights = PARTNER_TITLES

    # パートナー: 70社×2名。同じ社の2名は並べて登録する
    for ci, comp in enumerate(companies):
        for _ in range(2):
            p = make_person(rng, names, mails, company=comp["name"],
                            dept=rng.choice(PARTNER_DEPTS), title=rng.choices(titles, weights)[0],
                            category="パートナー", domain=comp["domain"], mapping=mapping)
            p["_company_index"] = ci
            people.append(p)
    # 社員 45名
    et, ew = EMPLOYEE_TITLES
    for _ in range(N_EMPLOYEE):
        people.append(make_person(rng, names, mails, company=HOST, dept=rng.choice(HOST_DEPTS),
                                  title=rng.choices(et, ew)[0], category="社員",
                                  domain=HOST_DOMAIN, mapping=mapping))
    # 部長 10名（1部に1名）
    for dept in HOST_DEPTS:
        people.append(make_person(rng, names, mails, company=HOST, dept=dept, title="部長",
                                  category="部長", domain=HOST_DOMAIN, mapping=mapping))
    # 登壇者 5名（社外2・社内3）。社外はパートナー70社とは別の架空企業
    speakers = [
        ("株式会社夕映クラウドアーキテクツ", "", "代表取締役", SPEAKER_DOMAIN),
        ("雪月デジタル研究所株式会社", "研究開発部", "主席研究員", SPEAKER_DOMAIN),
        (HOST, "クラウド事業本部", "執行役員", HOST_DOMAIN),
        (HOST, "DX事業本部", "本部長", HOST_DOMAIN),
        (HOST, "技術戦略室", "シニアアーキテクト", HOST_DOMAIN),
    ]
    check_fictional([s[0] for s in speakers if s[0] != HOST] + [HOST])
    for comp, dept, title, domain in speakers:
        people.append(make_person(rng, names, mails, company=comp, dept=dept, title=title,
                                  category="登壇者", domain=domain, mapping=mapping))
    for i, p in enumerate(people, start=1):
        p["参加者ID"] = pid(i)
    return people, {"companies": companies}


def assign_status(rng: random.Random, people: list[dict], forced_attend: set[str],
                  companies: list[dict]) -> set[int]:
    """出欠と提出状況を、指定の件数ちょうどになるよう割り当てる。"""
    rest = [p for p in people if p["参加者ID"] not in forced_attend]
    rng.shuffle(rest)
    n_attend_rest = N_ATTEND - len(forced_attend)
    if n_attend_rest < 0 or len(rest) != N_ABSENT + N_NOREPLY + n_attend_rest:
        raise GenerateError("出欠の件数設定と人数が合いません")
    for p in people:
        if p["参加者ID"] in forced_attend:
            p["出欠"] = "出席"
    for k, p in enumerate(rest):
        p["出欠"] = "出席" if k < n_attend_rest else ("欠席" if k < n_attend_rest + N_ABSENT else "未回答")

    # 提出状況はパートナー企業単位。同じ社の2名は同じ値にそろえる
    unsubmitted = set(rng.sample(range(len(companies)), N_UNSUBMITTED_COMPANIES))
    for p in people:
        if p["参加区分"] == "パートナー":
            p["提出状況"] = "未提出" if p["_company_index"] in unsubmitted else "提出済"
        else:
            p["提出状況"] = "提出済"  # 主催側と登壇者は事務局が把握済みのため提出済とする
    return unsubmitted


# ---------------------------------------------------------------------------
# 誤りの注入
# ---------------------------------------------------------------------------
def to_zenkaku(s: str) -> str:
    """英数字を全角に変える（誤りの作成用）。"""
    return "".join(chr(ord(c) + 0xFEE0) if c.isascii() and c.isalnum() else c for c in s)


def inject_errors(rng: random.Random, people: list[dict], protected: set[str], plan: dict) -> tuple[list[dict], list[dict]]:
    """点検デモ用の誤りを入れ、正解表（expected_issues）を返す。

    1行に1種類の誤りだけを入れる。点検結果の答え合わせを簡単にするため。
    """
    issues: list[dict] = []
    used: set[str] = set(protected)
    used_companies: set[int] = set()
    partners = [p for p in people if p["参加区分"] == "パートナー"]
    employees = [p for p in people if p["参加区分"] == "社員"]

    def pick(pool, cond=lambda p: True):
        cands = [p for p in pool if p["参加者ID"] not in used and cond(p)]
        p = rng.choice(cands)
        used.add(p["参加者ID"])
        return p

    def pick_company_member(cond=lambda p: True):
        p = pick(partners, lambda q: q["_company_index"] not in used_companies
                 and q["会社名"] != LONGEST_COMPANY[0] and cond(q))
        used_companies.add(p["_company_index"])
        return p

    def add(p, kind, detail, correct):
        issues.append({"参加者ID": p["参加者ID"], "誤りの種類": kind, "内容": detail, "正しい値": correct})

    # 1) 社名の表記ゆれ 3件（㈱・(株)・（株））。同じ社のもう1名は正しい表記のまま
    for variant in ("㈱", "(株)", "（株）"):
        p = pick_company_member()
        right = p["会社名"]
        p["会社名"] = right.replace("株式会社", variant)
        add(p, "社名の表記ゆれ", f"会社名が「{p['会社名']}」（「株式会社」を「{variant}」と表記）", right)

    # 2) 全角英数字・全角スペース 3件
    p = pick_company_member(lambda q: any(c.isascii() and c.isalpha() for c in q["会社名"]))
    right = p["会社名"]
    p["会社名"] = to_zenkaku(right)
    add(p, "全角英数字・全角スペース", f"会社名の英字が全角（{p['会社名']}）", right)
    p = pick(employees)
    p["部署"] = "DX推進部"
    right = p["部署"]
    p["部署"] = to_zenkaku(right)
    add(p, "全角英数字・全角スペース", f"部署の英字が全角（{p['部署']}）", right)
    p = pick(partners)
    right = p["氏名"]
    p["氏名"] = f"　{right}　"
    add(p, "全角英数字・全角スペース", "氏名の前後に全角スペース", right)

    # 3) メールアドレスの欠落 2件
    for pool in (partners, employees):
        p = pick(pool)
        right = p["メールアドレス"]
        p["メールアドレス"] = ""
        add(p, "メールアドレスの欠落", "メールアドレスが空欄", f"{right}（本人に確認して補記）")

    # 4) メールアドレスの形式不正 2件（@なし・全角＠）
    p = pick(partners)
    right = p["メールアドレス"]
    p["メールアドレス"] = right.replace("@", ".", 1)
    add(p, "メールアドレスの形式不正", f"「@」が無い（{p['メールアドレス']}）", right)
    p = pick(partners)
    right = p["メールアドレス"]
    p["メールアドレス"] = right.replace("@", "＠")
    add(p, "メールアドレスの形式不正", f"「@」が全角の「＠」（{p['メールアドレス']}）", right)

    # 5) 旧字・異体字 3件。名札で正しく表示できるかの確認にも使う
    for alt, plain, kind_note in plan["old_chars"]:
        p = plan["old_char_people"][alt]
        add(p, "旧字・異体字", f"氏名に「{alt}」を含む（{kind_note}）",
            f"{p['氏名'].replace(alt, plain)}（システム登録用の代替表記。名札は本人表記のまま）")

    # 6) 機種依存文字 2件（備考の丸数字）
    for text, right in (("①懇親会に参加", "(1)懇親会に参加"), ("②駐車場を利用", "(2)駐車場を利用")):
        p = pick(partners + employees)
        p["備考"] = text
        add(p, "機種依存文字", f"備考に丸数字（{text[0]}）", right)

    # 7) 同一人物の重複登録 2件。IDだけが違う別行として末尾に追加する
    dups = []
    for k in range(2):
        orig = pick(partners)
        d = copy.deepcopy(orig)
        d["参加者ID"] = pid(len(people) + 1 + k)
        d["更新日時"] = (dt.datetime.strptime(orig["更新日時"], "%Y-%m-%d %H:%M")
                     + dt.timedelta(days=3, hours=1)).strftime("%Y-%m-%d %H:%M")
        dups.append(d)
        add(d, "同一人物の重複登録", f"{orig['参加者ID']} と氏名・会社名が同じ（IDだけが違う）",
            f"{orig['参加者ID']} に統合して本行を削除")
    plan["dup_ids"] = [d["参加者ID"] for d in dups]
    plan["error_ids"] = used
    return dups, issues


# ---------------------------------------------------------------------------
# 2版目（差分デモ用）
# ---------------------------------------------------------------------------
def make_v2(rng: random.Random, v1: list[dict], plan: dict, names: dict, mapping: dict) -> tuple[list[dict], list[dict]]:
    """v1 をもとに v2 を作り、変更点を記録する。誤りのある行は変更しない。"""
    v2 = copy.deepcopy(v1)
    changes: list[dict] = []
    stamp_start = dt.datetime(2027, 2, 2, 9, 0)
    stamp_end = dt.datetime(2027, 2, 4, 18, 0)
    clean = [r for r in v2 if r["参加者ID"] not in plan["error_ids"] and r["参加者ID"] not in plan["dup_ids"]
             and r["参加区分"] in ("パートナー", "社員")]
    taken: set[str] = set()

    def pick(cond):
        r = rng.choice([x for x in clean if x["参加者ID"] not in taken and cond(x)])
        taken.add(r["参加者ID"])
        return r

    def log(r, kind, field, before, after):
        changes.append({"参加者ID": r["参加者ID"], "変更種別": kind, "項目": field, "変更前": before, "変更後": after})

    for _ in range(2):  # 出席→欠席
        r = pick(lambda x: x["出欠"] == "出席")
        r["出欠"] = "欠席"
        r["更新日時"] = rand_time(rng, stamp_start, stamp_end)
        log(r, "出欠変更", "出欠", "出席", "欠席")
    for _ in range(3):  # 未回答→出席
        r = pick(lambda x: x["出欠"] == "未回答")
        r["出欠"] = "出席"
        r["更新日時"] = rand_time(rng, stamp_start, stamp_end)
        log(r, "出欠変更", "出欠", "未回答", "出席")
    # 氏名の修正（IDは同じ）。v1 で同音の別字（博之）で登録されていた人を浩之に直す
    r = next(x for x in v2 if x["参加者ID"] == plan["name_fix_id"])
    before = r["氏名"]
    r["氏名"] = before.replace("博之", "浩之")
    r["更新日時"] = rand_time(rng, stamp_start, stamp_end)
    log(r, "氏名修正", "氏名", before, r["氏名"])
    # 新規追加: 提出済で誤りの無い社に3人目の参加者が加わる
    clean_ids = {c["参加者ID"] for c in clean}
    ok_companies = sorted({x["_company_index"] for x in clean if x["参加区分"] == "パートナー"
                           and x["提出状況"] == "提出済"
                           and all(y["参加者ID"] in clean_ids
                                   for y in v2 if y.get("_company_index") == x["_company_index"])})
    ci = rng.choice(ok_companies)
    mate = next(x for x in v2 if x.get("_company_index") == ci)
    comp = names["companies"][ci]
    s, g = names["pool"].take()
    new = {
        "参加者ID": pid(len(v1) + 1), "会社名": mate["会社名"], "部署": rng.choice(PARTNER_DEPTS),
        "役職": "担当", "氏名": f"{s[0]} {g[0]}", "氏名カナ": f"{s[1]} {g[1]}",
        "メールアドレス": names["mails"].make(g[2], s[2], comp["domain"]),
        "参加区分": "パートナー", "名札種別": mapping["パートナー"], "出欠": "出席",
        "提出状況": "提出済", "更新日時": rand_time(rng, stamp_start, stamp_end), "備考": "",
        "_company_index": ci,
    }
    v2.append(new)
    log(new, "新規追加", "（行追加）", "", f"{new['氏名']}（{new['会社名']}）")
    return v2, changes


# ---------------------------------------------------------------------------
# 開催概要
# ---------------------------------------------------------------------------
WEEKDAYS = "月火水木金土日"


def build_event() -> dict:
    """メール差し込み用の開催概要。日程は開催日からの計算で決める。"""
    event_day = dt.date(2027, 3, 5)
    submit = event_day - dt.timedelta(days=45)    # 参加者情報の提出期限
    remind = submit + dt.timedelta(weeks=3)       # 未提出者へのリマインド期限
    fixed = event_day - dt.timedelta(days=21)     # 参加者情報の確定

    def d(x: dt.date) -> dict:
        return {"日付": x.isoformat(), "曜日": WEEKDAYS[x.weekday()],
                "表示": f"{x.year}年{x.month}月{x.day}日（{WEEKDAYS[x.weekday()]}）"}

    return {
        "注記": "すべて架空の値です。実在の会場・団体とは関係ありません。",
        "イベント名": "2027年度 パートナー会",
        "主催": HOST,
        "開催日": d(event_day),
        "時間": {"開始": "15:00", "終了": "18:00", "表示": "15:00〜18:00"},
        "会場": "架空ホテル東京 2F 鳳凰の間",
        "持ち物": ["名刺", "参加者ID（P0001形式）の分かるもの（本メールの画面で可）"],
        "ドレスコード": "ビジネスカジュアル（上着の着用は任意）",
        "問い合わせ先": {
            "部署": f"{HOST} パートナー推進部 パートナー会事務局",
            "メール": "partner-kai@example.co.jp",
            "受付時間": "平日 10:00〜17:00",
        },
        "日程": {
            "参加者情報の提出期限": {**d(submit), "計算式": "開催日 − 45日"},
            "未提出者へのリマインド期限": {**d(remind), "計算式": "参加者情報の提出期限 ＋ 3週間（21日）"},
            "参加者情報の確定": {**d(fixed), "計算式": "開催日 − 21日"},
        },
        "添付ファイル": ["会場地図.pdf", "プログラム.pdf", "参加者情報登録シート.xlsx"],
        "添付ファイルの注記": "ファイル名のみ。中身は作成していない。",
    }


# ---------------------------------------------------------------------------
# 書き出し
# ---------------------------------------------------------------------------
XLSX_WIDTHS = {"参加者ID": 10, "会社名": 46, "部署": 24, "役職": 14, "氏名": 16, "氏名カナ": 20,
               "メールアドレス": 38, "参加区分": 10, "名札種別": 12, "出欠": 8, "提出状況": 10,
               "更新日時": 17, "備考": 22}


def public(rows: list[dict]) -> list[dict]:
    """内部用の項目（_で始まるもの）を除き、列順をそろえる。"""
    return [{c: r[c] for c in COLUMNS} for r in rows]


def write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    """BOM付きUTF-8で書く。Excelでダブルクリックしても文字化けしないため。"""
    try:
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=columns)
            w.writeheader()
            w.writerows(rows)
    except OSError as exc:
        raise GenerateError(f"CSVを書き出せません: {path}（{exc}）") from exc


def write_xlsx(path: Path, rows: list[dict]) -> None:
    """CSVと同じ内容のExcelを書く。見出し固定・列幅調整・フィルター付き。"""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
    except ImportError as exc:
        raise GenerateError("openpyxl が見つかりません。`pip install --user openpyxl` で導入してください") from exc
    wb = Workbook()
    ws = wb.active
    ws.title = "名簿"
    ws.append(COLUMNS)
    for r in rows:
        ws.append([r[c] for c in COLUMNS])
    head_fill = PatternFill("solid", fgColor="1E40AF")
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for i, col in enumerate(COLUMNS, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = XLSX_WIDTHS[col]
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for row in ws.iter_rows(min_row=2):  # IDや日時が数値・日付に化けないよう文字列書式にする
        for cell in row:
            cell.number_format = "@"
    try:
        wb.save(path)
    except OSError as exc:
        raise GenerateError(f"Excelを書き出せません: {path}（{exc}）。Excelで開いたままなら閉じてください") from exc


def write_json(path: Path, obj: dict) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")
    except OSError as exc:
        raise GenerateError(f"JSONを書き出せません: {path}（{exc}）") from exc


def load_spec() -> dict:
    try:
        with open(SPEC_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError as exc:
        raise GenerateError(f"名札の寸法仕様が見つかりません: {SPEC_PATH}") from exc
    except json.JSONDecodeError as exc:
        raise GenerateError(f"名札の寸法仕様のJSONが壊れています: {SPEC_PATH}（{exc}）") from exc


# ---------------------------------------------------------------------------
# 本体
# ---------------------------------------------------------------------------
def main() -> int:
    rng = random.Random(SEED)
    spec = load_spec()
    mapping = {k: v for k, v in spec["type_mapping"].items() if k != "説明"}

    people, meta = build_roster(rng, mapping)
    by_id = {p["参加者ID"]: p for p in people}
    partners = [p for p in people if p["参加区分"] == "パートナー"]
    companies = meta["companies"]

    # 旧字の3名（名札見本に必ず載せる）: パートナー2名・社員1名の姓を差し替える
    old_chars = [("髙", "高", "「高」の異体字。IBM拡張文字でJIS第1・第2水準外"),
                 ("﨑", "崎", "「崎」の異体字。IBM拡張文字でJIS第1・第2水準外"),
                 ("邊", "辺", "「辺」の旧字。JIS第2水準")]
    surname_for = {"髙": ("髙橋", "タカハシ", "takahashi"), "﨑": ("山﨑", "ヤマザキ", "yamazaki"),
                   "邊": ("渡邊", "ワタナベ", "watanabe")}
    long_idx = next(i for i, c in enumerate(companies) if c["name"] == LONGEST_COMPANY[0])
    targets = {
        "髙": partners[2 * 5],          # 6社目の1人目
        "﨑": partners[2 * 30 + 1],      # 31社目の2人目
        "邊": next(p for p in people if p["参加区分"] == "社員"),
    }
    for alt, p in targets.items():
        s = surname_for[alt]
        given = p["氏名"].split(" ")[1]
        given_kana = p["氏名カナ"].split(" ")[1]
        p["氏名"], p["氏名カナ"] = f"{s[0]} {given}", f"{s[1]} {given_kana}"
        domain = p["メールアドレス"].split("@")[1]
        p["メールアドレス"] = f"{p['_given'][2]}.{s[2]}@{domain}"

    # 氏名修正デモの1名（v1では「博之」、v2で「浩之」に直る）
    used_names = {p["氏名"] for p in people}
    fix = next(p for p in partners[2 * 40:] if p["_company_index"] != long_idx
               and f"{p['氏名'].split(' ')[0]} 博之" not in used_names)
    fix["氏名"] = f"{fix['氏名'].split(' ')[0]} 博之"
    fix["氏名カナ"] = f"{fix['氏名カナ'].split(' ')[0]} ヒロユキ"
    fix["メールアドレス"] = f"hiroyuki.{fix['_sur'][2]}@{fix['メールアドレス'].split('@')[1]}"

    # 必ず出席にする人: 登壇者・旧字の3名・最長社名の2名（名札見本に載せるため）
    forced = {p["参加者ID"] for p in people if p["参加区分"] == "登壇者"}
    forced |= {p["参加者ID"] for p in targets.values()}
    forced |= {p["参加者ID"] for p in partners if p["_company_index"] == long_idx}
    assign_status(rng, people, forced, companies)
    for p in people:
        p["更新日時"] = rand_time(rng, dt.datetime(2026, 12, 7), dt.datetime(2027, 1, 19))
        p["備考"] = rng.choices(*NORMAL_NOTES)[0]

    # 誤りの注入（旧字・氏名修正・最長社名の人は他の誤りを入れない）
    plan = {"old_chars": old_chars, "old_char_people": targets, "name_fix_id": fix["参加者ID"]}
    protected = forced | {fix["参加者ID"]}
    dups, issues = inject_errors(rng, people, protected, plan)
    plan["error_ids"] = (plan["error_ids"] - protected) | {p["参加者ID"] for p in targets.values()}
    plan["error_ids"].add(fix["参加者ID"])  # v2で氏名を変える人は他の変更に使わない
    plan["error_ids"] |= forced  # 名札見本に載せる人は v2 でも出欠を変えない
    v1 = people + dups

    # v2（差分デモ）
    pool_ctx = {"companies": companies, "pool": NamePool(random.Random(SEED + 1)), "mails": MailBook()}
    pool_ctx["pool"].used = {p["氏名"].replace(" ", "").strip("　") for p in v1}
    pool_ctx["mails"].used = {p["メールアドレス"] for p in v1}
    v2, changes = make_v2(rng, v1, plan, pool_ctx, mapping)

    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        BADGE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise GenerateError(f"出力フォルダを作れません: {exc}") from exc

    write_csv(DATA_DIR / "roster_v1.csv", public(v1), COLUMNS)
    write_csv(DATA_DIR / "roster_v2.csv", public(v2), COLUMNS)
    write_xlsx(DATA_DIR / "roster_v1.xlsx", public(v1))
    write_xlsx(DATA_DIR / "roster_v2.xlsx", public(v2))
    issues.sort(key=lambda r: r["参加者ID"])
    write_csv(DATA_DIR / "expected_issues.csv", issues, ["参加者ID", "誤りの種類", "内容", "正しい値"])
    write_csv(DATA_DIR / "changes_v1_to_v2.csv", changes, ["参加者ID", "変更種別", "項目", "変更前", "変更後"])
    write_json(DATA_DIR / "event.json", build_event())
    print(f"[完了] 名簿 v1 {len(v1)}行 / v2 {len(v2)}行、誤り {len(issues)}件、差分 {len(changes)}件")

    # 名札PDF（見本と、v1出席者分）
    import badge_render
    sample_ids = (
        # パートナー用: 通常・最長社名・旧字（髙・﨑）
        [next(p for p in partners if p["_company_index"] == 0)["参加者ID"]]
        + [p["参加者ID"] for p in partners if p["_company_index"] == long_idx][:1]
        + [targets["髙"]["参加者ID"], targets["﨑"]["参加者ID"]]
        # 社員用: 通常社員・部長2名（役職表示）・旧字（邊）
        + [targets["邊"]["参加者ID"]]
        + [next(p for p in people if p["参加区分"] == "社員" and p is not targets["邊"])["参加者ID"]]
        + [p["参加者ID"] for p in people if p["参加区分"] == "部長"][:2]
        # 登壇者席用: 社外2・社内3
        + [p["参加者ID"] for p in people if p["参加区分"] == "登壇者"]
    )
    rc = 0
    rc |= badge_render.main(["--roster", str(DATA_DIR / "roster_v1.csv"),
                             "--out", str(BADGE_DIR / "badge_sample.pdf"), "--ids", ",".join(sample_ids)])
    rc |= badge_render.main(["--roster", str(DATA_DIR / "roster_v1.csv"),
                             "--out", str(BADGE_DIR / "badge_roster_v1.pdf"), "--status", "出席"])
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GenerateError as exc:
        print(f"[エラー] {exc}", file=sys.stderr)
        sys.exit(1)
