# 設定

設定はすべて環境変数で行います。

| 環境 | 設定場所 |
|---|---|
| ローカル（Windows） | `backend/.env`（任意。なければ既定値で動作） |
| サーバー | `/etc/ai-support.env`（`deploy/setup.sh` が `deploy/ai-support.env.example` から作成。権限 600） |

すでに設定されている環境変数は、`backend/.env` の値より優先されます。変更後はサーバーの再起動が必要です。

## 環境変数一覧

| 変数 | 既定値 | 説明 |
|---|---|---|
| `APP_ENV` | `development` | `production` にすると、API ドキュメント画面を非公開にし、API キーを DB に保存しない（起動時に DB 内のキーを削除） |
| `ANTHROPIC_API_KEY` | （なし） | Claude API キー。設定すると管理画面からは変更できなくなる。本番では必須 |
| `ANTHROPIC_BASE_URL` | （なし＝公式） | プロキシ・中継サーバーを使う場合の API エンドポイント |
| `ADMIN_USER` | `admin` | 管理画面のユーザー名 |
| `ADMIN_PASSWORD` | （自動生成） | 管理画面のパスワード。未設定の場合は `backend/data/admin_password.txt` に生成。変更すると既存のログインは無効になる |
| `SECRET_KEY` | （自動生成） | ログイン Cookie の署名鍵。未設定の場合は `backend/data/secret_key` に生成 |
| `RETENTION_DAYS` | `90` | 会話ログの保存日数。`0` で削除しない（注文データは対象外） |
| `SEED_DEMO_ORDERS` | 開発 `1` / 本番 `0` | `1` のとき、注文が 1 件も無い DB にデモ用の注文（100001〜100004）を起動時に 1 回だけ投入する |
| `EMBED_ALLOWED_ORIGINS` | （なし） | お客様画面をチャットウィジェット（`js/widget.js`）として埋め込んでよい EC サイトのオリジン。空白・カンマ区切り（例：`https://iimono.co.jp https://www.iimono.co.jp`）。未設定なら自サイト内だけ。詳細は `widget.md` |
| `SESSION_RESUME_MINUTES` | `30` | 再読み込み・ページ移動後に会話を復元できる時間（最後のやり取りからの分数）。`0` で復元しない |
| `LLM_DAILY_LIMIT` | `2000` | AI 回答の 1 日あたり上限（全体）。`0` で無制限 |
| `CHAT_RATE_PER_MIN` | `10` | AI 呼び出しの IP ごと 1 分あたり上限 |
| `TURN_RATE_PER_MIN` | `40` | 1 ターン全体（ルール回答含む）の IP ごと 1 分あたり上限 |
| `OSS_BUCKET` | （なし） | `deploy/backup.sh` が使用。設定するとバックアップを OSS にもアップロード（例：`oss://bucket/ai-support-backup`） |

## AI モデルの設定

| 項目 | 値 | 変更場所 |
|---|---|---|
| モデル | `claude-haiku-5-5` | `backend/agent.py` の `MODEL` / `MODEL_SIMPLE`（`main.py` は `agent.MODEL` を参照） |
| effort | `low`（サポート用途のため速度・コスト優先） | `agent.py` の呼び出し |
| 最大出力トークン | 1,024 | `agent.py` の `max_tokens` |
| 送信する会話履歴 | 直近 10 件（サーバーが会話 ID 単位で保持） | `main.py` の `_load_history` |
| 回答経路 | ツール無し。ナレッジベース全体を system プロンプトに同梱（`build_system_prompt`） | `agent.py` |

API キーの優先順位：環境変数 `ANTHROPIC_API_KEY` → DB（開発環境で管理画面から保存したもの）。

## ローカル用 .env の例

```
ADMIN_PASSWORD=my-local-password
RETENTION_DAYS=30
LLM_DAILY_LIMIT=200
```
