#!/bin/sh
# Backs up the database to ~/backups and keeps the newest 7. For cron, see docs/DEPLOY.md.
set -eu
umask 077
cd "$(dirname "$0")/.."
folder=$HOME/backups
mkdir -p "$folder"
# Gets its name only when it is complete, so a failed backup never replaces a good one.
docker compose exec -T postgres pg_dump -U taskflow -Fc taskflow > "$folder/unfinished"
file=$folder/taskflow-$(date -u +%Y%m%dT%H%M%SZ).dump
mv "$folder/unfinished" "$file"
cp "$file" "$folder/latest.dump"
ls "$folder"/taskflow-*.dump | sort -r | tail -n +8 | while read -r old; do rm -- "$old"; done
echo "$file"
