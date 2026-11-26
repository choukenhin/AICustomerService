#!/usr/bin/env bash
# ============================================================
# 毎日のバックアップ（cron から実行。setup.sh が /etc/cron.d/ai-support-backup に登録）
#   - SQLite をオンラインバックアップ（稼働中でも安全）して gzip 圧縮
#   - 14 日より古いバックアップは削除
#   - /etc/ai-support.env に OSS_BUCKET があれば ossutil で OSS にもアップロード
# ============================================================
set -euo pipefail

DB=/opt/ai-support/backend/data/app.db
DEST=/var/backups/ai-support
KEEP_DAYS=14
STAMP="$(date +%Y%m%d-%H%M%S)"

OSS_BUCKET="$(grep -E '^OSS_BUCKET=' /etc/ai-support.env 2>/dev/null | cut -d= -f2- || true)"

mkdir -p "$DEST"
chmod 700 "$DEST"
sqlite3 "$DB" ".backup '$DEST/app-$STAMP.db'"
gzip "$DEST/app-$STAMP.db"
cp /opt/ai-support/backend/data/knowledge.json "$DEST/knowledge-$STAMP.json" 2>/dev/null || true
find "$DEST" -type f -mtime +"$KEEP_DAYS" -delete

if [ -n "$OSS_BUCKET" ] && command -v ossutil >/dev/null 2>&1; then
  ossutil cp "$DEST/app-$STAMP.db.gz" "$OSS_BUCKET/app-$STAMP.db.gz"
fi
echo "$(date '+%F %T') バックアップ完了：$DEST/app-$STAMP.db.gz"
