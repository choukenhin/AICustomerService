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
  - `backend/*.py`：コマンドウィンドウを閉じて `start.bat` を再実行（古いプロセスが 8000 番ポートを掴んだままだと新コードが反映されないので注意）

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
`tests/` に単体テスト（`engine.py` の意図・分類・本人確認・返金フロー、`agent.py` の無害化）と結合テスト（`TestClient` による `/turn`・評価・セキュリティ）があります。

## 動作確認のポイント

- 管理画面の「▶ 自動デモ」で代表的な会話（FAQ・商品案内・注文照会・返金申請・返品クレーム・有人対応）を一通り実行できます
- 管理画面の「リアルタイム監視」で、メッセージごとの意図・分類・信頼度・処理フローを確認できます
- API の動作は http://localhost:8000/docs から試せます

## 拡張方法

### 同義語を追加する
`backend/engine.py` の `_DEFAULT_SYNONYMS` に「言い回し → ナレッジベース側の用語」を追加します。→ [knowledge-base.md](knowledge-base.md)

### 業務の意図を追加する
1. `backend/engine.py` の `INTENTS` に `{ "id", "name", "keywords" }` を追加
2. 同じファイルに `_h_<id>` というメソッドを追加（`Engine._dispatch` が `_h_<意図id>` を呼びます）
   - 情報が足りない場合は `{ "ask": "項目名", "text": "質問文" }` を返すと、次のターンでお客様の入力がその項目（スロット）に入ります
   - 処理が完了したら `{ "text": "返信HTML", "solved": True }` を返します
   - チケットを発行する場合は `{ "tickets": [self._make_ticket(種別, 内容)] }` を返します

### 返品・不良・クレーム／健康相談の判定を調整する（要件③）
`backend/engine.py` の `COMPLAINT_WORDS` / `HEALTH_WORDS` を編集します。これらは AI に答えさせず有人対応へ引き継ぎます。→ [classification-and-rules.md](classification-and-rules.md)

### 実際の注文システムと連携する
現在の注文データは `backend/engine.py` の `DEMO_ORDERS`（サーバー側のダミー）です。実運用では次のようにします。
1. `Engine._lookup_order` を、店舗の注文システム（または EC-CUBE の API）から取得する実装に差し替える
2. 本人確認（注文番号＋メールアドレス）は既に実装済み。実データの照合に合わせる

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
