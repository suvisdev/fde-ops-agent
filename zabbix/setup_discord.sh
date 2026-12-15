#!/usr/bin/env bash
# Zabbix 경보를 디스코드로 보내게 설정한다. 서버에서 한 번 실행: ./zabbix/setup_discord.sh
# - 디스코드 웹훅 주소는 화면에 안 보이게 입력받아 Zabbix(Admin 사용자의 알림 수단)에만 저장한다. 파일, 레포, 채팅에는 남기지 않는다.
# - 경고 이상(경고, 보통, 높음, 재난) 경보와 해결 소식을 보낸다.
# - 끝에 시험 경보를 하나 만들었다가 풀어서, 디스코드에 "문제"와 "해결" 두 메시지가 오는지 확인한다.
set -euo pipefail
cd "$(dirname "$0")"
T=$(sed -n 's/^ZABBIX_API_TOKEN=//p' admin.env)  # 관리 토큰 (mcp.env 는 MCP 전용 읽기 토큰)
[ -n "$T" ] || { echo "zabbix/admin.env 에 ZABBIX_API_TOKEN 이 없습니다"; exit 1; }
api() { curl -s -m 20 http://127.0.0.1:8081/api_jsonrpc.php -H "Content-Type: application/json-rpc" -H "Authorization: Bearer $T" -d "$1"; }
ok() { grep -q '"result"' <<<"$1" || { echo "실패: $(sed 's/https:[^"]*/[가림]/g' <<<"$1")"; exit 1; }; }

read -rs -p "디스코드 웹훅 주소 붙여넣기: " URL; echo
case "$URL" in
  https://discord.com/api/webhooks/*|https://discordapp.com/api/webhooks/*) ;;
  *) echo "디스코드 웹훅 주소가 아닙니다(https://discord.com/api/webhooks/ 로 시작해야 함). 아무것도 바꾸지 않았습니다."; exit 1 ;;
esac

MT=$(api '{"jsonrpc":"2.0","method":"mediatype.get","params":{"output":["mediatypeid"],"filter":{"name":["Discord"]}},"id":1}' | grep -o '"mediatypeid":"[0-9]*"' | grep -o '[0-9]*')
AID=$(api '{"jsonrpc":"2.0","method":"user.get","params":{"output":["userid"],"filter":{"username":["Admin"]}},"id":1}' | grep -o '"userid":"[0-9]*"' | grep -o '[0-9]*')
ACT=$(api '{"jsonrpc":"2.0","method":"action.get","params":{"output":["actionid"],"filter":{"name":["Report problems to Zabbix administrators"]}},"id":1}' | grep -o '"actionid":"[0-9]*"' | grep -o '[0-9]*')
echo "디스코드 방식 $MT, Admin $AID, 경보 규칙 $ACT"

# 1) 디스코드 방식 켜기  2) 경보 안의 링크가 가리킬 주소(SSH 터널로 보는 웹 화면)
ok "$(api "{\"jsonrpc\":\"2.0\",\"method\":\"mediatype.update\",\"params\":{\"mediatypeid\":\"$MT\",\"status\":0},\"id\":1}")"
GM=$(api '{"jsonrpc":"2.0","method":"usermacro.get","params":{"globalmacro":true,"output":["globalmacroid"],"filter":{"macro":"{$ZABBIX.URL}"}},"id":1}' | grep -o '"globalmacroid":"[0-9]*"' | grep -o '[0-9]*' || true)
if [ -z "$GM" ]; then ok "$(api '{"jsonrpc":"2.0","method":"usermacro.createglobal","params":{"macro":"{$ZABBIX.URL}","value":"http://localhost:8081"},"id":1}')"; fi
# 3) Admin 의 알림 수단에 웹훅 저장. severity 60 = 경고(4)+보통(8)+높음(16)+재난(32)
ok "$(api "{\"jsonrpc\":\"2.0\",\"method\":\"user.update\",\"params\":{\"userid\":\"$AID\",\"medias\":[{\"mediatypeid\":\"$MT\",\"sendto\":\"$URL\",\"active\":0,\"severity\":60,\"period\":\"1-7,00:00-24:00\"}]},\"id\":1}")"
unset URL
# 4) 기본 경보 규칙(관리자 그룹에게 보내기) 켜기
ok "$(api "{\"jsonrpc\":\"2.0\",\"method\":\"action.update\",\"params\":{\"actionid\":\"$ACT\",\"status\":0},\"id\":1}")"
echo "설정 완료. 시험 경보를 보냅니다 (약 3분)."

# 5) 시험: 늘 참인 경보를 만들었다가 거짓으로 바꿔 해결시킨 뒤 지운다
R=$(api '{"jsonrpc":"2.0","method":"trigger.create","params":{"description":"디스코드 알림 시험 (곧 자동 해결)","expression":"last(/Zabbix server/agent.ping)>=0","priority":2},"id":1}')
ok "$R"; TID=$(grep -o '"triggerids":\["[0-9]*' <<<"$R" | grep -o '[0-9]*$')
sleep 90
api "{\"jsonrpc\":\"2.0\",\"method\":\"trigger.update\",\"params\":{\"triggerid\":\"$TID\",\"expression\":\"last(/Zabbix server/agent.ping)<0\"},\"id\":1}" >/dev/null
sleep 90
# 시험 경보는 결과 확인보다 먼저 지운다(확인 단계가 실패해도 남지 않게)
api "{\"jsonrpc\":\"2.0\",\"method\":\"trigger.delete\",\"params\":[\"$TID\"],\"id\":1}" >/dev/null
api "{\"jsonrpc\":\"2.0\",\"method\":\"alert.get\",\"params\":{\"output\":[\"status\",\"error\",\"subject\"],\"sortfield\":\"alertid\",\"sortorder\":\"DESC\",\"limit\":2},\"id\":1}" \
  | python3 -c "import sys,json; [print('보낸 기록:', a['subject'][:60], '→', {'0':'보내는 중','1':'보냄','2':'실패'}.get(a['status'], a['status']), a['error'][:80]) for a in json.load(sys.stdin).get('result', [])]" || echo "보낸 기록을 읽지 못했습니다(설정은 끝남)."
echo "시험 경보는 지웠습니다. 디스코드 채널에 '문제'와 '해결' 메시지가 왔는지 확인하세요."
unset T
