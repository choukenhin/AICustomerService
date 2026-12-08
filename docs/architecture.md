# システム構成

## 全体構成

```
┌──────────────┐   ┌──────────────┐
│ お客様画面 /  │   │ 管理画面 /admin│
│ (index.html)  │   │ (admin.html)  │
│  app.js（薄い）│   │  admin.js     │
└──────┬───────┘   └──────┬───────┘
       │ 公開 API            │ 管理 API（要ログイン）
       ▼                     ▼
┌─────────────────────────────────────────────┐
│ バックエンド backend/（FastAPI）               │
│  ├ main.py      API・認証・レート制限・永続化   │
│  ├ engine.py    対話エンジン（意図・感情・業務処理）│
│  ├ agent.py     Claude 呼び出し（ナレッジ回答）  │
│  ├ llm_usage.py AI のトークン数・推定費用の記録  │
│  ├ notify.py    有人対応の管理者メール通知       │
│  ├ rakuten.py   楽天の問い合わせの取得・回答（v17）│
│  ├ amazon.py    Amazon のメッセージ（メール）（v18）│
│  ├ ecshop.py    EC サイトの会員トークン・会員の注文（v19）│
│  ├ 会話ログ・チケット・注文 → SQLite（app.db）   │
│  └ ナレッジベース → knowledge.json ＋ 手動登録   │
└──────┬──────────────────────┬──────────────┘
       │ Claude API             │ SMTP（587 / 465）
       ▼                        ▼
   Anthropic               メールサーバー（Google Workspace 等）→ 管理者
       ▲
       │ 取得（robots.txt 順守）
backend/crawler.py ← https://iimono.co.jp/
```

本番環境では、この前段に Nginx（HTTPS・レート制限）が入ります。→ [deployment.md](deployment.md)

### 役割分担

対話処理は**すべてサーバー側**で行います。ブラウザ（`app.js`）は入力を送って返信を表示するだけの薄いクライアントです（ログやチケットをブラウザから偽造できないようにするため）。

| 処理 | 実行場所 | 理由 |
|---|---|---|
| 意図認識・感情分析・マルチターン・ナレッジ検索・業務処理 | バックエンド（`engine.py`） | 偽造防止・保存型 XSS 防止。AI 未接続でもルールだけで動作する |
| AI 回答（ナレッジ一致・未識別の質問） | バックエンド（`agent.py` → Claude） | API キーをブラウザに渡さない。レート制限・利用上限をかける |
| 会話ログ・チケット・会話状態の保存 | バックエンド（SQLite） | 管理画面で閲覧・集計するため。bot の HTML もサーバーが生成する |
| システムプロンプトの組み立て | バックエンド | ナレッジベースを system に入れ、プロンプトキャッシュを効かせる |
| AI の使用量・推定費用の記録 | バックエンド（`llm_usage.py`） | API の応答の `usage` から記録し、管理画面「AI モデル設定」に表示する（v12） |
| 有人対応の管理者メール通知 | バックエンド（`notify.py`。裏のスレッドで送信） | お客様への回答を待たせない。失敗しても再送する（v13） |

### フロント↔バックエンドの通信

| 用途 | エンドポイント |
|---|---|
| 1 ターン処理（通常） | `POST /api/sessions/{id}/turn` |
| 1 ターン処理（ストリーミング・SSE） | `POST /api/sessions/{id}/turn/stream` |
| 回答への評価 | `POST /api/sessions/{id}/feedback` |

フロントはまず `/turn/stream` を使い、失敗時は `/turn` にフォールバックします。詳細は [api.md](api.md)。

## メッセージ処理の流れ（`backend/engine.py`）

お客様がメッセージを送ると、サーバー側で次の順に処理されます。各ステップは「処理フロー」として記録され、管理画面で確認できます。

1. **感情分析**：ネガティブな語（最悪・詐欺 など）や「！！！」を検出 → 中立 / ネガティブ / 怒り
2. **強制引き継ぎ判定（要件③）**：返品・不良・クレーム、健康・お肌に関わる相談、返金の相談は、AI に答えさせず必ず有人対応へ引き継ぐ。ただし返品・返金の**規定を確認するだけ**の質問で公式 FAQ に一致するものは、FAQ の原文で答える（v8）。→ [classification-and-rules.md](classification-and-rules.md)
3. **エンティティ抽出**：注文関連の文脈があるときだけ 6 桁の注文番号を抽出（誤抽出防止）。全角数字・区切り（「100-001」）は半角 6 桁に正規化する。番号だけの入力は注文照会として扱い、6 桁でない番号（「1000001」等）は流れを外れずに再入力を求める
4. **マルチターン**：前のターンで情報待ち（注文番号・メールアドレス）なら、その項目を埋めて処理を続行。「有人対応」でいつでも中断できる。会話の言語は最初のターンのものを引き継ぐ
5. **意図認識**：キーワードによる業務の意図と、ナレッジベース検索の結果を比較
6. **回答の生成**
   - 怒りを検知 → お詫び＋チャット内のお問い合わせフォーム（v15）
   - ナレッジ一致・未識別 → AI 接続時は Claude が回答（ストリーミング）、未接続時は公式 FAQ の原文・商品カード・定型文。AI の呼び出しが失敗したときもルールの回答で返す。AI の回答拒否・文字数の上限で途中までの回答は「解決」に数えない。AI がナレッジに根拠が無く答えられなかった回答（先頭の `[[NO_ANSWER]]` の印。表示前に取り除く）も「解決」に数えず、回答の下にお問い合わせフォームを出す（v15）
   - 注文照会・配送 → DB の注文データを使った確定的な業務処理（本人確認つき）
   - 返金・返品・クレーム・健康相談・担当者の希望 → AI では回答せず、回答の下にチャット内のお問い合わせフォームを出す（v15。外部のフォームへのリンクはやめた。受付番号は表示しない）
7. **分類**：問い合わせを 10 分類（商品 / 価格・大口 / 注文・支払い / 変更・キャンセル / 配送 / 返品・不良 / 書類 / アカウント / 健康・安全 / その他）＋「対話」にタグ付け（→ [classification-requirements.md](classification-requirements.md)）
8. **永続化**：お客様のメッセージ（分析データ付き）・返信（サーバー生成）・会話状態をサーバーが保存。フォームを出した回答には `meta.form` を付ける（チケットはフォームの送信時に作る。v15）。AI を呼んだ場合はトークン数・推定費用を `llm_usage` に記録（v12）
9. **管理者への通知**：お客様がお問い合わせフォームを送信したとき（v15。以前は有人対応になった時点）、管理者宛てのメールを `notifications` に積み、裏のスレッドが送る（v13。SMTP 未設定なら何もしない。同じ会話は 30 分に 1 通・1 日 100 通まで。メールに会話の本文・お客様のメールアドレスは入れない）

### 業務の意図とルート

| 意図 / ルート | 主なキーワード | 処理 |
|---|---|---|
| 挨拶 | こんにちは、你好 | 挨拶を返す |
| 注文照会 | 注文状況、注文番号、订单 | 注文番号→**本人確認（メール）**→注文内容を表示。存在しない番号はその場で伝えて再入力（v14） |
| 配送状況 | 配送状況、届かない、物流 | 注文番号→本人確認→配送状況を表示 |
| 返金（要件③・v6） | 返金、払い戻し、退款 | チャットでは手続きしない。注文番号・本人確認も求めずにフォームを出す（送信でチケット「返金申請」） |
| 返品・クレーム（要件③） | 返品、不良品、クレーム、破損 | AI では回答せず、フォームを出す（チケット「返品・クレーム」） |
| 健康相談（要件③） | 肌荒れ、かぶれ、アレルギー | AI では回答せず、フォームを出す（チケット「健康相談」） |
| 有人対応 | 有人、オペレーター、人工 | フォームを出す（チケット「有人対応」）。会話を「有人対応へ転送」にする |
| 答えられない質問（v15） | ルールで識別できない・AI が答えられない | フォームを出す（チケット「AI 回答不可」） |
| 内容不明（v15.1） | 「hh」「asdf」「ああああ」「？？？」など読み取れない入力 | フォームも AI も使わず、もう一度入力をお願いする（`engine.is_unclear`。分類「対話」） |

| お礼・終了 | ありがとう、谢谢 | 締めの挨拶 |

有人対応への引き継ぎは**チャット内のお問い合わせフォーム**です（v15、[improvements-v15.md](improvements-v15.md)）。お客様がフォームを送信するとチケットができ、担当者は管理画面の会話画面から**後で**回答します（リアルタイムの有人応対ではありません）。「AI で下書き」で、ナレッジベースと会話をもとに AI が回答の下書きを作れます（v16。担当者が確認・修正して送信。[improvements-v16.md](improvements-v16.md)）。回答は同じ会話に「担当者より」として表示され、お客様の画面は定期的に確認します（既定 30 秒。担当者の回答の直後は短く、動きが無いと長く。`INQUIRY_POLL_SEC`）。フォームを送信した会話は 14 日間、タブを閉じても開けます（ブラウザの localStorage）。メールアドレス（任意）を書いたお客様には、担当者が回答したときに「回答が届きました」とリンクだけのメールを送ります。受付番号はお客様に表示しません。

## データモデル（`backend/data/app.db`）

| テーブル | 主な列 | 内容 |
|---|---|---|
| `sessions` | `id`、`status`、`title`、`created_at`、`updated_at`、`pending`（JSON・継続状態）、`verified`（JSON・本人確認済み注文）、`order_fails`（JSON・注文照会の失敗回数、v14）、`member_id` / `member_label` / `member_at`（EC サイトの会員・呼び名・最後の確認日時、v19） | 会話。ID は推測されにくいランダム値 |
| `messages` | `session_id`、`role`（user / bot / agent＝担当者の回答、v15）、`content`、`intent`、`sentiment`、`source`（rule / faq / llm）、`meta`（JSON） | メッセージ。`meta` に信頼度・分類・入力待ち項目・処理フロー・解決/評価・改善候補の対応状況（`review`）などを保存。集計用に `m_solved` / `m_feedback` / `m_category` / `m_review` の仮想生成列＋索引を持つ |
| `tickets` | `id`、`session_id`、`reason`（有人対応 / 返金申請 / 返品・クレーム / 健康相談 / 注文照会 / AI 回答不可）、`detail`（きっかけの質問）、`body`（ご相談内容）、`email`（任意・お知らせ用）、`lang`、`message_id`、`status`（未対応 / 対応中 / 完了） | お問い合わせ（v15：フォームの送信で作る。`body` が NULL なのは v14 以前の記録） |
| `resume_tokens` | `token_hash`、`session_id`、`expires_at` | お知らせメールのリンク（v15）。トークンはハッシュだけ保存 |
| `settings` | `key`、`value` | AI モデル設定（開発環境のみキーを保存）、AI 回答数の日次カウンター、ナレッジの版数（`kb_version`）、改善候補の AI 分類結果、メール通知のオン／オフ（`notify_enabled`）と通知先（`notify_to`） |
| `orders` | `order_no`（6 桁）、`email`（本人確認用・小文字）、`status`（注文受付 / 発送準備中 / 発送済み / 配達完了 / キャンセル）、`carrier`、`tracking_no`、`total`、`ordered_at` | 注文（v6）。注文照会・配送状況が参照する |
| `order_items` | `order_no`、`sku`（任意）、`name`、`unit_price`、`qty` | 注文明細。商品名・単価は注文時点の値を保存 |
| `order_events` | `order_no`、`at`、`text` | 配送状況の履歴（「江東区倉庫より出荷」等） |
| `products` | `sku`、`name`、`price`、`url`、`active` | 商品マスタ（注文明細の参照と管理画面の表示用。チャットの商品案内は引き続きナレッジベース） |
| `llm_usage` | `created_at`、`day`、`purpose`（answer / test / classify）、`model`、`input_tokens`、`output_tokens`、`cache_write`、`cache_read`、`cost_usd`、`estimated`、`session_id` | AI 呼び出し 1 回ごとのトークン数と推定費用（v12）。費用は記録時点の単価で計算。会話の本文は含まない |
| `notifications` | `kind`（handover / recipients_changed / reply_notice＝お客様への回答のお知らせ、v15）、`session_id`、`ticket_id`、`recipients`（JSON）、`subject`、`body`、`status`（pending / sent / failed）、`attempts`、`next_try`、`last_error` | 管理者へのメール通知の送信待ち・送信履歴（v13）。本文は理由・受付番号・管理画面へのリンクだけ |
| `rakuten_inquiries` | `inquiry_no`（楽天の問い合わせ番号）、`user_name`、`user_mask_email`（楽天がマスクしたアドレス）、`order_no`、`item_name`、`category`、`message`、`reg_at`、`remote_completed`、`read_by_merchant`、`status`（未対応 / 対応中 / 完了）、`updated_at` | 楽天の問い合わせの写し（v17）。完了は楽天と同期、未対応 / 対応中は本システムだけ |
| `rakuten_replies` | `inquiry_no`、`remote_id`（楽天の返信 ID）、`sender`（customer / shop）、`message`、`reg_at`、`sent_by`（この画面から送った担当者）、`draft_used`（AI の下書きを使ったか、v17.1） | 問い合わせのやり取り（v17） |
| `amazon_inquiries` | `inquiry_no`（`AMZ-` 連番）、`relay_addr`（購入者ごとの Amazon の中継アドレス＝返信先）、`buyer_name`、`order_no`、`subject`、`status`（未対応 / 対応中 / 完了。本システムだけ）、`reg_at`、`updated_at` | Amazon の購入者メッセージの写し（v18）。同じ中継アドレス・注文番号のメールを 1 件にまとめる |
| `amazon_messages` | `inquiry_no`、`message_id`（メールの Message-ID、重複防止）、`sender`（customer / shop）、`subject`、`message`、`parsed`、`attachments`（ファイル名だけ）、`reg_at`、`sent_by`、`draft_used` | Amazon のやり取り（v18） |
| `member_tokens_used` | `jti`、`exp` | 使用済みの会員トークンの ID（v19。トークン自体は保存しない）。期限を過ぎたら削除 |
| `kb_manual` | `kind`（add / override / hide）、`target_key`（取得 FAQ の質問文ハッシュ）、`target_q`、`category`、`q`、`a`、`enabled` | ナレッジの手動登録（v9）。knowledge.json とは別に保存し、読み込み時に合わせる。変更のたびに `settings.kb_version` を +1 |

- 会話を削除すると、そのメッセージとチケットも削除されます
- 保存期間（既定 90 日）を過ぎた会話は自動で削除されます。メッセージの無い会話（画面を開いただけ等）は作成から 1 日で削除されます
- AI の使用量の記録（`llm_usage`）は 400 日、メール通知の記録（`notifications`）は 90 日で削除されます（会話の保存期間とは別）。お客様へのお知らせの記録は 14 日で削除します（v15）
- 楽天の問い合わせの写し（v17）・Amazon のメッセージの写し（v18）は、最後の動きから保存期間（既定 90 日）を過ぎたら削除します（楽天・メールボックス・セラーセントラルの原本はそのまま）
- 完了にしてから 14 日たったチケットのメールアドレスは消します。期限切れのお知らせリンクも消します（v15）
- 起動時に、旧バージョンのデータ（中国語のステータス値など）を日本語に変換します
- 注文データは会話の保存期間の対象外です（自動削除されません）。注文テーブルは起動時に自動作成され、開発環境では注文が 1 件も無いときだけデモ用の注文（100001〜100004）を投入します（`SEED_DEMO_ORDERS`）

## ディレクトリ構成

```
index.html              お客様画面（/?embed=1 でチャットウィジェット用の表示）
widget-demo.html        チャットウィジェットの動作確認用ダミー EC サイト（開発環境のみ /widget-demo）
admin.html              管理画面
admin-login.html        管理画面ログイン
css/
  style.css             共通スタイル・お客様画面
  admin.css             管理画面
  widget-demo.css       /widget-demo のダミー EC サイト
js/
  app.js                お客様画面（薄いクライアント。/turn を呼ぶだけ。会話の復元・埋め込み表示）
  widget.js             EC サイトに置くチャットウィジェットのローダー（→ widget.md）
  admin.js              管理画面
  login.js              ログイン（CSP 対応のため外部化）
backend/
  main.py               API・認証・レート制限・永続化・セキュリティヘッダ
  engine.py             対話エンジン（感情・意図・マルチターン・業務処理・分類）
  orders.py             注文・商品データ（テーブル定義・デモデータ・OrderRepo・取り込み）
  kb_manual.py          ナレッジの手動登録（テーブル定義・取得分との合成 merge）
  kb_gaps.py            改善候補（👎・答えられなかった質問）の判定・まとめ方・AI 分類の読み取り（v11）
  agent.py              Claude 呼び出し（ナレッジを根拠にした回答・ストリーミング）
  llm_usage.py          AI のトークン数・推定費用の記録と集計・単価表（v12）
  notify.py             有人対応の管理者メール通知（送信待ち・SMTP 送信・裏のスレッド）（v13）
  crawler.py            ナレッジベース用クローラー
  requirements.txt      Python の依存パッケージ
  requirements-dev.txt  テスト用（pytest・httpx）
  tests/                単体・結合テスト（pytest）
  .env                  ローカル用の環境変数（任意・Git 管理外）
  data/                 実行時データ（Git 管理外。knowledge.json を除く）
    app.db              データベース
    knowledge.json      ナレッジベース
    admin_password.txt  管理画面パスワード（ADMIN_PASSWORD 未設定時に自動生成）
    secret_key          ログイン Cookie の署名鍵（SECRET_KEY 未設定時に自動生成）
deploy/                 サーバー構築用ファイル（→ deployment.md）
docs/                   ドキュメント
start.bat               ローカル起動
```
