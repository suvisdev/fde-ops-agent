#!/usr/bin/env bash
# 수리 PR 요청을 켜거나 끈다 (12-16). 실습 서버에서:
#   켜기: bash ~/fde-ops-agent/zabbix/setup_autofix.sh
#   끄기: bash ~/fde-ops-agent/zabbix/setup_autofix.sh off
# - 켜면 Sentry 오류에 코드 담당이 '수리 요청: 예' 라고 쓸 때, 봇이 Mova 저장소의 sentry-autofix.yml 워크플로를 깨운다.
#   워크플로가 고치고 시험한 뒤 초안 PR 을 연다. 머지는 사람만.
# - 필요한 열쇠: GitHub fine-grained 토큰. 저장소 suvisdev.cloud 하나만, 권한은 Actions: Read and write 하나만.
#   (워크플로 실행만 가능. 코드, PR, 이슈를 쓸 수 없다.) 만료일을 꼭 정한다.
# - 열쇠는 화면에 보이지 않게 입력받아 zabbix/bot.env(git 무시, 600)에만 적는다. 이 스크립트는 열쇠를 출력하지 않는다.
set -euo pipefail
cd "$(dirname "$0")"
touch bot.env && chmod 600 bot.env
if [ "${1:-}" = "off" ]; then
  grep -v -e '^AUTOFIX=' -e '^GITHUB_DISPATCH_TOKEN=' bot.env > bot.new.env || true
  mv bot.new.env bot.env && chmod 600 bot.env
  docker compose -f docker-compose.yml --env-file .env --profile bot up -d --force-recreate bot >/dev/null 2>&1
  echo "수리 PR 요청을 껐습니다. 봇은 다시 분석만 합니다."
  exit 0
fi
read -rsp "GitHub 워크플로 실행 토큰 (입력해도 보이지 않음): " T; echo
[ -n "$T" ] || { echo "빈 값이라 그만둡니다."; exit 1; }
REPO=$(grep '^AUTOFIX_REPO=' bot.env | cut -d= -f2- || true); REPO=${REPO:-suvisdev/suvisdev.cloud}
# 열쇠가 워크플로를 볼 수 있는지 먼저 확인한다(실행은 하지 않음)
CODE=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $T" -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/$REPO/actions/workflows/sentry-autofix.yml")
case "$CODE" in
  200) echo "워크플로 sentry-autofix.yml 확인됨." ;;
  404) echo "워크플로를 못 찾았습니다(404). Mova 저장소 main 에 .github/workflows/sentry-autofix.yml 이 먼저 있어야 합니다. 열쇠는 그래도 넣습니다." ;;
  401|403) unset T; echo "열쇠가 거절됐습니다($CODE). 저장소와 Actions 권한을 확인해 주세요. 넣지 않았습니다."; exit 1 ;;
  *) echo "확인 응답 $CODE. 열쇠는 넣습니다." ;;
esac
grep -v -e '^AUTOFIX=' -e '^GITHUB_DISPATCH_TOKEN=' bot.env > bot.new.env || true
printf 'AUTOFIX=pr\nGITHUB_DISPATCH_TOKEN=%s\n' "$T" >> bot.new.env
mv bot.new.env bot.env && chmod 600 bot.env
unset T
docker compose -f docker-compose.yml --env-file .env --profile bot up -d --force-recreate bot >/dev/null 2>&1
sleep 4
docker compose -f docker-compose.yml --env-file .env --profile bot exec -T bot python -c \
  "import autofix as a; print('수리 PR 요청:', '켜짐' if a.enabled() else '꺼짐', '| 대상:', ','.join(sorted(a.SERVICES)), '| 하루', a.PER_DAY, '번')"
