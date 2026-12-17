#!/usr/bin/env bash
# 운영 기록 매일 백업을 cron 에 건다(한 번만 실행, 다시 실행해도 중복 안 됨).
# 서버 시계는 중국 표준시(UTC+8)라 03:30 = 한국 시간 04:30.
set -euo pipefail
cd "$(dirname "$0")"
chmod +x backup.sh
LINE="30 3 * * * $PWD/backup.sh >> $HOME/backups/backup.log 2>&1"
mkdir -p "$HOME/backups" && chmod 700 "$HOME/backups"
OLD=$(crontab -l 2>/dev/null | grep -v "/zabbix/backup.sh" || true)   # 처음엔 crontab 이 없어 실패하므로 무시
printf "%s\n%s\n" "$OLD" "$LINE" | sed "/^$/d" | crontab -
echo "걸었음: $LINE"
