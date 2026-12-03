# AI カスタマーサポート（いいもの本舗 デモ）

業務用消耗品の通販サイト [いいもの本舗](https://iimono.co.jp/) を題材にした、AI チャットサポートのデモシステムです。
公式サイトから取得した FAQ・商品情報をナレッジベースとし、ルールエンジンと Claude（AI モデル）を組み合わせてお客様の質問に回答します。

## 主な機能

| 画面 | 内容 |
|---|---|
| **お客様画面**（`/`） | チャットウィンドウのみ。日本語・中国語の質問に対応。FAQ 回答、商品案内、注文照会・配送状況（DB の注文データ・本人確認つき）、返品・返金・健康相談などはお問い合わせフォームを案内 |
| **管理画面**（`/admin`、要ログイン） | リアルタイム監視（会話ログ・メッセージごとの分析・処理フロー）、チケット管理、ナレッジベースの閲覧と再取得、AI モデル設定、自動デモ |

- AI モデル未接続でもルールエンジンだけで動作します（公式 FAQ の原文・商品カードを表示）
- AI モデル接続時は、ナレッジベースをもとにお客様の言語で回答します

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
| [docs/human-handover-requirements.md](docs/human-handover-requirements.md) | 有人対応への切り替え（AI → 担当者のリアルタイム対応）の要件定義（**不採用**：v7 で引き継ぎはお問い合わせフォームのみと決定） |
| [docs/knowledge-base.md](docs/knowledge-base.md) | ナレッジベースの取得（クローラー）、検索の仕組み、更新方法 |
| [docs/api.md](docs/api.md) | API リファレンス（公開 API・管理 API） |
| [docs/configuration.md](docs/configuration.md) | 環境変数・設定ファイル |
| [docs/development.md](docs/development.md) | ローカル開発、機能の拡張方法 |
| [docs/deployment.md](docs/deployment.md) | Alibaba Cloud（東京リージョン）へのデプロイと運用 |
| [docs/security.md](docs/security.md) | セキュリティ対策、個人情報の取り扱い、既知の制限 |

## 技術スタック

- フロントエンド：HTML / CSS / JavaScript（フレームワーク・ビルド不要）
- バックエンド：Python 3.12、FastAPI、uvicorn、SQLite
- AI：Claude API（`claude-haiku-5-5`、Anthropic 公式 Python SDK。モデル ID は `backend/agent.py` の `MODEL` で変更）
- クローラー：urllib + Beautiful Soup
- 本番環境：Ubuntu、Nginx、systemd、Let's Encrypt

## 注意事項

- 注文照会・返金はダミーデータです。実運用には店舗の注文システムとの連携が必要です
- ナレッジベースは第三者（いいもの本舗）のサイトの内容です。デモ以外で利用する場合は、事前に権利者の許諾を得てください
