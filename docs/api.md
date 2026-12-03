# API リファレンス

- ベース URL：ローカル `http://localhost:8000`、本番 `https://<ドメイン>`
- リクエスト・レスポンスは JSON
- エラー時は `{"detail": "エラーメッセージ（日本語）"}` を返します
- 開発環境では http://localhost:8000/docs で API ドキュメント画面を利用できます（本番では非公開）

## 公開 API（お客様画面用）

| メソッド | パス | 説明 | 制限 |
|---|---|---|---|
| GET | `/api/status` | 稼働状況・AI モデルの接続有無・店名 | IP ごと 1 分 60 回 |
| POST | `/api/sessions` | 会話を作成 | IP ごと 1 分 20 回 |
| POST | `/api/sessions/{id}/turn` | お客様の 1 メッセージを処理し返信を返す | IP ごと 1 分 40 回（AI 呼び出し時はさらに 1 分 10 回・1 日 2,000 回） |
| POST | `/api/sessions/{id}/turn/stream` | 上記のストリーミング版（SSE） | 同上 |
| POST | `/api/sessions/{id}/feedback` | 回答への評価を記録 | IP ごと 1 分 60 回 |

> 対話処理はすべてサーバー側で行います。ブラウザは入力テキストを送るだけで、意図判定・業務処理・AI 呼び出し・返信 HTML の生成・ログ/チケットの保存はすべてバックエンドが行います（偽造・保存型 XSS の防止）。

### GET /api/status
```json
{ "online": true, "llm_enabled": true, "model": "claude-haiku-5-5", "shop_name": "いいもの本舗" }
```
- ナレッジベース全体は公開していません（管理 API の `GET /api/admin/knowledge`）。お客様画面が使う店名だけをここで返します

### POST /api/sessions
レスポンス：`{ "id": "20261123-221045-b84834016b74c228" }`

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
  "solved": true,               // 解決扱いか（自動判定。AI の回答拒否は false）
  "source": "faq",              // rule / faq / llm
  "message_id": 42              // bot メッセージ ID（評価に使う）
}
```
- 存在しない会話 ID の場合は `404`
- 会話状態（マルチターンの継続・本人確認済み）はサーバーが会話 ID 単位で保持します
- AI がレート制限・1 日の上限・同時実行数の上限で使えないときは、ルールエンジンの回答（公式 FAQ の原文・商品カード等）に理由を注記して返し、`quick` に「有人対応」を加えます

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
| GET | `/api/admin/knowledge` | ナレッジベース全体（FAQ・商品・店舗情報） |
| POST | `/api/admin/knowledge/crawl` | 公式サイトからナレッジベースを再取得（約 1 分）。取得件数が 0 件・前回の半分未満の場合は `500` を返し、既存のナレッジベースは変更しない |
| GET | `/api/admin/sessions` | 会話一覧。`?q=` でメッセージ内容を検索、`?category=` で分類の絞り込み、`?limit=`（最大 500）・`?offset=` |
| GET | `/api/admin/stats` | 統計と分類ごとの会話数（全メッセージを集計するため、管理画面は 30 秒ごとに取得） |
| GET | `/api/admin/sessions/{id}` | 会話の詳細（メッセージ・分析データ・チケット） |
| DELETE | `/api/admin/sessions/{id}` | 会話の削除（メッセージ・チケットを含む） |
| GET | `/api/admin/tickets` | チケット一覧。`?status=未対応` などで絞り込み |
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
| `/admin` | 管理画面（未ログインの場合は `/admin/login` へリダイレクト） |
| `/admin/login` | ログイン画面 |
