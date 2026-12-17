#!/usr/bin/env bash
# 운영 기록 매일 백업 (12-17, A7). 서버의 cron 이 매일 한 번 돌린다(setup_backup.sh 가 건다).
#
#   1) 봇 기록(agentdata 볼륨 /data): 사건·팀 감사·기억 sqlite 와 훈련·평가 결과.
#      sqlite 는 봇이 쓰는 중에도 깨지지 않게 sqlite 백업 기능으로 복사한 뒤 묶는다.
#   2) Zabbix DB(pgdata): 경보 설정 전체와 측정 기록(12-29 재조정 자료). pg_dump 사용자 형식.
#
# 보관: ~/backups/ops 에 7일치. 폴더 700, 파일 600(Zabbix DB 에는 디스코드 웹훅 주소가 들어 있다).
# 같은 서버 안의 사본이므로 볼륨 삭제·DB 손상·잘못된 변경에는 대비되지만, 서버 디스크 자체를 잃는 경우는 못 막는다.
# 끝나면 Zabbix 에 ops.backup.size(MB, 실패면 0)를 보낸다. 26시간 안 오거나 0이면 경보(데드맨).
#
# 복원은 BACKUP.md 참고.
set -uo pipefail
cd "$(dirname "$0")"
umask 077
DIR="${BACKUP_DIR:-$HOME/backups/ops}"
KEEP_DAYS="${KEEP_DAYS:-7}"
STAMP=$(TZ=Asia/Seoul date +%Y%m%d-%H%M)
DC=(docker compose -f docker-compose.yml --env-file .env --profile bot)
mkdir -p "$DIR" && chmod 700 "$DIR"

signal() { ZABBIX_SERVER=127.0.0.1 python3 zabbix_heartbeat.py ops.backup.size "$1" "Zabbix server"; }
fail() { echo "백업 실패: $1" >&2; rm -f "$DIR"/*-"$STAMP".tmp; signal 0; exit 1; }

# 1) 봇 기록: 봇과 같은 이미지·볼륨으로 잠깐 컨테이너를 띄워 묶음을 표준 출력으로 받는다(권한 문제 없음)
"${DC[@]}" run --rm -T --no-deps --entrypoint python bot - > "$DIR/agentdata-$STAMP.tmp" <<'PY' || fail "봇 기록"
import io, os, sqlite3, sys, tarfile, tempfile
out = tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz")
for name in sorted(os.listdir("/data")):
    path = os.path.join("/data", name)
    if not os.path.isfile(path) or name.endswith(("-wal", "-shm", "-journal")):
        continue
    if name.endswith(".db"):
        tmp = os.path.join(tempfile.gettempdir(), name)
        src, dst = sqlite3.connect(path), sqlite3.connect(tmp)
        src.backup(dst)   # 쓰는 중이어도 한 시점의 온전한 사본
        dst.close(); src.close()
        out.add(tmp, arcname=name)
        os.remove(tmp)
    else:
        out.add(path, arcname=name)
out.close()
PY
gzip -t "$DIR/agentdata-$STAMP.tmp" || fail "봇 기록 묶음이 깨짐"
mv "$DIR/agentdata-$STAMP.tmp" "$DIR/agentdata-$STAMP.tar.gz"

# 2) Zabbix DB
"${DC[@]}" exec -T postgres pg_dump -U zabbix -Fc zabbix > "$DIR/zabbix-$STAMP.tmp" || fail "Zabbix DB"
"${DC[@]}" exec -T postgres pg_restore -l < "$DIR/zabbix-$STAMP.tmp" > /dev/null || fail "Zabbix DB 사본을 읽을 수 없음"
mv "$DIR/zabbix-$STAMP.tmp" "$DIR/zabbix-$STAMP.dump"

# 오래된 것 지우기 (이 스크립트가 만든 이름만)
find "$DIR" -maxdepth 1 -type f \( -name 'agentdata-*.tar.gz' -o -name 'zabbix-*.dump' \) -mtime +"$KEEP_DAYS" -delete

MB=$(du -cm "$DIR/agentdata-$STAMP.tar.gz" "$DIR/zabbix-$STAMP.dump" | tail -1 | cut -f1)
echo "백업 끝: $DIR ($STAMP, ${MB}MB)"
signal "${MB:-1}"
