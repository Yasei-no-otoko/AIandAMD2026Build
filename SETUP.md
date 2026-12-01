# ai& CLI と OpenCode のセットアップ

2026-12-01 に macOS（Apple Silicon）向けの公式手順と配布情報を確認した。

## インストール

- ai& CLI の公式 npm パッケージは `@aiand/cli`。コマンドは `aiand` で、Node.js 22 以上が必要。この環境の Node.js 24.1.0 で `npm install -g @aiand/cli@0.8.0` を使用した。[ai& CLI 公式ガイド](https://docs.aiand.com/cli/)
- ai& の OpenCode 連携ガイドで案内されている `opencode-ai` は OpenCode 1 系の npm パッケージ。OpenCode 2 系の公式 npm パッケージは `@opencode/cli` で、コマンドは引き続き `opencode`。Homebrew の `opencode` フォーミュラでも 2.4.3 が配布されている。[ai& の連携ガイド](https://docs.aiand.com/integrations/opencode/) · [OpenCode 公式ガイド](https://opencode.ai/docs/) · [Homebrew フォーミュラ](https://formulae.brew.sh/formula/opencode)
- OpenCode 2 は既存の `opencode.json` でサポートされる 1 系の設定を読み込む。プラグイン API とサーバー API には変更がある。[OpenCode 2 への移行ガイド](https://opencode.ai/docs/migrate-v1/)
- この Mac では `brew upgrade opencode` で 0.3.58 から 2.4.3 に更新した。旧ログとキャッシュは `~/.local/share/opencode/log.v0.3.58` と `~/.cache/opencode.v0.3.58` に退避した。共有サービスの起動に必要な `~/.local/state/opencode` はディレクトリ自体の所有者を現在のユーザーに修正した。[OpenCode CLI の共有サービス](https://opencode.ai/docs/cli/#background-service)

## ai& に接続

このフォルダで `aiand code` を実行し、ブラウザで ai& にログインして CLI の接続を承認する。初回承認で選択した組織に対する CLI 用 API キーが発行され、ai& CLI が OpenCode の設定と起動を行う。インターフェースを開かずに設定する場合は `aiand login` の後に `aiand opencode on` を実行する。[ai& CLI 公式ガイド](https://docs.aiand.com/cli/)

## 検証結果

- `aiand --version` で 0.8.0、`opencode --version` で 2.4.3 を確認した。`aiand whoami` は認証済み、`aiand opencode status` は `on` を返した。
- `opencode models` は共有サービス経由で `aiand/` のモデルを14件読み込んだ。2.4.3 の `models` にプロバイダー名を位置引数で渡すとエラーになる。
- `aiand code` で OpenCode の画面が開き、既定モデル `aiand/zai-org/glm-5.3` が表示された。
- OpenCode からの推論テストは ai& に到達し、対象組織のクレジット不足で拒否された。モデル応答の確認には組織のクレジットが必要。[ai& のクレジット仕様](https://docs.aiand.com/billing/credits/)

## PLAN.md 実装時の SDK 確認

2026-12-01 に作業環境と公式資料を照合した。

- OpenCode 2.4.3 では `opencode run -m 'aiand/moonshotai/kimi-k3.1-pro#low'` でモデルと推論量を指定できる。この環境のモデル一覧に `low`、`high`、`max` が表示された。[OpenCode モデル設定](https://opencode.ai/docs/models/#variants)
- OpenAI Python SDK 3.61.0 の HTTP クライアントは従来の `httpx` から `httpx2` に変わっている。`AsyncOpenAI` の `base_url`、`max_retries=0`、Chat Completions の `max_completion_tokens`、`reasoning_effort`、`response_format` は利用できる。[OpenAI Python SDK 3.61.0](https://pypi.org/project/openai/3.61.0/) · [ai& Chat Completions](https://docs.aiand.com/api/chat-completions/)
- ai& CLI 0.8.0 ではキーの標準出力への受け渡しは `aiand key export` を使う。既存のログインキーを使う場合、`--for https://api.aiand.com` で発行元との一致を確認できる。組織の残高は推論を実行せずに確認できる。[ai& CLI](https://docs.aiand.com/cli/) · [ai& 残高 API](https://docs.aiand.com/billing/balance/)

## 文面生成の検証と実行証跡（C担当）

- OpenAI Python SDK 3.61.0 の `httpx2.MockTransport` で、`await ...with_raw_response.create(...)` は `LegacyAPIResponse` を返し、同期メソッド `raw.parse()` の結果と `raw.headers` から証跡を得られることを確認した。生成結果は `finish_reason="stop"` で終了し、拒否やツール呼び出しがなく、JSONとスキーマの検証を通過した場合にキャッシュする。
- `llm.py` が公開 ai& API 向けに作成するSDKクライアントでは、非ストリーミングの生成に `X-Aiand-Metrics: true` を付ける。成功区分ごとに `response_format`、`request_id`、`usage`、`model`、`inference_ms`、`cost` と `cost_currency` を保持する。欠落や不正な値は省略する。記録対象は検証済みの項目に限る。[ai& Response Headers](https://docs.aiand.com/reference/response-headers/)
- HTTP 400でパラメータの非対応が明示された場合に、応答形式やトークン上限の引数を切り替える。切替結果は同じ一括生成内で共有する。一時障害・タイムアウト・不正JSONの再試行は全区分で合計1回まで。互換性のための切替はこの再試行枠と別に数える。SDKの自動再試行は無効にし、並行2件、リクエスト70秒、一括170秒を上限として設定する。
- `inference_ms` は推論先が報告する処理時間で、`GenerationResult.elapsed_seconds` はアプリが文面生成に要した経過時間。ZIP準備までの時間は生成ボタンの押下から計る。請求総額は実行時に得たリクエストIDをai&の請求ログに照合する。
- 現行の画面とZIPでは既存の `request_id` と `usage` を保持する。Aが出力を統合する際は `GenerationResult.response_metadata[audience]` から追加項目を取得できる。

2026-12-01にCの作業ブランチで、提供CSVをStreamlitの `AppTest` から読み込んで計測した。基準日2027-02-04のv1は、公開ai& APIのKimi K3.1 Proを4回呼び出して16文面を生成し、ZIP準備まで36.68秒だった。請求ログで照合したこの4件の合計は6.1296円。v2への差し替えは4区分のキャッシュを利用し、追加推論0回、0.31秒で完了した。
