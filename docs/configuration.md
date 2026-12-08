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
| `INQUIRY_RESUME_DAYS` | `14` | お問い合わせフォームを送信した会話を復元できる日数（v15。最後のやり取り・担当者の回答から）。お知らせメールのリンクの有効期限、完了したチケットのメールアドレスを消すまでの日数も同じ |
| `INQUIRY_POLL_SEC` | `30` | お客様画面が担当者の回答を確認する基準の間隔（秒、最小 5）。担当者の回答が届いてから 10 分間は 10 秒（基準が 10 秒未満なら基準）、最後の動き（送信・回答）から 10 分以上は 2 倍・60 分以上は 4 倍（上限 300 秒、基準が 300 秒を超えるなら基準）。細かい値は `js/app.js` の `FAST_SEC` / `FAST_MS` / `MAX_SEC` |
| `MAX_INQUIRIES_PER_SESSION` | `3` | 1 つの会話から送信できるお問い合わせの件数 |
| `LLM_DAILY_LIMIT` | `2000` | AI 回答の 1 日あたり上限（全体）。`0` で無制限 |
| `CHAT_RATE_PER_MIN` | `10` | AI 呼び出しの IP ごと 1 分あたり上限 |
| `TURN_RATE_PER_MIN` | `40` | 1 ターン全体（ルール回答含む）の IP ごと 1 分あたり上限 |
| `LLM_MAX_CONCURRENCY` | `16` | 同時に実行する AI 呼び出し（特にストリーミング）の上限。超えると「混み合っています」としてルールの回答を返す |
| `KB_PROMPT_MAX_FAQS` | `300` | system プロンプトに入れる FAQ の上限件数（肥大化・費用の増加を防ぐ） |
| `KB_PROMPT_MAX_PRODUCTS` | `120` | system プロンプトに入れる商品の上限件数 |
| `KB_PROMPT_MAX_PAGES` | `12` | system プロンプトに入れる店舗情報ページの上限件数 |
| `KB_PROMPT_PAGE_CHARS` | `3500` | 店舗情報ページ 1 件あたりの上限文字数 |
| `LLM_PRICES_JSON` | （なし） | AI の単価（米ドル / 100 万トークン）の上書き・追加。JSON で `{"モデル ID": {"input": 0.1, "output": 0.5, "cache_write": 0.125, "cache_read": 0.01}}`。4 項目すべて必要。価格改定時や、中継サーバーの独自モデル名を使うときに設定する。既定の単価は `backend/llm_usage.py` の `PRICES` |
| `SMTP_HOST` | （なし） | 有人対応の管理者メール通知に使う SMTP サーバー（例：`smtp.gmail.com`）。未設定なら通知しない（v13） |
| `SMTP_PORT` | `587` | `587` = STARTTLS / `465` = SSL。阿里雲の ECS は 25 番を使えない |
| `SMTP_USER` | （なし） | SMTP のアカウント（例：`notify@会社のドメイン`）。空なら認証しない（Google の SMTP リレーを IP で許可した場合） |
| `SMTP_PASSWORD` | （なし） | SMTP のパスワード。Google Workspace ではアプリ パスワード（16 文字）。画面には表示しない |
| `NOTIFY_EMAIL_FROM` | `SMTP_USER` | 通知メールの送信元アドレス |
| `NOTIFY_EMAIL_TO` | （なし） | 通知先の初期値（カンマ・空白区切り）。管理画面の「メール通知」タブで保存すると画面の値が優先 |
| `PUBLIC_BASE_URL` | （なし） | 通知メールに入れるリンクの URL（例：`https://support.example.com`）。未設定なら管理者への通知はリンクなし（受付番号のみ）、お客様への回答のお知らせ（v15）は送らない |
| `NOTIFY_INTERVAL_MINUTES` | `30` | 同じ会話からの管理者への通知、同じチケットへのお客様へのお知らせ（v15）は、この分数のあいだ 1 通だけ送る |
| `NOTIFY_DAILY_LIMIT` | `100` | 管理者への通知（お問い合わせの受付）の 1 日あたり上限。`0` で無制限 |
| `RAKUTEN_SERVICE_SECRET` | （なし） | 楽天 RMS の serviceSecret（v17、楽天問い合わせタブ）。次の 2 つと合わせて設定すると楽天 API を使う。未設定なら開発環境ではデモの問い合わせ、本番では「未設定」 |
| `RAKUTEN_LICENSE_KEY` | （なし） | 楽天 RMS の licenseKey。問い合わせ管理 API のキーは **90 日で期限切れ**になるため、RMS で再発行して設定し直し、再起動する |
| `RAKUTEN_SHOP_ID` | （なし） | 楽天の店舗 ID（回答の送信に使う） |
| `RAKUTEN_SYNC_MINUTES` | `5` | 楽天 API を使うときの自動取得の間隔（分） |
| `RAKUTEN_SYNC_DAYS` | `30` | 1 回の取得で読む日数（問い合わせ日が直近この日数のもの。1〜365） |
| `RAKUTEN_RMESSE_URL` | （なし） | 問い合わせ画面の「R-Messe で開く」リンク先（https のみ） |
| `AMAZON_IMAP_HOST` | （なし） | Amazon の購入者メッセージ（v18、Amazon 問い合わせタブ）を受け取るメールボックスの IMAP サーバー（例：`imap.gmail.com`）。次の 3 つと `SMTP_HOST` を合わせて設定するとメールで動く。未設定なら開発環境ではデモのメッセージ、本番では「未設定」 |
| `AMAZON_IMAP_PORT` | `993` | IMAP のポート（SSL） |
| `AMAZON_IMAP_USER` | （なし） | IMAP のアカウント（例：`amazon@会社のドメイン`）。Amazon 専用のメールボックスを推奨 |
| `AMAZON_IMAP_PASSWORD` | （なし） | IMAP のパスワード。Google Workspace ではアプリ パスワード。画面には表示しない |
| `AMAZON_IMAP_FOLDER` | `INBOX` | 読むフォルダ。読み取り専用で開き、既読にしない・消さない・移さない |
| `AMAZON_EMAIL_FROM` | `AMAZON_IMAP_USER` | 回答メールの差出人。**セラーセントラルに登録したアドレス**でないと Amazon に届かない。送信は v13 の `SMTP_HOST` / `SMTP_USER` / `SMTP_PASSWORD` を使う（SMTP のアカウントがこのアドレスで送れること） |
| `AMAZON_RELAY_DOMAINS` | `marketplace.amazon.co.jp` | 購入者の中継アドレスのドメイン（カンマ区切り）。このドメインからのメールだけを取り込み、このドメインにだけ回答を送る |
| `AMAZON_SYNC_MINUTES` | `5` | メールで動くときの自動取得の間隔（分） |
| `AMAZON_SYNC_DAYS` | `30` | 1 回の取得で読む日数（1〜365） |
| `AMAZON_SELLER_CENTRAL_URL` | `https://sellercentral.amazon.co.jp/messaging/inbox` | 「セラーセントラルで開く」のリンク先（https のみ） |
| `MEMBER_TOKEN_SECRET` | 開発環境：起動ごとにランダム／本番：なし | v19：EC サイト（EC-CUBE）と共有する会員トークンの署名の鍵（32 文字以上）。第 1 期は EC-CUBE と未接続のため、本番では設定しても会員機能は動かない（全員ゲスト）。`member-requirements.md` |
| `MEMBER_SESSION_MINUTES` | `30` | v19：会員の注文照会が使える時間（最後の確認・会話からの分） |
| `MEMBER_RECENT_ORDERS` | `5` | v19：会員の「最近のご注文」に並べる件数（1〜20） |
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

## 有人対応の管理者メール通知

有人対応になったとき管理者にメールで知らせるには、`SMTP_HOST` などを設定して再起動し、管理画面の「メール通知」タブでテストメールを送ってから通知先を保存します。Google Workspace のアプリ パスワード・SMTP リレーを使う具体的な手順と、うまくいかないときの確認事項は [mail-notification.md](mail-notification.md) を参照してください。

## ローカル用 .env の例

```
ADMIN_PASSWORD=my-local-password
RETENTION_DAYS=30
LLM_DAILY_LIMIT=200
```
