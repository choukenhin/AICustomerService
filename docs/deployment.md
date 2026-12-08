# デプロイと運用（Alibaba Cloud 東京リージョン）

## 構成

```
お客様・管理者のブラウザ
      │ HTTPS（443）
      ▼
Alibaba Cloud Simple Application Server（東京、Ubuntu 22.04、2 vCPU / 2 GB）
  ├ Nginx：HTTPS（Let's Encrypt）、レート制限、セキュリティヘッダー
  ├ uvicorn + FastAPI：systemd で常駐（127.0.0.1:8000、自動再起動）
  ├ SQLite・ナレッジベース：/opt/ai-support/backend/data/
  └ 毎日のバックアップ：/var/backups/ai-support/（任意で OSS にも保存）
      │
      ▼
Claude API（api.anthropic.com）
```

### 東京リージョンを選ぶ理由
| | 日本（東京） | 中国本土 |
|---|---|---|
| Claude API | 利用可能 | 利用不可 |
| ICP 備案 | 不要 | 必要 |
| 日本のお客様からの速度 | 速い | 遅い |

## デプロイ用ファイル（`deploy/`）

| ファイル | サーバー上の配置先 | 内容 |
|---|---|---|
| `setup.sh` | — | 構築スクリプト（パッケージ導入・配置・systemd・Nginx・HTTPS・バックアップ）。何度実行しても安全 |
| `ai-support.service` | `/etc/systemd/system/` | systemd ユニット（専用ユーザーで実行、書き込みはデータディレクトリのみ） |
| `nginx-ai-support.conf` | `/etc/nginx/sites-available/` | Nginx 設定（レート制限・タイムアウト・管理画面の IP 制限例） |
| `ai-support.env.example` | `/etc/ai-support.env` | 環境変数のテンプレート（→ [configuration.md](configuration.md)） |
| `backup.sh` | cron（毎日 3:00） | SQLite のバックアップ（14 日分保持、任意で OSS へ） |

## 初回デプロイ

### 1. サーバーを購入する
1. Alibaba Cloud コンソール →「Simple Application Server」→ インスタンスを作成
2. リージョン：**日本（東京）**
3. イメージ：**Ubuntu 22.04**（または 24.04）を推奨。Alibaba Cloud Linux 3 / CentOS Stream 8・9 にも対応（`setup.sh` が自動判別）
4. プラン：2 GB メモリを推奨。1 GB でもデモ・小規模利用は可能
   - 通常時の使用量は約 400〜550 MB（OS と Alibaba Cloud のエージェントを含む）
   - メモリ 2 GB 未満の場合、`setup.sh` が自動で 2 GB の swap を作成・有効化し、`vm.swappiness=10`、ログ容量の上限（100 MB）、アプリの OOM 優先度の引き下げを設定します
   - インストール（dnf / apt）はメモリを多く使うため、swap が有効になっていることを確認してから実行してください（`free -h`）

### 2. ファイアウォールを設定する
| ポート | 許可元 | 用途 |
|---|---|---|
| 22 | **自分の IP のみ** | SSH |
| 80 | すべて | HTTP（HTTPS へのリダイレクト、証明書の発行） |
| 443 | すべて | HTTPS |

8000 番ポートは開けません（アプリは 127.0.0.1 でのみ待ち受け）。

### 3. ドメインを設定する
Alibaba Cloud DNS などで A レコードを作成します：`support.example.com → サーバーの IP`

### 4. コードをアップロードする
推奨：プライベート Git リポジトリに push し、サーバーで `git clone`。
WinSCP などでフォルダごとアップロードしても構いません。**次のものはアップロードしないでください**（`.gitignore` で除外済み）：
- `backend/.venv/`
- `backend/data/app.db`、`admin_password.txt`、`secret_key`（ローカルのテストデータ・秘密情報）
- `backend/.env`

`backend/data/knowledge.json` はアップロードして構いません（ない場合はサーバーで自動取得）。

本番（`APP_ENV=production`）ではデモ用の注文は投入されません。実際の注文データは、起動後に管理画面「注文」タブの「JSON を取り込む」から投入します（形式は [api.md](api.md)）。注文データには個人情報（メールアドレス）が含まれるため、`app.db` のバックアップも同様に管理してください。

### 5. 構築スクリプトを実行する
```bash
cd ~/AICustomerService          # アップロードした場所
sudo bash deploy/setup.sh support.example.com you@example.com
```
- 第 1 引数：ドメイン（省略すると HTTPS を設定せず、IP アドレスでの動作確認のみ）
- 第 2 引数：Let's Encrypt の通知用メールアドレス

画面に表示される**管理画面のパスワード**を控えてください（`/etc/ai-support.env` にも記載）。

### 6. API キーを設定する
```bash
sudo nano /etc/ai-support.env          # ANTHROPIC_API_KEY=sk-ant-... を記入
sudo systemctl restart ai-support
```

### 7. 動作を確認する
- [ ] `https://support.example.com/` でチャットできる
- [ ] `https://support.example.com/admin` でログイン画面が表示され、ログインできる
- [ ] ログインせずに `https://support.example.com/api/admin/settings` を開くと 401 になる
- [ ] 管理画面の「AI モデル設定」で「接続テスト」が成功する
- [ ] `http://` でアクセスすると `https://` にリダイレクトされる

### 8. 推奨設定
- Simple Application Server の**自動スナップショット**を有効化
- CloudMonitor で CPU・ディスク使用率・死活監視のアラートを設定
- Anthropic Console で**月間の利用上限（Spend limit）**を設定
- 管理画面を社内からのみ使う場合は、`deploy/nginx-ai-support.conf` の IP 制限のコメントを外して `setup.sh` を再実行

### 9. 有人対応のメール通知を設定する（任意）
`/etc/ai-support.env` に `SMTP_HOST` などを設定して再起動し、管理画面の「メール通知」タブでテストメールを送ってから通知先を保存します。手順は [mail-notification.md](mail-notification.md) の「本番サーバー（阿里雲）」を参照してください。阿里雲は 25 番ポートが使えないため、587 か 465 を使います。

### 10. EC サイトにチャットウィジェットを置く（任意）
`/etc/ai-support.env` の `EMBED_ALLOWED_ORIGINS` に EC サイトのオリジンを設定して `sudo systemctl restart ai-support` を実行し、EC サイトの共通フッターに `<script src="https://<ドメイン>/js/widget.js" async></script>` を追加します。詳細は `widget.md` を参照してください。

### 11. チャット内のお問い合わせフォーム（v15）を使う前の確認
担当者の回答をチャットに表示する機能（[improvements-v15.md](improvements-v15.md)）を本番で使う前に、次を確認してください。

1. **お客様への「回答が届きました」メールには、SMTP と `PUBLIC_BASE_URL` の両方が必要**
   - どちらかが未設定だと、お知らせメールは送られません（管理画面で回答したときに「メール送信が未設定のため…」と表示されます）。回答はチャットには表示されます
   - お客様のメールボックスに届くよう、送信元ドメインの **SPF・DKIM** を設定してください（未設定だと迷惑メールに振り分けられやすくなります）。Google Workspace は管理コンソールの「アプリ」→「Google Workspace」→「Gmail」→「メールの認証」。手順は [mail-notification.md](mail-notification.md)
2. **メールアドレスを書かなかったお客様には、回答が届かないことがある**
   - 回答は、同じブラウザでチャットを開いたときにだけ表示されます。次の場合は見られません：別の端末・別のブラウザで開いた、ブラウザのデータを消した、プライベート（シークレット）モードだった、EC サイトに戻ってこない
   - EC サイトに埋め込んだチャット（iframe）の保存データは、ブラウザによって制限・削除されることがあります（例：Safari は一定期間操作の無いサイトのデータを消す）。この挙動は実機では確認していません
   - 会話を開けるのは最後のやり取り・回答から 14 日（`INQUIRY_RESUME_DAYS`）です。それより遅い回答はお客様が見られないので、早めに回答してください
3. **更新後は必ず再起動する**
   - 起動時に DB が自動で更新されます（`tickets` に列を追加、`resume_tokens` 表を作成）。念のため、更新前に `app.db` をバックアップしてください（`deploy/backup.sh`）
   - 古いプロセスが残っていると、古いコードのまま動きます：`sudo systemctl restart ai-support`
4. **画面で一通り試す**（自動テストはサーバー側だけで、画面の操作は確認していません）
   1. お客様画面で答えられない質問をして、フォームを送信する（メールアドレスあり・なしの両方）
   2. 管理画面の会話画面で「担当者として回答」から回答する
   3. お客様画面に 30 秒以内に「担当者より」の回答が表示されることを確認する
   4. タブを閉じて開き直し、会話と回答が残っていることを確認する。メールアドレスを書いた場合は、お知らせメールのリンクから会話が開けることも確認する

## 運用

| 作業 | 方法 |
|---|---|
| ログを見る | `sudo journalctl -u ai-support -f` |
| 再起動 | `sudo systemctl restart ai-support` |
| コードを更新する | `git pull` → `sudo bash deploy/setup.sh support.example.com you@example.com`（データと `/etc/ai-support.env` は保持） |
| 設定を変える | `/etc/ai-support.env` を編集 → `sudo systemctl restart ai-support` |
| パスワードを変える | `ADMIN_PASSWORD` を変更して再起動（既存のログインは無効化） |
| ナレッジベースを更新する | 管理画面 →「ナレッジベース」→「公式サイトから再取得」 |
| AI の利用状況を見る | 管理画面 →「AI モデル設定」の「本日の AI 回答数 / 上限」と「利用状況・費用（推定）」（日別・モデル別の推定費用）。正確な請求額は Anthropic Console |
| 有人対応の通知を確認する | 管理画面 →「メール通知」の「最近の送信」（送信待ち・送信済み・失敗と失敗の理由） |
| バックアップ | 毎日 3:00 に自動実行。ログは `/var/log/ai-support-backup.log` |

### バックアップからの復元
```bash
sudo systemctl stop ai-support
cd /opt/ai-support/backend/data
sudo rm -f app.db-wal app.db-shm
sudo sh -c 'gunzip -c /var/backups/ai-support/app-YYYYMMDD-HHMMSS.db.gz > app.db'
sudo chown aisupport:aisupport app.db
sudo systemctl start ai-support
```

## トラブルシューティング

| 症状 | 確認すること |
|---|---|
| `apt-get: command not found` | 古い `setup.sh` を実行している。最新のプロジェクトを再アップロードする（現在の `setup.sh` は Alibaba Cloud Linux 3 などの dnf 系にも対応） |
| インストール中に `Killed` と表示される | メモリ不足。2GB の swap を作成してから再実行（現在の `setup.sh` はメモリ 2GB 未満なら自動で作成） |
| 「未対応の OS」「python3.11 が見つからない」 | Alibaba Cloud Linux 2 / CentOS 7 などの古い OS。コンソールの「システムの再初期化」で Ubuntu 22.04 に変更し、手元の PC で `ssh-keygen -R <IP>` を実行してから再度アップロード |
| 502 Bad Gateway | アプリが起動しているか：`sudo systemctl status ai-support`、`sudo journalctl -u ai-support -n 50` |
| AI が回答しない | 管理画面の「接続テスト」のエラー内容。`ANTHROPIC_API_KEY` の設定と再起動。本日の上限に達していないか |
| 有人対応の通知メールが届かない | 「メール通知」タブの警告と「最近の送信」の失敗理由。「テストメール送信」の結果。`SMTP_HOST` などの設定と再起動。認証エラーならアプリ パスワード、接続できないならポート（25 番は使えない。587 / 465）、迷惑メールフォルダ・Google Workspace の送信制限 |
| 通知メールにリンクが入らない | `PUBLIC_BASE_URL` の設定（例：`https://support.example.com`）と再起動 |
| お客様に「回答が届きました」のメールが届かない（v15） | お客様がフォームにメールアドレスを書いたか（チケットの「メール通知あり」）。`SMTP_HOST` と `PUBLIC_BASE_URL` の両方の設定。「メール通知」タブの「最近の送信」（アドレスは伏せ字）。迷惑メールフォルダ・送信元ドメインの SPF / DKIM。同じチケットへのお知らせは 30 分に 1 通 |
| お客様に担当者の回答が表示されない（v15） | 回答から 14 日以内か。お客様が同じブラウザで開いているか（別の端末・データの消去・プライベートモードでは見られない）。お知らせメールのリンクの期限（14 日） |
| 「リクエストが多すぎます」と表示される | レート制限。`CHAT_RATE_PER_MIN` / `LLM_DAILY_LIMIT` の値、Nginx の `limit_req_zone` |
| ログインしてもログイン画面に戻る | ブラウザの Cookie が有効か。時刻のずれ（`timedatectl`） |
| HTTPS 証明書の取得に失敗する | DNS の A レコードがサーバーの IP を指しているか、80 番ポートが開いているか |
| ナレッジベースの再取得がタイムアウトする | Nginx の `proxy_read_timeout`（300 秒）、サーバーから iimono.co.jp に接続できるか |

## 将来の拡張

アクセスが増えた場合は次の構成に移行します。
- Simple Application Server → ECS ＋ SLB（負荷分散）
- SQLite → ApsaraDB RDS（MySQL / PostgreSQL）
- レート制限 → Redis（ワーカーを複数にできるようにする）
- API キー → KMS（Secrets Manager）
- ログ → SLS（Log Service）
