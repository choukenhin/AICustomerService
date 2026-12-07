# 開発ガイド

## ローカル環境

前提：Windows、Python 3.10 以上

```
start.bat
```
- 初回は `backend/.venv` を作成し、`backend/requirements.txt` をインストール
- `http://127.0.0.1:8000` で起動し、ブラウザでお客様画面を開く
- ファイルを変更した場合
  - HTML / CSS / JavaScript：ブラウザを再読み込み（旧ファイルのキャッシュが残る場合は Ctrl+F5）
  - `backend/*.py`：`start.bat` は `--reload` 付きで起動するため、保存すると自動で再読み込みされます。ただし `--reload` なしで起動した古いプロセスが 8000 番ポートを掴んだままだと新コードが反映されないので、その場合はコマンドウィンドウを閉じて `start.bat` を再実行してください

手動で起動する場合：
```
cd backend
.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```
`--reload` を付けると Python ファイルの変更で自動的に再起動します。

対話処理はサーバー側（`backend/engine.py`）にあります。`index.html` を `file://` で直接開くとバックエンドに接続できず、画面はオフライン表示になります（返信は得られません）。ローカルでも必ず `start.bat` でバックエンド経由で開いてください。

## テスト

```
cd backend
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt   # 初回のみ（pytest・httpx）
.venv\Scripts\python.exe -m pytest
```
`tests/` に単体テストと結合テストがあります（約 320 件）。

| ファイル | 内容 |
|---|---|
| `test_engine.py` | 意図・分類・感情・本人確認・有人対応の判定（返品・健康・返金）・規定確認の例外 |
| `test_agent.py` | Claude の出力の無害化・回答拒否 |
| `test_orders.py` | 注文データ・取り込み |
| `test_kb_manual.py` / `test_kb_gaps.py` | ナレッジの手動登録・改善候補 |
| `test_crawler.py` | クローラーの解析・失敗時の扱い |
| `test_api.py` | `TestClient` による結合テスト（`/turn`・ストリーミング・評価・セキュリティ・管理 API・AI の使用量（`test_v12_*`）・メール通知（`test_v13_*`）） |

- AI は呼びません（`ANTHROPIC_API_KEY=""`）。AI の経路は `main.current_api_key` と `main._run_llm` / `main._stream_llm` を差し替えて確かめます
- メールは送りません。`notify.send_mail` を差し替え、`notify.process_due` をテストから呼んで送信処理を確かめます

## 動作確認のポイント

- 管理画面の「▶ 自動デモ」で代表的な会話（FAQ・商品案内・注文照会・返金の有人対応・有人対応）を一通り実行できます
- 開発環境では、デモ用の注文 100001〜100004（メールアドレスは注文照会時にヒント表示）が DB に入っています。管理画面の「注文」タブで確認できます
- 管理画面の「リアルタイム監視」で、メッセージごとの意図・分類・信頼度・処理フローを確認できます
- API の動作は http://localhost:8000/docs から試せます
- 「AI モデル設定」タブの「利用状況・費用（推定）」は、AI を接続して回答させると記録されます
- メール通知を試すには、`backend/.env` に `SMTP_HOST` などを設定して再起動し、「メール通知」タブの「テストメール送信」を使います（設定手順は [mail-notification.md](mail-notification.md)）。SMTP を設定しない場合、通知は送られず、他の動作は変わりません

## 拡張方法

### 同義語を追加する
`backend/engine.py` の `_DEFAULT_SYNONYMS` に「言い回し → ナレッジベース側の用語」を追加します。→ [knowledge-base.md](knowledge-base.md)

### 業務の意図を追加する
1. `backend/engine.py` の `INTENTS` に `{ "id", "name", "keywords" }` を追加
2. 同じファイルに `_h_<id>` というメソッドを追加（`Engine._dispatch` が `_h_<意図id>` を呼びます）
   - 情報が足りない場合は `{ "ask": "項目名", "text": "質問文" }` を返すと、次のターンでお客様の入力がその項目（スロット）に入ります
   - 処理が完了したら `{ "text": "返信HTML", "solved": True }` を返します
   - 担当者へ引き継ぐ場合は `{ "text": "…下のお問い合わせフォーム…", "form": "種別" }` を返します（v15：回答の下にフォームが出て、お客様が送信したときにその種別のチケットができます。文言は `self._form_ref(lang)` を使う）

### 返品・不良・クレーム／健康相談／返金の判定を調整する（要件③）
`backend/engine.py` の `COMPLAINT_WORDS` / `HEALTH_WORDS` / `REFUND_WORDS` を編集します。これらは AI に答えさせず有人対応へ引き継ぎます。→ [classification-and-rules.md](classification-and-rules.md)

### 注文データを入れる・外部の注文システムと連携する
注文は DB（`orders` / `order_items` / `order_events` / `products`）から読みます（`backend/orders.py`）。
- **データの投入**：管理画面「注文」タブの「JSON を取り込む」、または `POST /api/admin/orders/import`（形式は [api.md](api.md)）。同じ注文番号は明細・配送履歴ごと置き換えます。1 件でも不正なら何も保存しません
- **engine との境界**：`Engine` は `get(注文番号)` を持つオブジェクト（`orders.OrderRepo`）だけを受け取ります。本番は `SqliteOrderRepo`（毎回 DB を読む）、テストは `MemoryOrderRepo`。店舗の注文システム（EC-CUBE の API 等）から直接読む場合は、同じ形の dict（`build_view` 参照）を返すクラスを作り、`main._set_kb` で渡します
- **本人確認**：注文番号＋注文時のメールアドレス（大文字小文字・前後の空白は無視）。存在しない注文番号はその場で伝えて再入力を求めます（v14）。存在しない番号・メールの不一致はそれぞれ 1 会話 3 回まで（`MAX_ORDER_NO_TRIES` / `MAX_EMAIL_TRIES`。`sessions.order_fails` に保存）

### メール通知の文面・条件を変える
`backend/notify.py` の `handover_mail`（お問い合わせの通知）・`reply_notice_mail`（お客様への回答のお知らせ、v15）・`recipients_changed_mail`（通知先の変更）で文面を、環境変数 `NOTIFY_INTERVAL_MINUTES` / `NOTIFY_DAILY_LIMIT` で送る間隔・上限を変えます。管理者への通知は `main.submit_inquiry`（フォームの送信）、お客様へのお知らせは `main.agent_reply`（担当者の回答）で積みます。管理者へのメールにはお客様の個人情報（会話の本文・メールアドレス）を、お客様へのメールには回答・相談の内容を入れないでください。

### AI の単価を変える
`backend/llm_usage.py` の `PRICES`、または環境変数 `LLM_PRICES_JSON` で変更します。変更前の記録の費用は変わりません（記録時点の単価で保存）。

### 取得するページを追加する
`backend/crawler.py` の `INFO_PAGES` にパスを追加し、ナレッジベースを再取得します。

### 画面の文言を変える
- お客様画面のようこそメッセージ・よくある質問ボタン：`js/app.js` の `welcome`
- 返信の定型文・店舗名・受付時間・連絡先：`backend/engine.py`（`_h_*` ハンドラ、`brand`）
- AI モデルへの指示（回答ルール）：`backend/main.py` の `build_system_prompt`

## コーディング上の注意

- 返信 HTML はサーバーで生成する。お客様の入力を HTML に入れるときは必ず `engine.escape()`（サーバー）/ `escapeHtml`（フロント）を通す
- Claude の出力は `agent.render_llm_text()` で無害化してから表示する（生 HTML を実行させない）
- 管理用の API は `admin_api`（`/api/admin/…`）に追加する。`admin_api` に追加した API は自動でログイン必須になる
- 公開 API を追加する場合は、`rate_limit` と入力サイズの制限を必ず付ける
- 新しい AI 呼び出しを追加した場合は、`main.record_llm_usage` で使用量を記録する（管理画面の費用に反映するため）
