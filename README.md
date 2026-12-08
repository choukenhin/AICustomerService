# AI カスタマーサポート（いいもの本舗 デモ）

業務用消耗品の通販サイト [いいもの本舗](https://iimono.co.jp/) を題材にした、AI チャットサポートのデモシステムです。
公式サイトから取得した FAQ・商品情報をナレッジベースとし、ルールエンジンと Claude（AI モデル）を組み合わせてお客様の質問に回答します。

## 主な機能

| 画面 | 内容 |
|---|---|
| **お客様画面**（`/`） | チャットウィンドウのみ。日本語・中国語の質問に対応。FAQ 回答、商品案内、注文照会・配送状況（DB の注文データ・本人確認つき）、返品・返金・健康相談や AI が答えられない質問には、チャット内のお問い合わせフォームを表示（担当者の回答も同じチャットに表示）。EC サイトに `<script>` 1 行で埋め込めるチャットウィジェットあり（`js/widget.js`） |
| **管理画面**（`/admin`、要ログイン） | 次のタブと自動デモ |

| 管理画面のタブ | 内容 |
|---|---|
| リアルタイム監視 | 会話一覧・会話ログ・メッセージごとの分析（意図・分類・感情・処理フロー）。分類・改善候補での絞り込み |
| チケット | お問い合わせフォームから届いた相談（未対応 / 対応中 / 完了）。会話画面から担当者として回答（AI による回答の下書きあり） |
| 注文 | 注文・商品データの一覧・詳細・JSON の取り込み |
| ナレッジベース | FAQ・商品・店舗情報の閲覧、公式サイトからの再取得、FAQ の手動登録（追加・上書き・非表示）、改善候補（👎 の回答・答えられなかった質問） |
| AI モデル設定 | API キー・エンドポイントの設定と接続テスト、利用状況・費用（推定、米ドル） |
| メール通知 | お問い合わせが届いたときに管理者へ送るメールの設定（通知先・テストメール・送信履歴） |
| 楽天問い合わせ | 楽天市場の問い合わせ（R-Messe）を楽天 RMS の API で取得して表示し、担当者が回答を楽天に送る（「AI で下書き」で大まかな下書きも作れる）（v17。認証情報が無い開発環境ではデモの問い合わせ） |
| Amazon 問い合わせ | Amazon の購入者メッセージを、Amazon が転送するメールから取得して表示し、担当者の回答をメールで Amazon の中継アドレスに送る（「AI で下書き」あり）。Amazon には購入者メッセージを読む・返信する API が無いため（v18。メール未設定の開発環境ではデモのメッセージ） |

- AI モデル未接続でもルールエンジンだけで動作します（公式 FAQ の原文・商品カードを表示）
- AI モデル接続時は、ナレッジベースをもとにお客様の言語で回答します
- 有人対応（返品・クレーム・健康相談・返金・お客様の希望）と答えられない質問には、チャット内のお問い合わせフォームを出します。担当者は管理画面から後で回答し、回答はお客様の同じチャットに表示されます（v15）。SMTP を設定すると、管理者にお問い合わせを、メールアドレスを書いたお客様に「回答が届きました」をメールで知らせます

## クイックスタート（Windows）

1. **`start.bat`** をダブルクリック（初回は Python 環境と依存パッケージを自動で準備）
2. ブラウザで開く
   - お客様画面：http://localhost:8000
   - 管理画面：http://localhost:8000/admin
3. 管理画面のログイン
   - ユーザー名：`admin`
   - パスワード：初回起動時に自動生成。コマンドウィンドウと `backend/data/admin_password.txt` に表示されます
4. （任意）管理画面 →「AI モデル設定」で Claude の API キーを登録すると、AI による回答が有効になります

コマンドウィンドウを閉じるとサーバーが停止します。前提：Python 3.10 以上。

## ドキュメント

| ドキュメント | 内容 |
|---|---|
| [docs/architecture.md](docs/architecture.md) | システム構成、メッセージ処理の流れ、データモデル、ディレクトリ構成 |
| [docs/classification-requirements.md](docs/classification-requirements.md) | 問い合わせ分類の要件定義（10 分類・判定ルール・管理画面の絞り込み） |
| [docs/classification-and-rules.md](docs/classification-and-rules.md) | 自動回答するか有人対応にするかの判定ルール |
| [docs/rakuten-inquiry-requirements.md](docs/rakuten-inquiry-requirements.md) | 楽天の問い合わせ（R-Messe）を API で取り込み、管理画面で分析・回答の下書きをする機能の要件定義（中国語。v17 で取得・人による回答を実装。分析・AI 下書きは未実装） |
| [docs/member-requirements.md](docs/member-requirements.md) | 会員／非会員で表示を分ける機能（EC-CUBE のログイン状態を署名トークンで受け取り、会員はメール入力なしで注文照会・ようこそメッセージに呼び名）の要件定義（中国語。v19 で第 1 期を実装、EC-CUBE 側はデモ） |
| [docs/rakuten-inquiry-operation.md](docs/rakuten-inquiry-operation.md) | 楽天問い合わせタブの操作説明（できること・毎日の流れ・設定・ライセンスキーの更新・困ったとき）。手順書の元資料 |
| [docs/amazon-inquiry-operation.md](docs/amazon-inquiry-operation.md) | Amazon 問い合わせタブの操作説明（仕組み・毎日の流れ・Amazon のルール・メールの設定・困ったとき）。手順書の元資料 |
| [docs/knowledge-base.md](docs/knowledge-base.md) | ナレッジベースの取得（クローラー）、検索の仕組み、更新方法 |
| [docs/api.md](docs/api.md) | API リファレンス（公開 API・管理 API） |
| [docs/configuration.md](docs/configuration.md) | 環境変数・設定ファイル |
| [docs/development.md](docs/development.md) | ローカル開発、機能の拡張方法 |
| [docs/deployment.md](docs/deployment.md) | Alibaba Cloud（東京リージョン）へのデプロイと運用 |
| [docs/security.md](docs/security.md) | セキュリティ対策、個人情報の取り扱い、既知の制限 |
| [docs/widget.md](docs/widget.md) | EC サイトへのチャットウィジェットの埋め込み |
| [docs/mail-notification.md](docs/mail-notification.md) | 有人対応のメール通知の設定手順（Google Workspace） |
| [docs/TODO.md](docs/TODO.md) | 商用化に向けた課題一覧（中国語） |
| [docs/bug-list.md](docs/bug-list.md) | バグ・セキュリティ検査の結果と対応状況（中国語） |
| `docs/improvements*.md` | 各バージョンの変更記録（中国語。最新は [v19：会員 / ゲストの区別（第 1 期）](docs/improvements-v19.md)、[v18：Amazon の問い合わせタブ](docs/improvements-v18.md)、[v17：楽天の問い合わせタブ](docs/improvements-v17.md)、[v16：担当者の回答の AI 下書き](docs/improvements-v16.md)、[v15：チャット内のお問い合わせフォームと担当者の回答](docs/improvements-v15.md)、[v14：注文番号の誤りをその場で案内](docs/improvements-v14.md)、[v13：有人対応のメール通知](docs/improvements-v13.md)） |

## 技術スタック

- フロントエンド：HTML / CSS / JavaScript（フレームワーク・ビルド不要）
- バックエンド：Python 3.12、FastAPI、uvicorn、SQLite
- AI：Claude API（`claude-haiku-5-5`、Anthropic 公式 Python SDK。モデル ID は `backend/agent.py` の `MODEL` で変更）
- メール通知：SMTP（Python 標準の `smtplib`。Google Workspace など）
- クローラー：urllib + Beautiful Soup
- 本番環境：Ubuntu、Nginx、systemd、Let's Encrypt

## 注意事項

- 注文データは DB に保存します。開発環境ではデモ用の注文（100001〜100004）が入ります。実運用では店舗の注文システムからの取り込み・連携が必要です（返金はチャットでは扱わず、お問い合わせフォームへ案内）
- ナレッジベースは第三者（いいもの本舗）のサイトの内容です。デモ以外で利用する場合は、事前に権利者の許諾を得てください
