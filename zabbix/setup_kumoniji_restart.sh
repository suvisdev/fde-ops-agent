#!/usr/bin/env bash
# 쿠모니지 재시작 버튼 설정. 실습 서버에서 한 번 실행: ./zabbix/setup_kumoniji_restart.sh
# 1) 재시작 전용 SSH 열쇠를 이 서버(zabbix/keys/, git 무시)에 만든다. 비밀 열쇠는 서버 밖으로 안 나간다.
# 2) 쿠모니지 VM 주소를 받아 VM 의 지문(host key)을 기록한다(가짜 서버에 접속하지 않게).
# 3) VM 에서 붙여 넣을 명령을 출력한다: 재시작 전용 사용자 + "그 한 줄만" 되는 강제 명령 + sudo 한 줄 허용.
# 4) 봇을 다시 띄운다. 다시 실행하면 주소만 바꾸고, 열쇠는 그대로 쓴다.
set -euo pipefail
cd "$(dirname "$0")"
[ -f bot.env ] || { echo "먼저 setup_discord_bot.sh 로 봇을 설정하세요."; exit 1; }

# 폴더는 내 것(다시 실행 가능), 안의 열쇠 파일만 봇(nobody) 것.
# 봇 컨테이너가 먼저 떠 있으면 Docker 가 빈 keys 폴더를 root 소유로 만들어 두므로 주인을 나로 바꾼다.
mkdir -p keys 2>/dev/null || sudo mkdir -p keys
[ -O keys ] || sudo chown "$(id -u):$(id -g)" keys
chmod 755 keys
if [ ! -f keys/kumoniji_restart ]; then
  ssh-keygen -q -t ed25519 -N "" -C "fde-ops-bot kumoniji restart" -f keys/kumoniji_restart
  echo "재시작 전용 열쇠를 만들었습니다: zabbix/keys/kumoniji_restart"
else
  echo "기존 열쇠를 그대로 씁니다."
fi

read -r -p "쿠모니지 VM 외부 IP 또는 주소: " HOST
[[ "$HOST" =~ ^[A-Za-z0-9.:-]+$ ]] || { echo "주소 형식이 이상합니다. 아무것도 바꾸지 않았습니다."; exit 1; }
read -r -p "VM 의 쿠모니지 compose 파일 전체 경로 (예: /home/me/kumoniji/docker-compose.yml): " COMPOSE
[[ "$COMPOSE" =~ ^/[A-Za-z0-9._/-]+\.ya?ml$ ]] || { echo "경로 형식이 이상합니다. 아무것도 바꾸지 않았습니다."; exit 1; }

echo "VM 지문을 받는 중..."
ssh-keyscan -T 10 -t ed25519 "$HOST" 2>/dev/null > keys/known_hosts.new || true
[ -s keys/known_hosts.new ] || { rm -f keys/known_hosts.new; echo "VM($HOST) 22번 포트에 닿지 않습니다. 방화벽에서 이 서버 IP 를 허용했는지 확인하세요."; exit 1; }
mv keys/known_hosts.new keys/known_hosts
echo "VM 지문: $(ssh-keygen -lf keys/known_hosts | awk '{print $2}')"
echo "  (VM 에서 'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub' 결과와 같은지 확인하세요)"

# 봇 컨테이너는 nobody(65534)로 돈다. ssh 는 열쇠가 본인만 읽을 수 있어야 쓰므로 주인을 바꾼다.
sudo chown 65534:65534 keys/kumoniji_restart keys/kumoniji_restart.pub keys/known_hosts && sudo chmod 600 keys/kumoniji_restart keys/known_hosts
sed -i '/^KUMONIJI_SSH_/d' bot.env
printf 'KUMONIJI_SSH_HOST=%s\nKUMONIJI_SSH_USER=kumoniji-restart\n' "$HOST" >> bot.env

PUB=$(sudo cat keys/kumoniji_restart.pub)
CMD="sudo -n /usr/bin/docker compose -f $COMPOSE restart server"
cat <<EOF

================ 쿠모니지 VM 에서 실행할 명령 (그대로 붙여 넣기) ================
# docker 위치가 /usr/bin/docker 인지 먼저 확인: command -v docker
sudo useradd -m -s /bin/bash kumoniji-restart 2>/dev/null || true   # docker 그룹에는 넣지 않는다
sudo install -d -m 700 -o kumoniji-restart -g kumoniji-restart /home/kumoniji-restart/.ssh
echo 'restrict,command="$CMD" $PUB' | sudo tee /home/kumoniji-restart/.ssh/authorized_keys >/dev/null
sudo chown kumoniji-restart: /home/kumoniji-restart/.ssh/authorized_keys && sudo chmod 600 /home/kumoniji-restart/.ssh/authorized_keys
echo 'kumoniji-restart ALL=(root) NOPASSWD: /usr/bin/docker compose -f $COMPOSE restart server' | sudo tee /etc/sudoers.d/kumoniji-restart >/dev/null
sudo chmod 440 /etc/sudoers.d/kumoniji-restart && sudo visudo -cf /etc/sudoers.d/kumoniji-restart
=================================================================================
방화벽(선택, 권장): 22번 포트를 이 서버 IP $(curl -s -m 5 ifconfig.me || echo '?') 만 허용.
  내 접속이 끊기지 않게 IAP(35.235.240.0/20)나 내 IP 도 함께 허용해 두세요.
EOF

docker compose -f docker-compose.yml --env-file .env --profile bot up -d --build bot >/dev/null 2>&1
echo "봇을 다시 띄웠습니다. VM 쪽 명령까지 끝나면 디스코드에서 '@zabbix 봇 쿠모니지 재시작' 으로 시험하세요."
