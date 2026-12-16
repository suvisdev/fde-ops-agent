#!/usr/bin/env bash
# Sentry 읽기 열쇠를 MCP 에 넣는다 (12-16). 실습 서버에서: bash ~/fde-ops-agent/zabbix/setup_sentry_read.sh
# - 열쇠는 화면에 보이지 않게 입력받아 zabbix/mcp.env(git 무시, 600)에만 적는다. 이 스크립트는 열쇠를 출력하지 않는다.
# - Sentry 에서 만들 열쇠: 읽기 권한만(Project: Read, Issue & Event: Read, Organization: Read).
# - 다 넣으면 MCP 를 다시 띄우고, 오류 목록을 한 번 읽어 확인한다.
set -euo pipefail
cd "$(dirname "$0")"
read -rsp "Sentry 읽기 토큰 (입력해도 보이지 않음): " T; echo
[ -n "$T" ] || { echo "빈 값이라 그만둡니다."; exit 1; }
touch mcp.env && chmod 600 mcp.env
grep -v '^SENTRY_READ_TOKEN=' mcp.env > mcp.new.env || true
printf 'SENTRY_READ_TOKEN=%s\n' "$T" >> mcp.new.env
mv mcp.new.env mcp.env && chmod 600 mcp.env
unset T
docker compose -f docker-compose.yml --env-file .env up -d --force-recreate mcp >/dev/null 2>&1
sleep 5
docker compose -f docker-compose.yml --env-file .env exec -T mcp python -c \
  "import zabbix_mcp as z; print(z.get_recent_errors(hours=336)[:600])"
