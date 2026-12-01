# AIandAMD2026Build — AMD × ai& Build Day

CTCのパートナー会事務局向けのStreamlitアプリです。日本語の参加者名簿と開催概要を取り込み、公開 ai& API の Kimi K3.1 Pro で4種類のメール文面を生成します。名札・席札の印刷台紙と、名簿変更に伴う再印刷・失効の一覧も作成します。

## すぐに動かす

### 仮想環境

Python 3.11.17 で動作を確認しました。

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

`requirements.txt` は、アプリが直接依存するトップレベルを実バージョンで固定しています（streamlit 1.67.0、openai 3.61.0、pydantic 2.14.4、reportlab 5.1.0、jinja2 3.1.6、python-dotenv 1.2.4、pandas 3.1.2、pytest 9.2.0）。

### 環境変数

```bash
cp .env.example .env
```

`.env.example` の既定値は次のとおりです。`AIAND_API_KEY` は空のままコミットし、実行時にだけ設定します。

| 変数 | 値 |
| --- | --- |
| `AIAND_BASE_URL` | `https://api.aiand.com/v1` |
| `AIAND_API_KEY` | 空（実行時に設定） |
| `AIAND_MODEL` | `moonshotai/kimi-k3.1-pro` |
| `AIAND_REASONING_EFFORT` | `low` |

開催日時と基準日時は Asia/Tokyo で扱います。

### 既存の ai& ログインを再利用する場合

`aiand key export --for https://api.aiand.com` の出力を、環境変数へ直接代入します。出力を画面・ターミナル・ファイル・ログに出さないでください。

```bash
export AIAND_API_KEY="$(aiand key export --for https://api.aiand.com)"
```

- `--for https://api.aiand.com` で、発行元がこの API と一致することを確認できます。
- コマンド置換の結果を `echo`、`tee`、リダイレクト、クリップボード、スクリーンショットへ渡さないでください。
- 作業後は `unset AIAND_API_KEY` で消します。`.env` は `.gitignore` 済みです。実キーはコミットしません。
- ai& CLI の詳細は [公式 CLI ガイド](https://docs.aiand.com/cli/) を参照してください。

### 起動

```bash
source .venv/bin/activate
python -m streamlit run app.py --server.address 127.0.0.1
```

`http://127.0.0.1:8501` を開き、「提供v1を読み込む」から始めます。同じLANの端末から使う場合は、`--server.address` に起動する端末のLAN側IPを指定し、そのIPのポート8501を開きます。

### 名札用フォント（BIZ UDゴシック v1.051）

名札PDFは BIZ UDゴシックを優先します。モリサワ提供の v1.051 公式配布から取得し、次の2ファイルを `~/.local/share/fonts/` に置きます。

- [BIZ UDゴシック v1.051（公式配布）](https://github.com/googlefonts/morisawa-biz-ud-gothic/releases/tag/v1.051)
- [Google Fonts の書体ページ](https://fonts.google.com/specimen/BIZ+UDGothic)

```text
~/.local/share/fonts/BIZUDGothic-Regular.ttf
~/.local/share/fonts/BIZUDGothic-Bold.ttf
```

フォントは描画時に各パスから読み込みます。利用できるフォントが無い場合、アプリは同じ寸法のHTML（`badges_current.html` / `badges_changed.html`）へ切り替えます。HTMLはブラウザ印刷で倍率100%・余白なしを選んでください。

## 入力データと原本

- [PLAN.md](PLAN.md): 実装範囲、240分の工程、入力仕様、受入条件、コーディングエージェントへの開始指示。
- [元のチーム課題（Word）](CTC_team_challenge_20261126.docx): 主催者から共有された課題シートの原本。内容は変更していません。
- [提供ダミーデータのREADME](demo/provided/README.md): 名簿、開催概要、名札仕様、正解表、生成・検証スクリプトの説明。提供された内容をそのまま保存しています。
- [ダミーデータ原本ZIP](source_materials/dummy_data_original.zip): 添付されたZIPの原本。展開済みファイルは `demo/provided/` にあります。

### 原本情報

- 元のファイル名: 伊藤忠テクノソリューションズ-課題シート_CTC小寺記入済み_20261126 (1).docx
- 共有元: https://drive.google.com/file/d/1uO0hBkgSXNLq03WWROMgi2JkzOJPgplj
- サイズ: 8,330,885 bytes
- SHA-256: `567df904ee72eca28e1f362d25a5b3ec8cf302fe8f07d2e94c7e5591cfe6d2f5`

### ダミーデータZIP

- 元のファイル名: ダミーデータ.zip
- サイズ: 249,646 bytes
- SHA-256: `cc0152aee216e72156bd8c8c0013246cb8f85115b08bad309776b03d069a53fd`
- `demo/provided/` の15ファイルは、原本ZIP内の対応ファイルと内容が一致しています。

### ダミーの内容

名簿は v1 が202行（基礎200名＋別IDの重複2組）、v2 が203行です。v1→v2 の業務差分は7件で、名札は追加4枚・取消2枚・氏名修正による再印刷0枚を受入条件にしています。`expected_issues.csv` と `changes_v1_to_v2.csv` は評価用の正解表であり、アプリの検出結果を作る入力には使いません。

提供ファイルを入力の原本として保持してください。`generate_dummy.py` は `data/` と名札PDFを上書きするため、再生成が必要な場合は作業用コピーで実行します。

### 作業の再開

出力ZIPの `snapshot.json` を展開するか、サイドバーの「再開用入力スナップショット」を保存しておきます。次のセッションでJSONを選択し、「スナップショットを復元」を押すと、確定版と文面を使って変更を比較できます。

## 使い方（デモ・AppTestの基本操作）

画面でも AppTest でも、次の順序で確認します。

1. 「提供v1を読み込む」で v1 の202行を読み込む。
2. 基準日を `2027-02-04` にする。
3. 「一括生成 / 変更を確定」で、区分別のメール下書きと名札を生成する。
4. 「提供v2に差し替える」で v2 の203行に切り替える。
5. 再度「一括生成 / 変更を確定」で、業務変更7件・名札新規4・失効2を確認する。
6. 「確定版ZIPをダウンロード」で、下書きCSV・名札PDF（またはHTML）・失効一覧・snapshot・manifestを取得する。
7. 名簿の「実参加」を明示し、基準日をイベント後（2027-03-06以降）にして確定し、御礼の下書きを表示する。実参加は提供原簿に無い補助fixtureであることを明示する。

3分の実演手順は [DEMO.md](DEMO.md) を参照してください。

## テストと確認済み範囲

```bash
source .venv/bin/activate
python -m pytest -q
```

自動テスト136件で、提供名簿の取込、宛先、実参加と御礼の判定、名札差分、役職変更の差分検出、台紙描画とHTML代替、旧snapshotの復元互換、モデル応答の検証と再試行上限を確認しました。

2026-12-01 に Streamlit の操作経路を使って公開 ai& API で実測しました。基準日は 2027-02-04 です。

| 操作 | 所要時間 | Kimi 呼び出し | 結果 |
| --- | ---: | ---: | --- |
| v1 一括生成 | 38.401秒 | 4回 | 202行、下書き219件、名札151枚・A4 39ページ |
| v2 差分更新 | 0.319秒 | 0回 | 203行、業務変更7件、名札の追加4枚・失効2枚、差分PDF1ページ |

生成ボタンを押してからZIPが準備されるまでを測りました。この環境の `outputs/` に出力例、計測値、公開 API のリクエスト記録を保存しています。生成PDFでは3種の台紙と異体字を確認しました。実機印刷と推論GPU種別は未確認です。

### 台紙（名札）の印刷詳細

| 項目 | v1 | v2 | 差分 |
| --- | ---: | ---: | ---: |
| 名札枚数 | 151枚 | 153枚 | 新規4枚・失効2枚 |
| ページ数 | 39ページ | 40ページ | 1ページ |
| 台紙種別 | パートナー用・社員用・登壇者席用 | 同左 | 同左 |

フォントがない環境では、同じ寸法のHTML（`badges_current.html` / `badges_changed.html`）に切り替わります。ブラウザ印刷では倍率100%・余白なしを選び、A4縦に出力してください。

### 印刷確認

- [x] 3種類の台紙（パートナー用・社員用・登壇者席用）を確認
- [x] 異体字（髙橋・嵜山・德永など）の表示と欠落なしを確認
- [x] 長い社名・氏名の縮小・2行折り返しを確認
- [x] A4縦2×2、区画105×148.5mm、折り目74.25mm、上面180度回転、安全余白5mm
- [ ] 実機プリンターで100%印刷、折り位置の一致確認 → **未実施**
- [ ] 別端末ブラウザからのHTML印刷確認 → **未実施**

未実施の項目は、試行導入時に利用予定のPCとプリンターで検証する。

## 次回イベント試行計画

次回1開催の試行に向けた準備項目です。事務局責任者の承認を得てから進めます。

### 試行開始条件

1. 事務局担当者が文面・提供台紙仕様を確認し、宛先と敬称の正しさを承認する。
2. 利用予定のPCでアプリを起動し、同じダミーで下書きCSV・台紙PDF（またはHTML）を出力・再開できる。
3. 実寸印刷をプリンターで行い、倍率100%・折り線と切り取り線の位置を確認する。
4. 1回のイベントにかかる API 費用とデータの扱いを合意する。

### 残課題

| 項目 | 担当 | 確認方法 |
| --- | --- | --- |
| 実機プリンター印刷（100%・折り位置） | E | 利用予定プリンターで実刷り |
| 別端末ブラウザからのHTML印刷 | E | 別PCのブラウザで印刷プレビュー |
| 実名簿をモデルに渡さない範囲の確認 | 事務局 | 入力項目とプロンプトの照合 |
| 保存先・参照範囲・保持期間 | 事務局 | 運用ルールの文書化 |
| 複数担当者の役割 | 事務局 | 試行前の役割確認 |
| プリンター機種ごとの倍率ずれ | E | 複数機種で確認（可能なら） |

## 主なファイル

- `app.py`: Streamlit 画面。入力、基準日、一括生成、差分確定、ZIP。
- `llm.py`: 公開 ai& API（OpenAI 互換）の呼び出しと構造化出力。
- `import_adapter.py` / `rules.py` / `schemas.py`: 取込、宛先・差分・名札判定、型。
- `render.py` / `templates/`: 名札PDFとHTML代替。
- `exports.py`: CSV・ZIP・snapshot・manifest。
- `demo/provided/`: 提供原本（変更禁止）。`demo/supplemental/`: 補助fixture。
- `tests/`: 136件の単体・統合テスト（受入・台紙・メール・モデル・画面）。

チーム内の共有資料として扱い、実データ・APIキーはコミットしないでください。
