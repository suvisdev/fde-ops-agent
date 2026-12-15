#!/usr/bin/env bash
# 쿠모니지 로그 보기(get_kumoniji_logs) 설정. 실습 서버에서 한 번 실행: ./zabbix/setup_kumoniji_logs.sh
# - 재시작 버튼 설정(setup_kumoniji_restart.sh)을 먼저 마쳐야 한다. VM 주소와 지문을 그대로 쓴다.
# - 로그 전용 열쇠를 따로 만든다(재시작 열쇠와 섞지 않음). 비밀 열쇠는 이 서버 zabbix/keys/ 에만.
# - VM 에서 붙여 넣을 명령을 출력한다: 로그 전용 사용자 + "로그 출력 한 줄만" 되는 강제 명령 + sudo 한 줄 허용.
set -euo pipefail
cd "$(dirname "$0")"
HOST=$(sed -n 's/^KUMONIJI_SSH_HOST=//p' bot.env 2>/dev/null || true)
[ -n "$HOST" ] && [ -f keys/known_hosts ] || { echo "먼저 setup_kumoniji_restart.sh 로 재시작 버튼을 설정하세요."; exit 1; }
[ -O keys ] || sudo chown "$(id -u):$(id -g)" keys

if [ ! -f keys/kumoniji_logs ]; then
  ssh-keygen -q -t ed25519 -N "" -C "fde-ops-mcp kumoniji logs" -f keys/kumoniji_logs
  echo "로그 전용 열쇠를 만들었습니다: zabbix/keys/kumoniji_logs"
else
  echo "기존 로그 열쇠를 그대로 씁니다."
fi
read -r -p "VM 의 쿠모니지 compose 파일 전체 경로 (재시작 설정 때와 같은 값): " COMPOSE
[[ "$COMPOSE" =~ ^/[A-Za-z0-9._/-]+\.ya?ml$ ]] || { echo "경로 형식이 이상합니다. 아무것도 바꾸지 않았습니다."; exit 1; }

printf '%s\n' "$HOST" > keys/kumoniji_host
# MCP 컨테이너도 nobody(65534)로 돈다
sudo chown 65534:65534 keys/kumoniji_logs keys/kumoniji_logs.pub keys/kumoniji_host && sudo chmod 600 keys/kumoniji_logs
PUB=$(sudo cat keys/kumoniji_logs.pub)
LOGCMD="/usr/bin/docker compose -f $COMPOSE logs --tail 300 --no-color --timestamps server"
cat <<EOF

================ 쿠모니지 VM 에서 실행할 명령 (그대로 붙여 넣기) ================
sudo useradd -m -s /bin/bash kumoniji-logs 2>/dev/null || true   # docker 그룹에는 넣지 않는다
sudo install -d -m 700 -o kumoniji-logs -g kumoniji-logs /home/kumoniji-logs/.ssh
echo 'restrict,command="sudo -n $LOGCMD" $PUB' | sudo tee /home/kumoniji-logs/.ssh/authorized_keys >/dev/null
sudo chown kumoniji-logs: /home/kumoniji-logs/.ssh/authorized_keys && sudo chmod 600 /home/kumoniji-logs/.ssh/authorized_keys
echo 'kumoniji-logs ALL=(root) NOPASSWD: $LOGCMD' | sudo tee /etc/sudoers.d/kumoniji-logs >/dev/null
sudo chmod 440 /etc/sudoers.d/kumoniji-logs && sudo visudo -cf /etc/sudoers.d/kumoniji-logs
=================================================================================
VM 에 붙여 넣은 뒤 확인 (실습 서버에서, 로그만 나오고 아무것도 바뀌지 않음):
  docker compose -f docker-compose.yml --env-file .env exec -T mcp python -c "import zabbix_mcp as z; print(z.get_kumoniji_logs(15))"
EOF
