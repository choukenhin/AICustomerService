# メール通知の設定手順

次の 2 種類のメールを送る機能の設定手順です。

1. **管理者への通知**（v13）：お客様がチャット内のお問い合わせフォームを送信したとき（v15。以前は有人対応になった時点）
   - メールに入るのは理由・日時・受付番号・管理画面へのリンクだけです。会話の本文やお客様のメールアドレスは入りません
2. **お客様への回答のお知らせ**（v15）：担当者が管理画面から回答したとき、フォームにメールアドレスを書いたお客様にだけ「回答が届きました」と会話を開くリンク（14 日間有効）を送ります
   - 回答の内容は書きません。お客様の操作だけでは送られません（受付の確認メールも送りません）
   - 送るには `PUBLIC_BASE_URL`（リンクの URL）も必要です。お客様のメールボックスに届くよう、送信元ドメインの SPF・DKIM を設定してください（Google Workspace なら管理コンソールの「Gmail」→「メールの認証」）

設定しない場合、メールは送られません。担当者の回答はチャットには表示されます（お客様が同じブラウザで開いたとき）。

管理画面の「メール通知」タブに次の警告が出ている場合は、この手順で設定してください。

> 送信サーバーが設定されていないため、通知は送られません。サーバーの環境変数 SMTP_HOST・SMTP_USER・SMTP_PASSWORD などを設定してください（宛先の保存はできます）。

設定は 3 段階です：① Google 側で送信用のパスワードを用意する → ② 設定ファイルに書いて再起動する → ③ 管理画面でテストする。以下は Google Workspace（アプリ パスワード）の例です。

## ① Google 側の準備（最初に 1 回だけ）

1. **送信用のアカウントを用意する**
   - 通知専用のアカウント（例：`notify@会社のドメイン`）を作るのがおすすめです。Workspace の管理者が https://admin.google.com で作成します
   - 担当者個人のアカウントを使うと、異動やパスワード変更で通知が止まります
2. **2 段階認証プロセスを有効にする**
   - そのアカウントで https://myaccount.google.com にログイン →「セキュリティ」→「2 段階認証プロセス」を有効にする
3. **アプリ パスワードを発行する**
   - https://myaccount.google.com/apppasswords を開く
   - 名前（例：「AI サポート通知」）を入力して「作成」
   - 表示された 16 文字のパスワード（例：`abcd efgh ijkl mnop`）を控える。**空白は除いて**使います。この画面を閉じると二度と表示されません
4. **「アプリ パスワード」が見つからない場合**
   - 2 段階認証プロセスが有効になっていない
   - Workspace の管理者が 2 段階認証プロセス（またはアプリ パスワード）を許可していない → 管理者に https://admin.google.com →「セキュリティ」→「認証」→「2 段階認証プロセス」で「ユーザーが 2 段階認証プロセスを有効にできるようにする」をオンにしてもらう
   - それでも使えない会社の場合は、下の「別の方法：SMTP リレー」を使います

## ② 設定ファイルに書いて再起動する

使う設定は次のとおりです（全項目は [configuration.md](configuration.md)）。

| 項目 | 内容 |
|---|---|
| `SMTP_HOST` | `smtp.gmail.com` |
| `SMTP_PORT` | `587`（阿里雲は 25 番が使えません） |
| `SMTP_USER` | ① の送信用アカウント（例：`notify@会社のドメイン`） |
| `SMTP_PASSWORD` | ① のアプリ パスワード 16 文字（**ログインのパスワードではありません**。空白なし） |
| `NOTIFY_EMAIL_TO` | 通知先の初期値（管理画面でも変更できます。複数はカンマ区切り） |
| `PUBLIC_BASE_URL` | メールに入れる管理画面リンクの URL。ローカルは `http://localhost:8000`、本番は `https://support.example.com` のような正式な URL |

### ローカル（Windows、`start.bat` で起動している場合）

1. プロジェクトのフォルダ（`start.bat` があるフォルダ）で `backend\.env` を開く（無ければ新しく作られます）

   ```powershell
   notepad backend\.env
   ```

2. 次の行を追加して保存する（アドレス・パスワードは自分のものに置き換える）

   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USER=notify@会社のドメイン
   SMTP_PASSWORD=abcdefghijklmnop
   NOTIFY_EMAIL_TO=admin@会社のドメイン
   PUBLIC_BASE_URL=http://localhost:8000
   ```

3. **再起動する**：`start.bat` のコマンドウィンドウを閉じて、もう一度 `start.bat` をダブルクリック
   - `.env` は起動時に 1 回だけ読みます。`--reload` が見ているのは `.py` だけなので、`.env` を変えたら必ず再起動してください

### 本番サーバー（阿里雲）

コードは `/opt/ai-support`、設定は `/etc/ai-support.env` にあります（[deployment.md](deployment.md)）。コマンドはすべてサーバー（Ubuntu）で実行します。

1. **メール通知の入ったコードにする**（v13 より前のコードで動いている場合のみ）
   - Git を使っている場合：手元の PC で変更を push してから、サーバーで次を実行する（データと `/etc/ai-support.env` は保持されます）

     ```bash
     cd /opt/ai-support
     git pull
     sudo bash deploy/setup.sh support.example.com you@example.com
     ```

   - `git pull` はサーバーで今チェックアウトしているブランチを取得します。手元で別のブランチに commit した場合は、そのブランチを main にマージして push するか、サーバー側でそのブランチに切り替えてください
   - WinSCP などでアップロードしている場合は、フォルダを上書きする（`backend/.env`・`backend/data/`・`.venv` はアップロードしない）

2. **SMTP サーバーにつながるか確認する**

   ```bash
   timeout 5 bash -c '</dev/tcp/smtp.gmail.com/587' && echo OK || echo NG
   ```

   - `OK` なら次へ。阿里雲は 25 番が使えないため、587（または 465）を使います
   - `NG` の場合は、阿里雲のコンソールでセキュリティグループの「アウトバウンド」ルールが 587 番を拒否していないか確認する（既定ではすべて許可）

3. **設定ファイルに書く**

   ```bash
   sudo nano /etc/ai-support.env
   ```

   末尾に次を追加し、Ctrl+O → Enter → Ctrl+X で保存する

   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USER=notify@会社のドメイン
   SMTP_PASSWORD=abcdefghijklmnop
   NOTIFY_EMAIL_TO=admin@会社のドメイン
   PUBLIC_BASE_URL=https://support.example.com
   ```

   - `SMTP_USER`・`SMTP_PASSWORD` は ① のアカウントとアプリ パスワード（空白なし）。ローカルの `backend\.env` で動作確認済みなら、同じ値をコピーして構いません
   - `PUBLIC_BASE_URL` は本番の https の URL（`localhost` にしない。メールのリンクが開けなくなります）
   - 同じ項目が既にあれば、追加せずにその行を書き換える

4. **権限を確認して再起動する**

   ```bash
   sudo chmod 600 /etc/ai-support.env
   sudo systemctl restart ai-support
   sudo systemctl status ai-support --no-pager
   sudo journalctl -u ai-support -n 30
   ```

   - `active (running)` になり、ログにエラーが無いことを確認する
   - `/etc/ai-support.env` は起動時にしか読まれません。変更したら必ず再起動してください

5. 下の「③ 管理画面でテストする」を `https://<本番のドメイン>/admin` で行う

送信の失敗はアプリのログにも出ます：`sudo journalctl -u ai-support | grep 通知`

## ③ 管理画面でテストする

1. 管理画面 →「メール通知」タブを開く。警告が消え、「送信サーバー」に `smtp.gmail.com:587` と表示されることを確認
2. 「通知先メールアドレス」に通知先を入力（1 行に 1 件、最大 10 件）
3. 「テストメール送信」を押し、メールが届くことを確認（迷惑メールフォルダも確認）
4. 届いたら「保存」を押す
5. 実際の流れで確認：お客様画面で「担当者と話したい」と送ると、数秒で「【AIサポート】有人対応のお客様がいます（有人対応）」というメールが届く。メールのリンクを開くと、その会話が管理画面に表示される

## うまくいかないとき

| 画面の表示 | 確認すること |
|---|---|
| SMTP の認証に失敗しました | `SMTP_PASSWORD` がアプリ パスワード（ログインのパスワードではない）か。空白を除いたか。`SMTP_USER` がパスワードを発行したアカウントと同じか |
| SMTP サーバーに接続できません／タイムアウト | `SMTP_HOST`・`SMTP_PORT` の書き間違い。社内ネットワークで 587 番が止められていないか |
| 宛先が受け付けられませんでした | 通知先のアドレスの書き間違い。Workspace で社外への送信が制限されていないか |
| 警告が消えない | 再起動していない。ローカルではファイルの場所が `backend\.env` になっているか |
| メールが迷惑メールに入る | 管理コンソールで DKIM 署名を有効にする（「アプリ → Google Workspace → Gmail → メールの認証」） |
| メールにリンクが入らない | `PUBLIC_BASE_URL` を設定して再起動 |

送信の結果は「メール通知」タブの「最近の送信」で確認できます（送信待ち・送信済み・失敗と失敗の理由）。送信に失敗した通知は、1 分後・5 分後に自動で再送します（3 回まで）。

## 別の方法：SMTP リレー（サーバーの IP が固定の場合）

アプリ パスワードを使えない場合や、パスワードを管理したくない場合に使います。

1. Workspace の管理者が https://admin.google.com →「アプリ」→「Google Workspace」→「Gmail」→「ルーティング」→「SMTP リレーサービス」でルールを追加する
   - 許可する送信者：自分のドメインのアドレスのみ
   - 認証：「指定した IP アドレスからのメールのみ受け付ける」にサーバーの公開 IP を登録
   - 「TLS 暗号化を必須にする」をオン
2. 設定ファイルには次を書く（`SMTP_USER`・`SMTP_PASSWORD` は不要）

   ```
   SMTP_HOST=smtp-relay.gmail.com
   SMTP_PORT=587
   NOTIFY_EMAIL_FROM=notify@会社のドメイン
   NOTIFY_EMAIL_TO=admin@会社のドメイン
   PUBLIC_BASE_URL=https://support.example.com
   ```

3. 再起動して、③ と同じようにテストする

ローカルの PC は IP が固定でないことが多いため、この方法は本番サーバー向けです。

## 注意

- `backend/.env` と `/etc/ai-support.env` にはパスワードが入ります。人に渡したり Git にコミットしたりしないでください（`backend/.env` は `.gitignore` 済み。`/etc/ai-support.env` は権限 600）
- アプリ パスワードが漏れた場合は、https://myaccount.google.com/apppasswords で削除し、新しく発行して設定し直してください
- 通知先を変更すると、変更前の通知先にもお知らせのメールが届きます（心当たりがなければ管理画面のパスワードを変更してください）
- 同じ会話からの通知は 30 分に 1 通、全体で 1 日 100 通までです（`NOTIFY_INTERVAL_MINUTES` / `NOTIFY_DAILY_LIMIT` で変更可）
