#!/usr/bin/env bash
# 쿠모니지 VM 안쪽 감시(CPU, 메모리, 디스크, 네트워크). 실습 서버에서 실행.
#
#   ./zabbix/setup_kumoniji_agent.sh          1단계: 이 서버 준비 + VM 에서 붙여 넣을 명령 출력
#   ./zabbix/setup_kumoniji_agent.sh enable   2단계: VM 설치가 끝난 뒤 감시 켜기
#
# 방식: VM 의 측정기(Zabbix agent 2)가 "액티브"로 이 서버에 값을 보낸다. 길은 Tailscale(비밀 통로)뿐이다.
# - 이 서버의 Zabbix 입구(10051)는 127.0.0.1 에만 열고, tailscale serve 로 Tailscale 안에서만 받는다. 인터넷에는 안 열림.
# - VM 의 측정기는 바깥에서 묻는 것(10050)을 받지 않는다(127.0.0.1 만). 보내기만 한다.
# - docker 그룹에는 넣지 않는다(넣으면 VM 전체 권한이 됨). 그래서 컨테이너 안쪽은 안 보고 VM 만 본다.
set -euo pipefail
cd "$(dirname "$0")"
export TZ=Asia/Seoul
api() { python3 - "$@" <<'PY'
import json, sys, urllib.request
T = [l.split("=", 1)[1].strip() for l in open("admin.env") if l.startswith("ZABBIX_API_TOKEN=")][0]  # 관리 토큰 (mcp.env 는 읽기 전용)
r = urllib.request.Request("http://127.0.0.1:8081/api_jsonrpc.php", json.dumps({"jsonrpc": "2.0", "method": sys.argv[1], "params": json.loads(sys.argv[2]), "id": 1}).encode(),
                           {"Content-Type": "application/json-rpc", "Authorization": "Bearer " + T})
d = json.load(urllib.request.urlopen(r, timeout=30))
if "error" in d: sys.exit("Zabbix 오류: " + str(d["error"].get("data")))
print(json.dumps(d["result"]))
PY
}
HOSTID=$(api host.get '{"filter":{"host":"kumoniji-vm"},"output":["hostid"]}' | python3 -c "import sys,json;r=json.load(sys.stdin);print(r[0]['hostid'] if r else '')")

if [ "${1:-}" = "enable" ]; then
  [ -n "$HOSTID" ] || { echo "먼저 1단계(인자 없이 실행)를 하세요."; exit 1; }
  api host.update "{\"hostid\":\"$HOSTID\",\"status\":0}" >/dev/null
  echo "감시를 켰습니다. VM 측정기가 값을 보내는지 2분 동안 확인합니다..."
  for i in $(seq 12); do
    sleep 10
    V=$(api item.get "{\"hostids\":[\"$HOSTID\"],\"filter\":{\"key_\":\"system.cpu.util\"},\"output\":[\"lastvalue\",\"lastclock\"]}" | python3 -c "import sys,json;r=json.load(sys.stdin);print(r[0]['lastvalue'] if r and r[0]['lastclock']!='0' else '')")
    if [ -n "$V" ]; then echo "받음: 쿠모니지 VM CPU ${V}% (디스코드 봇에게 '쿠모니지 VM 상태 어때?' 라고 물어보세요)"; exit 0; fi
  done
  echo "2분 안에 값이 오지 않았습니다. VM 에서 'sudo systemctl status zabbix-agent2' 와 'tailscale status' 를 확인하세요."
  echo "(값이 계속 안 오면 '측정기 응답 없음' 경보가 울릴 수 있으니, 고칠 동안은 ./zabbix/maintenance.sh 60 kumoniji-vm \"설치\")"
  exit 1
fi

# 1) Zabbix 입구(10051)를 Tailscale 안에서만 받기
TSIP=$(tailscale ip -4 | head -1)
sudo tailscale serve --bg --tcp 10051 tcp://127.0.0.1:10051 >/dev/null
echo "Tailscale 안에서만 10051 을 받습니다 (tailscale serve)."

# 2) Zabbix 에 쿠모니지 VM 호스트 만들기 (VM 설치가 끝날 때까지 꺼 둠: 안 그러면 '측정기 없음' 경보가 울린다)
if [ -z "$HOSTID" ]; then
  GID=$(api hostgroup.get '{"filter":{"name":"웹 서비스"},"output":["groupid"]}' | python3 -c "import sys,json;print(json.load(sys.stdin)[0]['groupid'])")
  TID=$(api template.get '{"filter":{"host":"Linux by Zabbix agent active"},"output":["templateid"]}' | python3 -c "import sys,json;print(json.load(sys.stdin)[0]['templateid'])")
  api host.create "{\"host\":\"kumoniji-vm\",\"name\":\"쿠모니지 VM (구글 클라우드)\",\"status\":1,\"groups\":[{\"groupid\":\"$GID\"}],\"templates\":[{\"templateid\":\"$TID\"}],\"tags\":[{\"tag\":\"service\",\"value\":\"kumoniji-vm\"}]}" >/dev/null
  echo "Zabbix 에 'kumoniji-vm' 을 만들었습니다 (지금은 꺼 둠)."
fi

cat <<EOF

================ 쿠모니지 VM 에서 실행할 명령 ================
# 1) Tailscale: 실습 서버와 같은 비밀 통로에 넣기. 로그인 주소가 나오면 브라우저로 열어 승인
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --hostname kumoniji-vm
# 2) Zabbix agent 2 (공식 저장소, 우분투 24.04)
wget -q https://repo.zabbix.com/zabbix/7.0/ubuntu/pool/main/z/zabbix-release/zabbix-release_latest_7.0+ubuntu24.04_all.deb
sudo dpkg -i zabbix-release_latest_7.0+ubuntu24.04_all.deb && sudo apt update && sudo apt install -y zabbix-agent2
# 3) 설정: 이름, 보낼 곳(실습 서버의 Tailscale 주소), 바깥에서 묻는 것은 받지 않기
sudo sed -i -e 's/^Hostname=.*/Hostname=kumoniji-vm/' -e 's/^ServerActive=.*/ServerActive=$TSIP:10051/' -e 's/^Server=.*/Server=127.0.0.1/' /etc/zabbix/zabbix_agent2.conf
grep -q '^ListenIP=' /etc/zabbix/zabbix_agent2.conf || echo 'ListenIP=127.0.0.1' | sudo tee -a /etc/zabbix/zabbix_agent2.conf >/dev/null
sudo systemctl enable --now zabbix-agent2 && sudo systemctl restart zabbix-agent2
# 확인: 실습 서버까지 닿는지
nc -zv $TSIP 10051
==============================================================
VM 에서 끝나면 이 서버에서: ./zabbix/setup_kumoniji_agent.sh enable
EOF
