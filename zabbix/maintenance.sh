#!/usr/bin/env bash
# 유지보수 시간: 정해 둔 시간 동안 경보를 쉬게 한다. 측정과 기록은 계속된다(디스코드만 조용).
# 리허설, 배포, 점검처럼 일부러 끌 때 쓴다. 시간이 지나면 저절로 끝난다.
#
#   ./zabbix/maintenance.sh 30 mova "리허설"        Mova 를 30분 동안 조용히
#   ./zabbix/maintenance.sh 60 all "PC 재설치"      내 서비스 전부(웹 서비스 그룹)를 60분
#   ./zabbix/maintenance.sh list                   지금 걸린 유지보수 보기
#   ./zabbix/maintenance.sh end                    이 스크립트로 건 유지보수를 바로 끝내기
#
# 대상 이름: mova, kumoniji, suvisdev-site, wsl-laptop, "Zabbix server", all
set -euo pipefail
cd "$(dirname "$0")"
export TZ=Asia/Seoul   # 시각을 한국 시간으로 보여 준다 (서버 시계는 다른 시간대)
exec python3 - "$@" <<'PY'
import json, sys, time, urllib.request
TOKEN = [l.split("=", 1)[1].strip() for l in open("admin.env") if l.startswith("ZABBIX_API_TOKEN=")][0]  # 관리 토큰 (mcp.env 는 읽기 전용)
def api(m, p):
    r = urllib.request.Request("http://127.0.0.1:8081/api_jsonrpc.php", json.dumps({"jsonrpc": "2.0", "method": m, "params": p, "id": 1}).encode(),
                               {"Content-Type": "application/json-rpc", "Authorization": "Bearer " + TOKEN})
    d = json.load(urllib.request.urlopen(r, timeout=30))
    if "error" in d:
        sys.exit(f"Zabbix 오류: {d['error'].get('data')}")
    return d["result"]
PREFIX = "[스크립트] "
a = sys.argv[1:]
fmt = lambda t: time.strftime("%m-%d %H:%M", time.localtime(int(t)))
if not a or a[0] == "list":
    ms = api("maintenance.get", {"output": ["name", "active_since", "active_till"], "selectHosts": ["host"], "selectHostGroups": ["name"]})
    now = time.time()
    live = [m for m in ms if int(m["active_till"]) > now]
    print("지금 걸린 유지보수:" if live else "걸린 유지보수 없음")
    for m in live:
        who = [h["host"] for h in m["hosts"]] + [g["name"] for g in m.get("hostgroups", [])]
        print(f"- {m['name']} | {fmt(m['active_since'])} ~ {fmt(m['active_till'])} | 대상 {', '.join(who)}")
    sys.exit(0)
if a[0] == "end":
    ids = [m["maintenanceid"] for m in api("maintenance.get", {"output": ["name"]}) if m["name"].startswith(PREFIX)]
    if ids:
        api("maintenance.delete", ids)
    print(f"끝냄: {len(ids)}개 (경보가 다시 울릴 수 있음)")
    sys.exit(0)
if len(a) < 2 or not a[0].isdigit():
    sys.exit("사용법: maintenance.sh <분> <대상|all> [\"이유\"]   또는 list, end")
minutes, target, why = int(a[0]), a[1], (a[2] if len(a) > 2 else "점검")
if not 5 <= minutes <= 720:
    sys.exit("5~720분(12시간)까지만 걸 수 있습니다 (Zabbix 최소 5분).")
now = int(time.time()) // 60 * 60
p = {"name": f"{PREFIX}{why} ({target}, {fmt(now)}부터 {minutes}분)", "active_since": now, "active_till": now + minutes * 60 + 60,
     "maintenance_type": 0, "timeperiods": [{"timeperiod_type": 0, "start_date": now, "period": minutes * 60}]}
if target == "all":
    p["groups"] = [{"groupid": g["groupid"]} for g in api("hostgroup.get", {"filter": {"name": "웹 서비스"}, "output": ["groupid"]})]
else:
    h = api("host.get", {"filter": {"host": target}, "output": ["hostid"]})
    if not h:
        sys.exit(f"'{target}' 라는 대상이 없습니다. mova, kumoniji, suvisdev-site, wsl-laptop, \"Zabbix server\", all 중에서 고르세요.")
    p["hosts"] = [{"hostid": h[0]["hostid"]}]
api("maintenance.create", p)
print(f"유지보수 시작: {p['name']}\n{fmt(now + minutes * 60)} 까지 경보가 디스코드로 가지 않습니다 (측정과 기록은 계속). 일찍 끝내려면: ./zabbix/maintenance.sh end")
PY
