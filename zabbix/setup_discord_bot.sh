#!/usr/bin/env bash
# 디스코드 봇 설정. 서버에서 한 번 실행: ./zabbix/setup_discord_bot.sh
# - 봇 토큰은 화면에 안 보이게 입력받아 zabbix/bot.env(600, git 무시)에만 저장한다. 채팅, 레포에는 남기지 않는다.
# - 토큰이 맞는지 디스코드에 확인한 뒤 저장하고, 봇 컨테이너를 띄운다.
# - 다시 실행하면 값을 새로 받아 덮어쓴다.
set -euo pipefail
cd "$(dirname "$0")"

read -rs -p "봇 토큰 붙여넣기 (화면에 안 보임): " TOKEN; echo
[ ${#TOKEN} -ge 50 ] || { echo "토큰이 너무 짧습니다(${#TOKEN}자). 아무것도 바꾸지 않았습니다."; exit 1; }
CODE=$(curl -s -o /tmp/bot-me.json -w "%{http_code}" -m 15 -H "Authorization: Bot $TOKEN" https://discord.com/api/v10/users/@me)
if [ "$CODE" != "200" ]; then rm -f /tmp/bot-me.json; echo "디스코드가 토큰을 거절했습니다(코드 $CODE). 아무것도 바꾸지 않았습니다."; exit 1; fi
echo "토큰 확인: 봇 이름 $(python3 -c "import json;d=json.load(open('/tmp/bot-me.json'));print(d['username'])")"
rm -f /tmp/bot-me.json

read -r -p "내 디스코드 사용자 ID (숫자): " OWNER
read -r -p "경보 채널 ID (숫자): " CHANNEL
[[ "$OWNER" =~ ^[0-9]{15,21}$ && "$CHANNEL" =~ ^[0-9]{15,21}$ ]] || { echo "ID 는 15~21자리 숫자여야 합니다. 아무것도 바꾸지 않았습니다."; exit 1; }

umask 077
printf 'DISCORD_BOT_TOKEN=%s\nDISCORD_OWNER_ID=%s\nDISCORD_CHANNEL_ID=%s\n' "$TOKEN" "$OWNER" "$CHANNEL" > bot.env
chmod 600 bot.env
unset TOKEN
echo "저장: zabbix/bot.env (600)"

docker compose -f docker-compose.yml --env-file .env --profile bot up -d --build bot
sleep 15
docker compose -f docker-compose.yml --env-file .env --profile bot logs --tail 20 bot | grep -E "접속|오류|Error|error|필요" || true
echo "디스코드 채널에서 '@봇이름 서버 괜찮아?' 라고 물어보세요."
