# Cloudflare のプレビュー環境

Workers Paid のアカウントで、`https://aiandamd2026build.<workers-subdomain>.workers.dev` にデプロイします。Worker が全パスで Basic 認証を行い、ユーザー名は `preview` です。認証後は1つの Durable Object が 1 GiB の `basic` コンテナへ HTTP と WebSocket を中継します。コンテナは Durable Object が非アクティブになってから5分で停止します。

## デプロイ

リポジトリのルートで実行します。Docker を起動し、`CLOUDFLARE_ACCOUNT_ID` に対象アカウントの ID を設定します。`CF_SECRETS_FILE` は `PREVIEW_PASSWORD` と `AIAND_API_KEY` を含む、リポジトリ外のアクセスを制限した JSON ファイルのパスです。`AIAND_API_KEY` は `https://api.aiand.com/v1` の `moonshotai/kimi-k3.1-pro`（推論レベル `low`）に使います。

```bash
npx --yes wrangler@4.169.1 deploy --config deploy/cloudflare/wrangler.json --dry-run
npx --yes wrangler@4.169.1 deploy --config deploy/cloudflare/wrangler.json --secrets-file "$CF_SECRETS_FILE"
```

既に Cloudflare Registry にアップロード済みのイメージを使う場合は、設定をリポジトリ外へコピーし、`main` を Worker ファイルの絶対パスに、`containers[0].images.base` を `{"image":"registry.cloudflare.com/<account>/<repository>@sha256:<digest>"}` に置き換えます。その設定を `--config` に渡します。更新したイメージとコンテナの環境変数は次回のコンテナ起動時に使われます。

## デプロイ後の確認

認証情報なしで `/`、`/_stcore/health`、`/_stcore/stream` を開き、`401` を確認します。ログイン後は初回起動を待ち、画面の表示と `/_stcore/stream` の WebSocket 応答 `101`、提供データの読み込み、ZIP のダウンロードを確認します。Streamlit の CORS と XSRF 保護は有効です。

Cloudflare の Durable Object スケジューリングでは `images.base` でイメージを宣言し、インスタンス型を `ctx.container.start()` で指定します。WebSocket の `101` 応答はそのまま返します。 [Cloudflare Containers の開始手順](https://developers.cloudflare.com/containers/get-started/)・[WebSocket の公式例](https://developers.cloudflare.com/containers/examples/websocket/)・[Streamlit の設定](https://docs.streamlit.io/develop/concepts/configuration/options)
