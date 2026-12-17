# 운영 기록 백업과 복원

매일 한국 시간 04:30 에 `backup.sh` 가 돈다(`setup_backup.sh` 로 건 cron). 결과는 `~/backups/ops`, 7일치.

| 파일 | 내용 |
|---|---|
| `agentdata-날짜.tar.gz` | 봇 기록(/data): incidents.db, team.db, memory.db, 훈련·평가 결과 |
| `zabbix-날짜.dump` | Zabbix DB 전체(경보 설정과 측정 기록). 디스코드 웹훅 주소가 들어 있으니 밖으로 옮기지 않는다 |

끝나면 Zabbix 에 `ops.backup.size`(MB) 를 보낸다. 26시간 안 오거나 실패(0)면 경보가 울린다. 기록은 `~/backups/backup.log`.

같은 서버 안의 사본이다. 볼륨 삭제, DB 손상, 잘못된 변경에는 대비되지만 서버 디스크를 통째로 잃는 경우는 못 막는다.

## 복원

봇 기록 (봇을 멈추고 볼륨에 되돌린다):

```bash
cd ~/fde-ops-agent/zabbix
DC="docker compose -f docker-compose.yml --env-file .env --profile bot"
$DC stop bot
$DC run --rm -T --no-deps --entrypoint tar bot -xzf - -C /data < ~/backups/ops/agentdata-날짜.tar.gz
$DC start bot
```

Zabbix DB (Zabbix 서버를 멈추고 덮어쓴다):

```bash
$DC stop zabbix-server zabbix-web
$DC exec -T postgres pg_restore -U zabbix -d zabbix --clean --if-exists < ~/backups/ops/zabbix-날짜.dump
$DC start zabbix-server zabbix-web
```
