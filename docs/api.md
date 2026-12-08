# API リファレンス

- ベース URL：ローカル `http://localhost:8000`、本番 `https://<ドメイン>`
- リクエスト・レスポンスは JSON
- エラー時は `{"detail": "エラーメッセージ（日本語）"}` を返します
- 開発環境では http://localhost:8000/docs で API ドキュメント画面を利用できます（本番では非公開）

## 公開 API（お客様画面用）

| メソッド | パス | 説明 | 制限 |
|---|---|---|---|
| GET | `/api/status` | 稼働状況・AI モデルの接続有無・店名 | IP ごと 1 分 60 回 |
| POST | `/api/sessions` | 会話を作成（v19：会員トークンを付けると会員の会話） | IP ごと 1 分 20 回 |
| POST | `/api/sessions/{id}/member` | 会話を開き直すときに、EC サイトのログイン状態が会話の会員と同じか確かめる（v19） | IP ごと 1 分 30 回 |
| POST | `/api/sessions/{id}/turn` | お客様の 1 メッセージを処理し返信を返す | IP ごと 1 分 40 回（AI 呼び出し時はさらに 1 分 10 回・1 日 2,000 回） |
| POST | `/api/sessions/{id}/turn/stream` | 上記のストリーミング版（SSE） | 同上 |
| POST | `/api/sessions/{id}/feedback` | 回答への評価を記録 | IP ごと 1 分 60 回 |
| GET | `/api/sessions/{id}/history` | 会話の復元用に、表示する内容を返す | IP ごと 1 分 30 回 |
| POST | `/api/sessions/{id}/inquiry` | お問い合わせフォームの送信（v15）。ここでチケットを作る | IP ごと 1 分 5 回・1 時間 20 回 |
| GET | `/api/sessions/{id}/updates` | 担当者の回答の確認（v15） | IP ごと 1 分 30 回 |
| POST | `/api/resume` | お知らせメールのリンクのトークンを会話 ID に引き換える（v15） | IP ごと 1 分 10 回 |
| POST | `/api/sessions/{id}/end` | 「新しい会話」で問い合わせ中の会話を終える。お知らせのリンクを無効にする（v15） | IP ごと 1 分 20 回 |

> 対話処理はすべてサーバー側で行います。ブラウザは入力テキストを送るだけで、意図判定・業務処理・AI 呼び出し・返信 HTML の生成・ログ/チケットの保存はすべてバックエンドが行います（偽造・保存型 XSS の防止）。

### GET /api/status
```json
{ "online": true, "llm_enabled": true, "model": "claude-haiku-5-5", "shop_name": "いいもの本舗" }
```
- ナレッジベース全体は公開していません（管理 API の `GET /api/admin/knowledge`）。お客様画面が使う店名だけをここで返します

### POST /api/sessions
リクエスト（任意、v19）：`{ "member_token": "<EC サイトが発行した会員トークン>" }`

レスポンス：`{ "id": "20261123-221045-b84834016b74c228", "member": { "label": "たなかさん" } }`
- `member` はトークンが正しいときだけ。トークンが無い・不正・期限切れ・使用済みなら `null`（ゲストとして作る。エラーにはしない）
- `label` はようこそメッセージの呼び方：ニックネーム →「〇〇さん」、無ければ姓 →「〇〇様」、どちらも無ければ「会員様」

### POST /api/sessions/{id}/member（v19）
リクエスト：`{ "member_token": "<トークン>" | null }`（null = EC サイトでログインしていない）
- 会話の会員とログイン状態が同じ（同じ会員・どちらもゲスト）なら `{ "member": {"label": …} | null }`。会員の確認日時を更新する
- 違う（別の会員・ログアウト・ログイン）なら `409`。お客様画面は新しい会話を始める（不一致のときはトークンを使用済みにしない）
- 復元できない会話は `404`
- 会員の注文照会が使えるのは、最後の確認・会話から `MEMBER_SESSION_MINUTES` 分以内

### POST /api/sessions/{id}/turn
お客様のメッセージを 1 件送ると、サーバーがルールエンジン（＋必要時 Claude）で処理し、返信を返します。

リクエスト：
```json
{ "text": "送料はいくらですか？" }
```
- `text` は 1〜1,000 文字

レスポンス：
```json
{
  "reply": "<div class=\"kb-q\">Q：送料はいくらですか？</div>…",  // サーバー生成の HTML
  "quick": ["有人対応"],        // クイック返信（任意）
  "handover": false,            // 有人対応へ転送したか
  "solved": true,               // 解決扱いか（自動判定。AI の回答拒否・文字数の上限で途中までの回答は false）
  "source": "faq",              // rule / faq / llm
  "message_id": 42,             // bot メッセージ ID（評価・フォームの送信に使う）
  "form": null                  // v15：回答の下にお問い合わせフォームを出すとき {"status": "open", "lang": "ja"}
}
```
- 存在しない会話 ID の場合は `404`
- 会話状態（マルチターンの継続・本人確認済み）はサーバーが会話 ID 単位で保持します
- AI がレート制限・1 日の上限・同時実行数の上限で使えないときは、ルールエンジンの回答（公式 FAQ の原文・商品カード等）に理由を注記して返し、`quick` に「有人対応」を加えます
- `form` が付くのは、有人対応（返品・クレーム・健康・返金・お客様の希望・怒り）、注文照会の失敗、ルールで識別できない質問、AI が答えられなかった回答（v15）。チケットはまだ作られず、`POST /inquiry` で作られます
- 有人対応になっても、管理者への通知（v13）はフォームが送信されるまで送りません（v15）

### POST /api/sessions/{id}/turn/stream（SSE）
`/turn` と同じ処理を Server-Sent Events で返します。フロントはまずこちらを使い、失敗時に `/turn` へフォールバックします。

イベント（`data: {…}`）：
- `{"type":"delta","text":"…"}` … AI 回答の本文増分（AI 回答時のみ、逐次）
- `{"type":"done", …}` … 最終結果（`/turn` のレスポンスと同じ形）
- `{"type":"error","message":"…"}`

### POST /api/sessions/{id}/feedback
```json
{ "message_id": 42, "helpful": true }
```
- `message_id` は `/turn` が返した bot メッセージ ID。`helpful` は true/false
- 評価は満足度の集計に使われます。存在しない ID は `404`

### POST /api/sessions/{id}/inquiry（v15）
```json
{ "message_id": 42, "body": "雨の日も配達されますか？", "email": "", "consent": false }
```
- `message_id` は `form` が付いた回答の ID。`body` は 1〜2,000 文字。`email` は任意（書いたら `consent: true` が必要）
- 成功すると `{"ok": true, "reply": "<受付のお知らせ>", "message_id": 43, "inquiry_active": true, "poll_sec": 30, "resume_days": 14}`。受付のお知らせは会話に bot メッセージとして保存されます
- フォームを出していない回答・別の会話のメッセージは `404`、送信済みのフォームは `409`、1 会話 3 件（`MAX_INQUIRIES_PER_SESSION`）を超えると `429`、メールアドレスの形式・同意が無いと `400`
- お客様にメール（受付の確認など）は送りません。管理者への通知（v13）を積みます

### GET /api/sessions/{id}/updates?after={メッセージ ID}（v15）
- `after` より新しい担当者の回答（`role: "agent"`、サーバーが escape 済みの HTML）を返します：`{"messages": [{id, role, content, created_at}], "inquiry_active": true, "poll_sec": 30, "resume_days": 14}`
- 復元できない会話（下記の期限切れ）は `404`

### POST /api/resume（v15）
- `{"token": "…"}` → `{"id": "<会話 ID>"}`。期限切れ・無効なトークンは `404`
- お知らせメールのリンク `/?resume=<トークン>` を開くと、画面の JS がこの POST で会話を開きます（リンクを開いただけ＝GET では何も起きないので、メールのセキュリティ製品の先読みに影響されません）。期限内は何度でも使えます

### GET /api/sessions/{id}/history
再読み込み・EC サイト内のページ移動後に、表示中だった会話を描き直すために使います（チャットウィジェット・#28）。
```json
{ "messages": [
  { "id": 41, "role": "user", "content": "送料はいくらですか？", "created_at": 1795640000.1 },
  { "id": 42, "role": "bot", "content": "<div class=\"kb-q\">…</div>", "created_at": 1795640000.2, "solved": true, "feedback": null }
] }
```
- `content` はお客様の入力なら原文（表示側でエスケープ）、bot ならサーバーが生成した返信 HTML
- 分析データ（意図・処理フローなど）は返さない。直近 60 件まで
- 最後のやり取りから `SESSION_RESUME_MINUTES` 分（既定 30 分）を過ぎた会話・存在しない会話は `404`
- v19：`member`（会員として有効な間だけ `{ "label": … }`、それ以外は `null`）。ようこそメッセージの呼びかけに使う

## 管理 API（要ログイン）

ログインすると `admin_session` Cookie（HttpOnly・SameSite=Strict、有効期限 12 時間）が発行されます。未ログインの場合は `401` を返します。

| メソッド | パス | 説明 |
|---|---|---|
| POST | `/api/admin/login` | ログイン（IP ごと 10 分 5 回まで）。`{"username": "...", "password": "..."}` |
| POST | `/api/admin/logout` | ログアウト |
| GET | `/api/admin/settings` | AI モデル設定（キーはマスク表示）、本日の AI 回答数、保存期間 など |
| PUT | `/api/admin/settings` | 設定の保存。`{"api_key": "...", "base_url": "..."}`（省略した項目は変更しない） |
| DELETE | `/api/admin/settings` | API キーと API エンドポイントの削除 |
| POST | `/api/admin/settings/test` | 接続テスト。新しいキーを渡すとそのキーで、省略すると現在のキーでテスト |
| GET | `/api/admin/notify` | 有人対応のメール通知の設定（SMTP の設定有無・送信元・オン／オフ・通知先・出どころ db / env・最近の送信 10 件）。パスワードは返さない |
| PUT | `/api/admin/notify` | `{"enabled": true, "recipients": ["a@example.com"]}` を保存（最大 10 件。形式チェック・重複除去）。通知先が変わったら変更前の通知先にもお知らせを送る |
| POST | `/api/admin/notify/test` | テストメールをすぐ送る。`{"recipients": [...]}`（省略すると保存済みの通知先）。1 分 5 回まで |
| GET | `/api/admin/rakuten/status` | 楽天の問い合わせ（v17）の状態。`mode`（`api`＝楽天 API / `demo`＝デモデータ / `off`＝未設定）・`last_sync`・`last_error`・`counts`（状態ごとの件数）・`sync_minutes`・`sync_days`・`rmesse_url` |
| POST | `/api/admin/rakuten/sync` | 直近 `RAKUTEN_SYNC_DAYS` 日の問い合わせを今すぐ取得（同じ問い合わせ・返信は重複させない）。応答の `result`：`fetched`・`new`・`updated`。楽天 API の失敗は `502`、未設定は `400`。1 分 12 回まで |
| GET | `/api/admin/rakuten/inquiries` | 一覧。`?status=未対応\|対応中\|完了`、`?q=`（本文・返信・注文番号・お客様名・問い合わせ番号）、`?limit=`（最大 500）・`?offset=`。完了は最後、ほかは最後の動きが新しい順。`awaiting`＝最後の連絡がお客様から |
| GET | `/api/admin/rakuten/inquiries/{番号}` | 詳細（`inquiry` と、問い合わせ本文を先頭にしたやり取り `messages`、`llm_enabled`）。未読なら楽天側を既読にする（失敗しても表示する） |
| POST | `/api/admin/rakuten/inquiries/{番号}/reply` | 担当者の回答を楽天に送る。`{"text": "…", "draft_used": false}`（1〜5,000 文字。`draft_used`＝AI の下書きを使ったか、記録だけ）。楽天が受け付けてから保存し、未対応なら対応中にする。失敗は `502`（何も保存しない）。1 分 30 回まで |
| POST | `/api/admin/rakuten/inquiries/{番号}/draft` | 回答の大まかな下書きを AI で作る（v17.1）。保存・送信はしない。`{"draft", "forced", "needs_check"}`（意味は v16 の下書きと同じ）。お客様名・アドレス・注文番号・問い合わせ番号は AI に送らず、本文中のメール・電話・郵便番号・お客様名は伏せる。書き出しの「〇〇様」はお客様名に置き換える。1 日の AI 上限に数える。IP ごと 1 分 10 回。AI 未接続は `400` |
| POST | `/api/admin/rakuten/inquiries/{番号}/status` | `{"status": "未対応\|対応中\|完了"}`。完了にする・完了から戻すときは楽天側も変える（失敗は `502`、変更しない） |
| GET | `/api/admin/amazon/status` | Amazon の問い合わせ（v18）の状態。`mode`（`mail`＝メール受信 / `demo`＝デモデータ / `off`＝未設定）・`missing`（足りない環境変数）・`last_sync`・`last_error`・`counts`・`sync_minutes`・`sync_days`・`seller_central_url`・`reply_due_hours` |
| POST | `/api/admin/amazon/sync` | メールボックスから直近 `AMAZON_SYNC_DAYS` 日の購入者メッセージを今すぐ取得（Message-ID で重複させない。同じ中継アドレス・注文番号のメールは 1 件の問い合わせにまとめる）。応答の `result`：`fetched`・`new`・`updated`・`same`・`ignored`（Amazon の購入者メッセージ以外）。失敗は `502`、未設定は `400`。1 分 12 回まで |
| GET | `/api/admin/amazon/inquiries` | 一覧。`?status=`・`?q=`（本文・件名・注文番号・購入者名・問い合わせ番号）・`?limit=`・`?offset=`。`awaiting`＝最後の連絡がお客様から、`awaiting_since`＝その時刻（24 時間の目安の表示用） |
| GET | `/api/admin/amazon/inquiries/{AMZ-番号}` | 詳細（`inquiry`・`messages`・`llm_enabled`）。`messages[].parsed = 0` はメッセージ部分を切り出せずメール本文全体を入れたもの |
| POST | `/api/admin/amazon/inquiries/{AMZ-番号}/reply` | 担当者の回答を、購入者の中継アドレスへメールで送る（件名 `Re: …`、`In-Reply-To` / `References` 付き）。`{"text", "draft_used"}`。送れてから保存し、未対応なら対応中にする。失敗は `502`（何も保存しない）。宛先が中継アドレスでなければ `400`。1 分 30 回まで |
| POST | `/api/admin/amazon/inquiries/{AMZ-番号}/draft` | 回答の大まかな下書きを AI で作る（v18）。楽天の下書きと同じ扱いで、規則は Amazon のルール（外部への案内・宣伝・レビュー依頼の禁止）。購入者名・中継アドレス・注文番号・問い合わせ番号は AI に送らない。用途 `amazon_draft` |
| POST | `/api/admin/amazon/inquiries/{AMZ-番号}/status` | `{"status": "未対応\|対応中\|完了"}`。本システムだけの状態（Amazon 側には反映しない） |
| GET | `/api/admin/llm-usage?days=30` | AI のトークン使用量と推定費用（米ドル）。`today`・`month`（合計・回答 1 件あたり・キャッシュ利用率）、`daily`（直近 `days` 日、1〜90）、`by_model`・`by_purpose`、`current_model`・`current_model_priced` |
| GET | `/api/admin/knowledge` | ナレッジベース全体（FAQ・商品・店舗情報）。取得分と手動登録を合わせた結果で、FAQ ごとに `source`（manual / crawl）、取得分には `key`、手動分には `manual_id` が付く。`manual` に追加・上書き・非表示の件数 |
| GET | `/api/admin/knowledge/manual` | 手動登録の一覧。上書き・非表示の対象が取得分に見つからない行は `missing: true` |
| POST | `/api/admin/knowledge/manual` | 手動登録。`{kind: "add", q, a, category?, enabled?}`（FAQ の追加）／`{kind: "override", target_key, a, category?}`（取得 FAQ の回答を差し替え）／`{kind: "hide", target_key}`（取得 FAQ を使わない）。同じ FAQ に 2 つ目の上書き・非表示は `409`、対象が無ければ `404`、上限 500 件 |
| PATCH | `/api/admin/knowledge/manual/{id}` | 手動登録の変更（`category`・`q`・`a`・`enabled`。上書きは質問文、非表示は `enabled` 以外を変更しない）。POST・PATCH とも `source_message_ids`（bot メッセージ ID の配列）を渡すと、その改善候補を「対応済み」にする（v11）。一覧（GET）の各行に `sources`（もとになった質問の件数と最新 5 件） |
| DELETE | `/api/admin/knowledge/manual/{id}` | 手動登録の削除（上書き・非表示を削除すると公式サイトの FAQ に戻る） |
| POST | `/api/admin/knowledge/crawl` | 公式サイトからナレッジベースを再取得（約 1 分）。取得件数が 0 件・前回の半分未満の場合は `500` を返し、既存のナレッジベースは変更しない |
| GET | `/api/admin/sessions` | 会話一覧。`?q=` でメッセージ内容を検索、`?category=` で分類の絞り込み、`?feedback=` で改善候補の絞り込み（`bad`：👎 の回答を含む（対応済みも含む）／`bad_open`：未対応の 👎／`unanswered_open`：未対応の答えられなかった質問／`gaps_open`：そのどちらか）、`?limit=`（最大 500）・`?offset=`。各会話に `fb_bad`（👎 の数）・`gaps_open`（未対応の改善候補の数）が付く。`/api/admin/stats` の `stats` に `feedback_bad`（👎 の総数）・`feedback_bad_open`・`unanswered_open`（未対応の答えられなかった質問）・`gaps_open`（両方に当たる回答は 1 件と数える） |
| GET | `/api/admin/kb-gaps` | 改善候補（v11）。`?status=open\|all`・`?kind=all\|bad\|unanswered`・`?days=30`（0 は全期間）・`?group=similar\|text\|faq\|ai`。まとまりごとに代表の質問・ほかの言い方・件数（`bad`・`unanswered`）・最終日時・`message_ids`・対応状況の内訳・近い FAQ（`near_faq`）を件数順で返す |
| POST | `/api/admin/kb-gaps/topics` | AI で改善候補の質問を内容ごとに分類し、見出しを保存する（`group=ai` で使う）。`{status, kind, days}`。最大 150 文を 1 回で送る（メールアドレスは伏せる）。1 日の AI 上限に数える。AI 未接続は `400`、出力を読めなければ `502` |
| DELETE | `/api/admin/kb-gaps/topics` | AI 分類の結果を消す |
| POST | `/api/admin/messages/review` | 改善候補の対応状況を変える。`{ids: [bot メッセージ ID…], status: "resolved" \| "ignored" \| "open"}`（`open` で未対応に戻す。最大 500 件。存在しない ID は無視） |
| GET | `/api/admin/categories` | 分類の定義（表示順・名称・説明）。会話一覧の分類の絞り込みに使う |
| GET | `/api/admin/stats` | 統計と分類ごとの会話数（全メッセージを集計するため、管理画面は 30 秒ごとに取得） |
| GET | `/api/admin/sessions/{id}` | 会話の詳細（メッセージ・分析データ・チケット）。担当者の回答は `role: "agent"`。`llm_enabled`（v16：AI の下書きボタン用） |
| POST | `/api/admin/sessions/{id}/draft` | 担当者の回答の下書きを AI で作る（v16）。保存・送信はしない。`{"draft", "forced"（返品・クレーム・健康・返金なら true。先頭に【要確認】の注意書き）, "needs_check"（【要確認】を含むか）}`。お問い合わせフォームが送信された会話だけ（それ以外・AI 未接続は `400`）。1 日の AI 上限に数える（失敗時は戻す）。IP ごと 1 分 10 回。お客様のメールアドレス・注文データは AI に送らない |
| POST | `/api/admin/sessions/{id}/reply` | 担当者として回答する（v15）。`{"text": "…", "draft_used": false}`（v16：AI の下書きを使ったか。管理画面の記録だけ）（1〜2,000 文字、改行可）。お問い合わせフォームが送信された会話だけ（それ以外は `400`）。未対応のチケットは対応中になる（完了は手動）。応答の `mail`：`queued`（お客様にお知らせメールを積んだ）／`throttled`（30 分以内に送ったので省略）／`no_email`／`not_configured`（SMTP・`PUBLIC_BASE_URL` 未設定）／`error` |
| DELETE | `/api/admin/sessions/{id}` | 会話の削除（メッセージ・チケットを含む） |
| GET | `/api/admin/tickets` | チケット一覧。`?status=未対応` などで絞り込み。v15：`body`（ご相談内容。NULL は v14 以前の記録）・`has_email`（メールアドレスの有無。アドレス自体は返さない）・`replies`・`last_reply_at` |
| PATCH | `/api/admin/tickets/{id}` | ステータス変更。`{"status": "対応中"}`（未対応 / 対応中 / 完了） |
| GET | `/api/admin/orders` | 注文一覧（新しい順）。`?q=`（注文番号・メールアドレス・商品名）、`?status=`、`?limit=`（最大 500）・`?offset=`。メールアドレスは伏せ字（`ta****@example.com`） |
| GET | `/api/admin/orders/{注文番号}` | 注文の詳細（メールアドレス・明細・配送履歴） |
| GET | `/api/admin/products` | 商品マスタ一覧 |
| POST | `/api/admin/orders/import` | 商品・注文の取り込み（追加・更新）。下記参照 |

API キーが環境変数で設定されている場合、または本番環境（`APP_ENV=production`）では、キーの保存・削除は `400` になります。

### POST /api/admin/orders/import

```json
{
  "products": [{"sku": "PVC-CL-M-1000", "name": "PVC手袋 透明 M 1000枚", "price": 4180, "url": "", "active": true}],
  "orders": [{
    "order_no": "100001", "email": "tanaka@example.com", "status": "発送済み",
    "carrier": "ヤマト運輸", "tracking_no": "4567-8901-2345", "total": 4180,
    "ordered_at": "2026-11-20T09:30:00+09:00",
    "items": [{"sku": "PVC-CL-M-1000", "name": "PVC手袋 透明 M 1000枚", "unit_price": 4180, "qty": 1}],
    "events": [{"at": "2026-11-20T09:30:00+09:00", "text": "ご注文受付"}]
  }]
}
```

- `order_no` は 6 桁の数字、`status` は 注文受付 / 発送準備中 / 発送済み / 配達完了 / キャンセル のいずれか、`items` は 1 件以上
- 日時は ISO 8601（タイムゾーン無しは日本時間）または UNIX 秒。メールアドレスは小文字で保存
- 同じ注文番号の注文は、明細・配送履歴ごと置き換え。明細の `sku` が商品マスタに無い場合は SKU なしで保存
- 1 回に商品・注文それぞれ 500 件まで。1 件でも不正なら `422` を返し、何も保存しない
- 応答：`{"ok": true, "products": 1, "inserted": 0, "updated": 1}`

### GET /api/admin/stats
```json
"category_counts": { "配送": 5, "商品": 3 },   // 分類ごとの、その分類のメッセージを含む会話数
"stats": {
  "sessions": 12,        // 会話数
  "questions": 58,       // お客様の質問数
  "solve_rate": 81,      // AI 自己解決率（%・自動判定。回答を返せたか。実際の解決は満足度を参照）
  "satisfaction": 90,    // 満足度（%・お客様の👍/👎に基づく。評価が無ければ null）
  "feedback_count": 10,  // 評価の件数
  "llm": 20,             // AI モデルの回答数
  "handover": 3,         // 有人対応へ転送した会話数
  "open_tickets": 2      // 未完了チケット数
}
```

## 画面

| パス | 説明 |
|---|---|
| `/` | お客様画面。`/?demo=1` で自動デモを実行 |
| `/admin` | 管理画面（未ログインの場合は `/admin/login` へリダイレクト）。`/admin?session=会話 ID` で開くとその会話を表示（通知メールのリンク。未ログインならログイン後に表示） |
| `/admin/login` | ログイン画面 |
| `/widget-demo` | チャットウィジェットの動作確認用ダミー EC サイト（開発環境のみ。→ [widget.md](widget.md)） |
