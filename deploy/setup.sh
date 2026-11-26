#!/usr/bin/env bash
# ============================================================
# AI カスタマーサポート サーバー構築スクリプト
#
# 対応 OS：
#   - Ubuntu 22.04 / 24.04（推奨）
#   - Alibaba Cloud Linux 3、CentOS Stream / Rocky / AlmaLinux 8・9（dnf 系）
#
# 使い方（プロジェクトをサーバーにアップロードしたディレクトリで実行）：
#   sudo bash deploy/setup.sh support.example.com admin@example.com
#     第 1 引数：ドメイン（省略すると HTTPS 設定をスキップ。IP で動作確認のみ）
#     第 2 引数：Let's Encrypt の通知用メールアドレス
#
# 何度実行しても安全（コードの更新にも使える）。データと /etc/ai-support.env は上書きしない。
# ============================================================
set -euo pipefail

DOMAIN="${1:-}"
EMAIL="${2:-}"
APP_DIR=/opt/ai-support
APP_USER=aisupport
ENV_FILE=/etc/ai-support.env
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"

if [ "$(id -u)" -ne 0 ]; then
  echo "root 権限で実行してください：sudo bash deploy/setup.sh <ドメイン> <メール>"; exit 1
fi

OS_NAME="$(grep -E '^PRETTY_NAME=' /etc/os-release 2>/dev/null | cut -d= -f2- | tr -d '"' || uname -s)"
echo "OS：$OS_NAME"

# ------------------------------------------------------------
# OS ごとの違い
# ------------------------------------------------------------
if command -v apt-get >/dev/null 2>&1; then
  FAMILY=debian
  PYTHON=python3
  NGINX_CONF=/etc/nginx/sites-available/ai-support.conf
elif command -v dnf >/dev/null 2>&1; then
  FAMILY=rhel
  PYTHON=python3.11
  NGINX_CONF=/etc/nginx/conf.d/ai-support.conf
else
  echo "❌ 未対応の OS です（apt-get / dnf がありません）：$OS_NAME"
  echo "   Alibaba Cloud コンソールの「システムの再初期化」で Ubuntu 22.04 を選択してください。"
  exit 1
fi

# ------------------------------------------------------------
# 低メモリ（2GB 未満）サーバー向けの準備
#   パッケージのインストール中にメモリ不足で強制終了されるのを防ぐため、2GB の swap を用意して有効化する
# ------------------------------------------------------------
MEM_MB="$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)"
swapfile_active() { swapon --show=NAME --noheadings 2>/dev/null | grep -qx /swapfile; }
make_swapfile() {   # $1 = fallocate | dd
  rm -f /swapfile
  if [ "$1" = fallocate ]; then fallocate -l 2G /swapfile; else dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none; fi
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
}

if [ "$MEM_MB" -lt 2000 ]; then
  OTHER_SWAP_MB="$(swapon --show=NAME,SIZE --bytes --noheadings 2>/dev/null | awk '$1 != "/swapfile" {s += $2} END {print int(s/1048576)}' || echo 0)"
  if [ "${OTHER_SWAP_MB:-0}" -lt 1000 ] && ! swapfile_active; then
    echo "==> メモリ ${MEM_MB}MB のため、2GB の swap を有効化します"
    if [ -f /swapfile ]; then chmod 600 /swapfile; mkswap /swapfile >/dev/null 2>&1 || true; fi
    [ -f /swapfile ] || make_swapfile fallocate 2>/dev/null || make_swapfile dd
    # fallocate で作ったファイルを swap にできないファイルシステムもあるので、失敗したら dd で作り直す
    swapon /swapfile 2>/dev/null || { make_swapfile dd; swapon /swapfile; }
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  fi
  # 物理メモリを優先して使い、swap は不足時のみ使う
  echo 'vm.swappiness=10' > /etc/sysctl.d/99-ai-support-swap.conf
  sysctl -q -p /etc/sysctl.d/99-ai-support-swap.conf || true
fi

# ログ（journald）がディスクとメモリを圧迫しないよう上限を設定
mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=100M\nRuntimeMaxUse=30M\n' > /etc/systemd/journald.conf.d/ai-support.conf
systemctl restart systemd-journald || true

echo "    メモリの状況："
free -m | sed 's/^/    /'

echo "==> 1/7 パッケージをインストール（$FAMILY）"
if [ "$FAMILY" = debian ]; then
  apt-get update -q
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q \
    python3 python3-venv nginx sqlite3 rsync openssl curl cron certbot python3-certbot-nginx
  CERTBOT=certbot
else
  rc=0
  dnf install -y -q --setopt=install_weak_deps=False \
    python3.11 python3.11-pip nginx sqlite rsync openssl curl tar cronie || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "❌ パッケージのインストールに失敗しました（終了コード $rc）"
    if [ "$rc" -eq 137 ]; then
      echo "   メモリ不足で強制終了されました。'free -h' でメモリと swap を確認してください。"
    else
      echo "   python3.11 が見つからない場合は OS が古い可能性があります。"
      echo "   Alibaba Cloud Linux 3 以降、または Ubuntu 22.04 を使用してください。"
    fi
    exit 1
  fi
  systemctl enable --now crond >/dev/null 2>&1 || true
  # certbot は公式手順どおり専用の Python 環境に入れる（EPEL 不要）
  if [ ! -x /opt/certbot/bin/certbot ]; then
    "$PYTHON" -m venv /opt/certbot
    /opt/certbot/bin/pip install -q --upgrade pip
    /opt/certbot/bin/pip install -q certbot certbot-nginx
  fi
  ln -sf /opt/certbot/bin/certbot /usr/local/bin/certbot
  CERTBOT=/opt/certbot/bin/certbot
  # 証明書の自動更新（apt 版の certbot はタイマーを自動登録するが、pip 版は自分で登録する）
  echo "17 3,15 * * * root $CERTBOT renew -q --deploy-hook 'systemctl reload nginx'" > /etc/cron.d/certbot-renew
  # SELinux が有効な場合、Nginx からアプリ（127.0.0.1:8000）への接続を許可
  if command -v getenforce >/dev/null 2>&1 && [ "$(getenforce)" = "Enforcing" ]; then
    setsebool -P httpd_can_network_connect 1
  fi
  # firewalld が動いている場合は HTTP / HTTPS を開ける
  if systemctl is-active --quiet firewalld; then
    firewall-cmd --permanent --add-service=http --add-service=https >/dev/null
    firewall-cmd --reload >/dev/null
  fi
fi
"$PYTHON" -c 'import sys; assert sys.version_info >= (3, 10), sys.version' || {
  echo "❌ Python 3.10 以上が必要です"; exit 1; }

echo "==> 2/7 実行ユーザーとアプリを配置（$APP_DIR）"
id -u "$APP_USER" >/dev/null 2>&1 || useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
mkdir -p "$APP_DIR"
rsync -a --delete \
  --exclude '.git' --exclude '.venv' --exclude '__pycache__' \
  --exclude 'backend/data/' --exclude 'backend/.env' \
  "$SRC_DIR/" "$APP_DIR/"
mkdir -p "$APP_DIR/backend/data"
# 初回のみ、手元で取得済みのナレッジベースがあればコピー
if [ ! -f "$APP_DIR/backend/data/knowledge.json" ] && [ -f "$SRC_DIR/backend/data/knowledge.json" ]; then
  cp "$SRC_DIR/backend/data/knowledge.json" "$APP_DIR/backend/data/"
fi
chown -R root:root "$APP_DIR"
chown -R "$APP_USER:$APP_USER" "$APP_DIR/backend/data"
chmod 750 "$APP_DIR/backend/data"

echo "==> 3/7 Python 環境を作成"
[ -x "$APP_DIR/backend/.venv/bin/python" ] || "$PYTHON" -m venv "$APP_DIR/backend/.venv"
"$APP_DIR/backend/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/backend/.venv/bin/pip" install -q -r "$APP_DIR/backend/requirements.txt"

echo "==> 4/7 環境変数ファイル（$ENV_FILE）"
if [ ! -f "$ENV_FILE" ]; then
  cp "$APP_DIR/deploy/ai-support.env.example" "$ENV_FILE"
  ADMIN_PW="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 20)"
  SECRET="$(openssl rand -hex 32)"
  sed -i "s|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=${ADMIN_PW}|; s|^SECRET_KEY=.*|SECRET_KEY=${SECRET}|" "$ENV_FILE"
  chown root:root "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "    作成しました。管理画面のパスワード：${ADMIN_PW}"
  echo "    ※ ANTHROPIC_API_KEY を設定してください：sudo nano $ENV_FILE"
else
  echo "    既存のファイルを使用します"
fi

echo "==> 5/7 systemd サービスを登録"
cp "$APP_DIR/deploy/ai-support.service" /etc/systemd/system/ai-support.service
systemctl daemon-reload
systemctl enable ai-support >/dev/null
systemctl restart ai-support

echo "==> 6/7 Nginx を設定"
SERVER_NAME="${DOMAIN:-_}"
sed "s|__DOMAIN__|${SERVER_NAME}|g" "$APP_DIR/deploy/nginx-ai-support.conf" > "$NGINX_CONF"
if [ "$FAMILY" = debian ]; then
  ln -sf "$NGINX_CONF" /etc/nginx/sites-enabled/ai-support.conf
  rm -f /etc/nginx/sites-enabled/default
else
  # dnf 系は nginx.conf 内に既定のサーバー（default_server）があるので無効化し、このアプリを既定にする
  sed -i 's/ default_server//g' /etc/nginx/nginx.conf
  sed -i 's/listen 80;/listen 80 default_server;/; s/listen \[::\]:80;/listen [::]:80 default_server;/' "$NGINX_CONF"
fi
nginx -t
systemctl enable nginx >/dev/null
systemctl restart nginx

if [ -n "$DOMAIN" ] && [ -n "$EMAIL" ]; then
  if [ ! -d "/etc/letsencrypt/live/$DOMAIN" ]; then
    echo "    HTTPS 証明書を取得（Let's Encrypt）"
    "$CERTBOT" --nginx -d "$DOMAIN" -m "$EMAIL" --agree-tos --redirect -n
  else
    # 2 回目以降は Nginx 設定が上書きされるため、既存の証明書で HTTPS 設定を再適用
    "$CERTBOT" --nginx -d "$DOMAIN" --reinstall --redirect -n
  fi
else
  echo "    ドメイン未指定のため HTTPS 設定をスキップ（本番公開前に必ず HTTPS を設定してください）"
fi

echo "==> 7/7 ナレッジベースと毎日のバックアップ"
if [ ! -f "$APP_DIR/backend/data/knowledge.json" ]; then
  sudo -u "$APP_USER" env PYTHONIOENCODING=utf-8 "$APP_DIR/backend/.venv/bin/python" "$APP_DIR/backend/crawler.py"
fi
chmod +x "$APP_DIR/deploy/backup.sh"
echo "0 3 * * * root $APP_DIR/deploy/backup.sh >> /var/log/ai-support-backup.log 2>&1" > /etc/cron.d/ai-support-backup

# 起動を待つ（低メモリのサーバーでは Python の読み込みに十数秒かかることがある）
echo "    アプリの起動を待っています（最大 60 秒）…"
STARTED=0
for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8000/api/status >/dev/null 2>&1; then STARTED=1; break; fi
  sleep 2
done
if [ "$STARTED" -eq 1 ]; then
  echo
  echo "✅ 構築完了"
  echo "   お客様画面：http${DOMAIN:+s}://${DOMAIN:-<サーバーのIP>}/"
  echo "   管理画面　：http${DOMAIN:+s}://${DOMAIN:-<サーバーのIP>}/admin  （ユーザー名とパスワードは $ENV_FILE を参照）"
  grep -q '^ANTHROPIC_API_KEY=.\+' "$ENV_FILE" || echo "   ⚠ ANTHROPIC_API_KEY が未設定です。設定後に sudo systemctl restart ai-support を実行してください"
else
  echo "❌ 60 秒待ってもアプリが応答しません。サービスの状態とログ："
  systemctl status ai-support --no-pager -l | head -n 15 || true
  echo "---- 直近のログ ----"
  journalctl -u ai-support -n 40 --no-pager || true
  exit 1
fi
