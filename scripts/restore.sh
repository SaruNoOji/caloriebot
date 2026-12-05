#!/usr/bin/env bash
# Restore the bot database from a backup (Linux VPS). Touches only this project's directory.
# Usage:  scripts/restore.sh /path/to/bot-YYYYmmdd-HHMMSS.db.gz
set -euo pipefail

cd "$(dirname "$0")/.."
src="${1:-}"
if [[ -z "$src" || ! -f "$src" ]]; then
  echo "Usage: $0 <backup .db.gz or .db>" >&2
  exit 1
fi

tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
case "$src" in
  *.gz) gunzip -c "$src" > "$tmp" ;;
  *)    cp "$src" "$tmp" ;;
esac

# Integrity check before touching anything
result="$(python3 -c 'import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute("PRAGMA integrity_check").fetchone()[0])' "$tmp")"
if [[ "$result" != "ok" ]]; then
  echo "Backup failed integrity check: $result" >&2
  exit 1
fi
echo "Integrity check: ok"

docker compose stop bot

stamp="$(date +%Y%m%d-%H%M%S)"
mkdir -p data/pre-restore
for f in data/bot.db data/bot.db-wal data/bot.db-shm; do
  if [[ -f "$f" ]]; then mv "$f" "data/pre-restore/$(basename "$f").$stamp"; fi
done
cp "$tmp" data/bot.db
chown 10001:10001 data/bot.db 2>/dev/null || sudo chown 10001:10001 data/bot.db

docker compose start bot
echo "Restored from $src. Previous database saved in data/pre-restore/*.$stamp"
