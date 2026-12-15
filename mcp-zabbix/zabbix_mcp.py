"""Zabbix 읽기 전용 MCP 서버 (숙제 02).

Zabbix API 중 '읽기' 메서드만 골라 AI 에이전트용 도구 4개로 감싼다.
- get_server_status   : 서버 지금 상태 (CPU, 부하, 메모리, 디스크, 가동 시간, 에이전트 응답)
- get_recent_problems : 최근 경보(트리거로 잡힌 문제)
- search_logs         : 로그에서 단어 찾기 — syslog, auth, web(Caddy 접속 기록), docker(컨테이너 로그)  [web, docker 는 숙제 04]
- get_web_summary     : 웹 접속 기록 요약 (상태 코드별 개수, 많이 온 주소와 IP, 오류, 느린 요청)  [숙제 04]

로그 파일은 MCP 가 직접 읽지 않는다. 전부 Zabbix 에이전트가 모으고, 여기서는 Zabbix API(history.get)로 읽기만 한다.

API 토큰은 환경 변수 ZABBIX_API_TOKEN (서버의 zabbix/mcp.env) 에만 있고, 도구 결과에는 나오지 않는다.
그 토큰의 주인은 Zabbix 의 읽기 전용 사용자 mcp-reader(역할 "MCP 읽기 전용", 12-15)다. 역할의 API 허용 목록이 아래
ALLOWED_METHODS 와 같아서, 이 코드에 실수가 있어도 Zabbix 가 쓰기와 비밀 읽기를 직접 거절한다(두 겹). 관리 토큰은 zabbix/admin.env.
"""
import datetime as dt
import json
import logging
import os
import re
import subprocess
import time
from collections import Counter

import httpx
from mcp.server.fastmcp import FastMCP

ZABBIX_URL = os.environ.get("ZABBIX_URL", "http://zabbix-web:8080/api_jsonrpc.php")
TOKEN = os.environ.get("ZABBIX_API_TOKEN", "")
DEFAULT_HOST = os.environ.get("ZABBIX_DEFAULT_HOST", "Zabbix server")
KST = dt.timezone(dt.timedelta(hours=9))

# 이 서버가 부를 수 있는 Zabbix 메서드. 전부 읽기(.get)다. 쓰기(create, update, delete)는 넣지 않는다.
ALLOWED_METHODS = {"host.get", "item.get", "history.get", "problem.get", "event.get", "sla.get", "sla.getsli"}

LOG_ITEMS = {
    "syslog": "log[/var/log/syslog,,,,skip]",
    "auth": "log[/var/log/auth.log,,,,skip]",
    "web": "log[/var/log/caddy/access.log,,,,skip]",  # Caddy 접속 기록(JSON 한 줄 = 요청 하나)
    "docker": "log[/var/log/docker-containers.log,,,,skip]",  # Zabbix, MCP 컨테이너 로그
}
SOURCE_OF_KEY = {v: k for k, v in LOG_ITEMS.items()}
SEVERITY = ["미분류", "정보", "경고", "보통", "높음", "재난"]

STATUS_KEYS = {
    "agent.ping": "에이전트 응답(1=정상)",
    "system.cpu.util": "CPU 사용률",
    "system.cpu.load[all,avg1]": "부하 1분",
    "system.cpu.load[all,avg5]": "부하 5분",
    "system.cpu.load[all,avg15]": "부하 15분",
    "vm.memory.util": "메모리 사용률",
    "vm.memory.size[available]": "남은 메모리",
    "vm.memory.size[total]": "전체 메모리",
    "vfs.fs.dependent.size[/var/log,pused]": "디스크 사용률(/)",
    "vfs.fs.dependent.size[/,pused]": "디스크 사용률(/)",  # 컨테이너가 아닌 일반 서버(쿠모니지 VM)
    "system.uptime": "가동 시간",
}

# 경보 기준: Zabbix 에 걸어 둔 규칙과 같은 말로 (AI 가 "이 값이 나쁜가"를 기준에 비교해 판단하게)
LIMITS = {
    "system.cpu.util": "경보: 5분 내내 90% 넘음",
    "vm.memory.util": "경보: 5분 내내 90% 넘음",
    "vm.memory.size[available]": "경보: 20MB 아래",
    "system.cpu.load[all,avg1]": "경보: CPU 개수의 1.5배 넘게 5분",
    "vfs.fs.dependent.size[/var/log,pused]": "경고 80%, 심각 90%",
    "vfs.fs.dependent.size[/,pused]": "경고 80%, 심각 90%",
    "system.uptime": "10분 미만이면 방금 재시작된 것",
}
USUAL_KEYS = {"system.cpu.util", "vm.memory.util", "system.cpu.load[all,avg1]",
              "vfs.fs.dependent.size[/var/log,pused]", "vfs.fs.dependent.size[/,pused]"}
_usual_cache: dict = {}


def _usual(items: list, hours: int = 24, ttl: int = 600) -> dict:
    """항목들의 최근 hours 시간 값을 모아 평소 값을 낸다: {itemid: (값 개수, 평균, 중앙, 상위5%, 최고, 0 넘은 개수)}.
    같은 항목은 ttl 초 동안 다시 계산하지 않는다(질문마다 수천 줄을 읽지 않게)."""
    now = time.time()
    out, need = {}, {}
    for i in items:
        hit = _usual_cache.get(i["itemid"])
        if hit and now - hit[0] < ttl:
            out[i["itemid"]] = hit[1]
        else:
            need.setdefault(int(i["value_type"]), []).append(i["itemid"])
    for vtype, ids in need.items():
        vals: dict = {x: [] for x in ids}
        for row in _api("history.get", {"history": vtype, "itemids": ids, "time_from": int(now) - hours * 3600,
                                        "output": ["itemid", "value"], "limit": 20000 * len(ids)}):
            try:
                vals[row["itemid"]].append(float(row["value"]))
            except ValueError:
                pass
        for x, v in vals.items():
            if not v:
                st = None
            else:
                v.sort()
                st = (len(v), sum(v) / len(v), v[len(v) // 2], v[min(len(v) - 1, int(len(v) * 0.95))], v[-1], sum(1 for a in v if a > 0))
            _usual_cache[x] = (now, st)
            out[x] = st
    return out


mcp = FastMCP("zabbix-readonly", host="0.0.0.0", port=8000)
logging.getLogger("httpx").setLevel(logging.WARNING)  # 요청마다 찍히는 로그 끄기


def _api(method: str, params: dict):
    if method not in ALLOWED_METHODS:
        raise ValueError(f"허용하지 않은 Zabbix 메서드: {method}")
    if not TOKEN:
        raise RuntimeError("ZABBIX_API_TOKEN 이 설정되지 않았습니다.")
    r = httpx.post(
        ZABBIX_URL,
        json={"jsonrpc": "2.0", "method": method, "params": params, "id": 1},
        headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    if "error" in data:
        err = data["error"]
        raise RuntimeError(f"Zabbix API 오류: {err.get('data') or err.get('message')}")
    return data["result"]


def _when(clock) -> str:
    return dt.datetime.fromtimestamp(int(clock), KST).strftime("%m-%d %H:%M:%S")


def _fmt(value: str, units: str) -> str:
    try:
        v = float(value)
    except ValueError:
        return value
    if units == "B":
        return f"{v / 1024 ** 3:.2f} GB"
    if units == "uptime":
        d, rest = divmod(int(v), 86400)
        return f"{d}일 {rest // 3600}시간"
    if units == "%":
        return f"{v:.1f}%"
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _log_rows(sources, minutes: int, cap: int = 2000):
    """고른 로그 항목의 최근 줄을 최신순으로 가져온다. (줄 목록, 항목id→출처이름, 상한에 걸렸는지)"""
    items = _api("item.get", {
        "output": ["itemid", "key_"],
        "host": DEFAULT_HOST,
        "filter": {"key_": [LOG_ITEMS[x] for x in sources]},
    })
    name_of = {i["itemid"]: SOURCE_OF_KEY[i["key_"]] for i in items}
    if not name_of:
        return [], {}, False
    rows = _api("history.get", {
        "history": 2,  # 2 = 로그 값
        "itemids": list(name_of),
        "time_from": int(dt.datetime.now().timestamp()) - minutes * 60,
        "sortfield": "clock",
        "sortorder": "DESC",
        "limit": cap,
    })
    return rows, name_of, len(rows) >= cap


def _web(value: str):
    """Caddy JSON 한 줄을 필요한 값만 남긴 dict 로. 형식이 다르면 None."""
    try:
        d = json.loads(value)
        r = d["request"]
        ua = (r.get("headers", {}).get("User-Agent") or [""])[0]
        return {"ip": r.get("remote_ip", "?"), "method": r.get("method", "?"), "uri": r.get("uri", "?"),
                "status": int(d.get("status", 0)), "ms": round(float(d.get("duration", 0)) * 1000, 1), "ua": ua[:60]}
    except (ValueError, KeyError, TypeError):
        return None


def _pretty(source: str, value: str) -> str:
    if source == "web":
        w = _web(value)
        if w:
            return f"{w['ip']} {w['method']} {w['uri']} → {w['status']} ({w['ms']}ms) {w['ua']}"
    return value[:300]


@mcp.tool()
def get_server_status(host: str = DEFAULT_HOST) -> str:
    """서버의 지금 상태를 한눈에 본다: CPU 사용률, 부하(1/5/15분), 메모리, 디스크 사용률, 가동 시간, 에이전트 응답.
    값마다 경보 기준과 평소(최근 24시간 평균, 최고)를 같이 주니, 지금 값이 나쁜지는 그 둘에 비교해 판단한다.
    "서버 괜찮아?", "느린데 왜 그래?" 같은 질문에 가장 먼저 쓴다. host 는 Zabbix 호스트 이름(기본 "Zabbix server", 쿠모니지 VM 은 "kumoniji-vm")."""
    items = _api("item.get", {
        "output": ["itemid", "key_", "lastvalue", "units", "lastclock", "value_type"],
        "host": host,
        "filter": {"key_": list(STATUS_KEYS)},
    })
    if not items:
        return f"호스트 '{host}' 의 항목을 찾지 못했습니다."
    off = _api("host.get", {"output": ["status"], "filter": {"host": host, "status": 1}})
    if off:  # 감시를 꺼 둔 호스트(측정기 설치 전 등): 값이 없는 것은 고장이 아니다
        return (f"[{host}] Zabbix 에서 감시를 꺼 둔 대상이다(측정기 설치 전이거나 일부러 멈춤). 그래서 지금 값이 없다.\n"
                "이것은 장애나 연결 끊김의 근거가 아니다. 이 대상의 CPU, 메모리, 디스크는 확인할 수 없다고 답한다.")
    by_key = {i["key_"]: i for i in items}
    usual = _usual([i for i in items if i["key_"] in USUAL_KEYS and i["lastclock"] != "0"])
    has = {label for key, label in STATUS_KEYS.items() if by_key.get(key) and by_key[key]["lastclock"] != "0"}
    lines = [f"[{host}] 지금 상태"]
    for key, label in STATUS_KEYS.items():
        i = by_key.get(key)
        if not i or i["lastclock"] == "0":
            if label not in has:  # 같은 이름을 다른 항목이 이미 보여 주면(디스크: 컨테이너 판과 일반 서버 판) 빈 줄을 넣지 않는다
                lines.append(f"- {label}: 값 없음")
                has.add(label)
            continue
        extra = []
        st = usual.get(i["itemid"])
        if st:
            extra.append(f"평소(24시간) 평균 {_fmt(str(st[1]), i['units'])}, 최고 {_fmt(str(st[4]), i['units'])}")
        if key in LIMITS:
            extra.append(LIMITS[key])
        tail = f" · {' · '.join(extra)}" if extra else ""
        lines.append(f"- {label}: {_fmt(i['lastvalue'], i['units'])} (측정 {_when(i['lastclock'])}){tail}")
    return "\n".join(lines)


@mcp.tool()
def get_recent_problems(hours: int = 24, limit: int = 20) -> str:
    """최근 hours 시간 동안 Zabbix 가 잡은 문제(경보) 기록을 최신순으로 본다. 아직 열린 문제와 이미 해결된 문제를 모두 보여 주고,
    해결된 것은 언제 풀렸는지와 몇 분 동안 이어졌는지도 준다. 어느 대상(호스트)의 문제인지 함께 나온다.
    "요즘 무슨 문제 있었어?", "Mova 멈춘 기록 있어?", "장애 경보 떴어?" 같은 질문에 쓴다. hours 는 1~168, limit 는 1~50."""
    hours = max(1, min(int(hours), 168))
    limit = max(1, min(int(limit), 50))
    since = int(dt.datetime.now().timestamp()) - hours * 3600
    events = _api("event.get", {
        "output": ["eventid", "name", "severity", "clock", "r_eventid"],
        "source": 0, "object": 0, "value": 1,  # 트리거가 만든 "문제 발생" 기록
        "time_from": since,
        "selectHosts": ["name", "status"],
        "sortfield": ["clock", "eventid"],
        "sortorder": "DESC",
        "limit": limit,
    })
    if not events:
        return f"최근 {hours}시간 동안 잡힌 문제가 없습니다."
    rids = [e["r_eventid"] for e in events if e["r_eventid"] != "0"]
    solved = {r["eventid"]: int(r["clock"]) for r in _api("event.get", {"output": ["eventid", "clock"], "eventids": rids})} if rids else {}
    lines = [f"최근 {hours}시간 문제 기록 {len(events)}건 (최신순, 해결된 것 포함)"]
    for e in events:
        host = ", ".join(h["name"] for h in e.get("hosts", [])) or "?"
        end = solved.get(e["r_eventid"])
        if end:
            mins = max(0, end - int(e["clock"])) / 60
            state = f"해결 {_when(end)} ({mins:.0f}분 동안)" if mins >= 1 else f"해결 {_when(end)} (1분 안)"
        elif any(h.get("status") == "1" for h in e.get("hosts", [])):
            state = "감시를 꺼 둔 대상이라 닫히지 않은 채 남음 (지금 장애 아님)"
        else:
            state = "아직 열림"
        lines.append(f"- [{SEVERITY[int(e['severity'])]}] [{host}] {e['name']} — 발생 {_when(e['clock'])}, {state}")
    lines.append("참고: 경보는 3번 연속 실패 같은 조건이 맞아야 켜지므로, 실제 중단은 경보 발생 몇 분 전에 시작됐을 수 있다.")
    return "\n".join(lines)


@mcp.tool()
def search_logs(keyword: str = "", source: str = "all", minutes: int = 60, limit: int = 20) -> str:
    """서버 로그에서 keyword 가 들어간 최근 줄을 찾는다(대소문자 무시). keyword 를 비우면 최근 줄을 그대로 보여 준다.
    source: "syslog"(시스템 전반), "auth"(로그인, sudo, ssh 기록), "web"(웹 접속 기록: IP, 주소, 상태 코드),
    "docker"(Zabbix, MCP 컨테이너 로그, 줄 앞에 docker-컨테이너이름), "all"(전부).
    예: 로그인 실패는 keyword="Failed password", source="auth". 컨테이너 오류는 keyword="error", source="docker".
    웹 접속 전체 그림은 get_web_summary 를 먼저 쓰고, 특정 주소나 IP 를 볼 때 source="web" 으로 찾는다. minutes 는 1~10080(7일), limit 는 1~100."""
    if source not in ("all", *LOG_ITEMS):
        return f'source 는 "all", {", ".join(chr(34) + k + chr(34) for k in LOG_ITEMS)} 중 하나여야 합니다.'
    minutes = max(1, min(int(minutes), 10080))
    limit = max(1, min(int(limit), 100))
    rows, name_of, capped = _log_rows(list(LOG_ITEMS) if source == "all" else [source], minutes)
    if not name_of:
        return "로그 수집 항목을 찾지 못했습니다."
    kw = keyword.lower()
    hits = []
    for r in rows:
        text = _pretty(name_of[r["itemid"]], r["value"])
        if kw in text.lower() or kw in r["value"].lower():
            hits.append((r, text))
            if len(hits) >= limit:
                break
    title = f"'{keyword}' 이(가) 들어간 줄" if keyword else "최근 줄"
    note = " — 최근 2000줄까지만 봤으니 minutes 를 줄여 다시 찾아보세요" if capped else ""
    if not hits:
        return f"최근 {minutes}분 {source} 로그에서 {title}이 없습니다. (살펴본 줄 {len(rows)}개{note})"
    lines = [f"최근 {minutes}분 {source} 로그 {title} {len(hits)}개 (최신순, 살펴본 줄 {len(rows)}개{note})"]
    for r, text in hits:
        lines.append(f"- [{name_of[r['itemid']]} {_when(r['clock'])}] {text}")
    return "\n".join(lines)


@mcp.tool()
def get_web_summary(minutes: int = 60) -> str:
    """웹 사이트(Caddy) 접속 기록을 요약한다: 요청 수, 상태 코드별 개수(2xx 정상, 4xx 없는 주소 등, 5xx 서버 오류),
    많이 요청된 주소와 IP 상위 5개, 최근 오류 요청, 가장 느린 요청.
    "사이트 잘 돼?", "배포 뒤에 오류 나?", "이상한 접속 있어?" 같은 질문에 쓴다. minutes 는 1~10080(7일)."""
    minutes = max(1, min(int(minutes), 10080))
    rows, name_of, capped = _log_rows(["web"], minutes, cap=5000)
    if not name_of:
        return "웹 접속 기록 수집 항목을 찾지 못했습니다."
    reqs = [(r, w) for r in rows if (w := _web(r["value"]))]
    if not reqs:
        return f"최근 {minutes}분 동안 웹 요청 기록이 없습니다."
    by_class = Counter(f"{w['status'] // 100}xx" for _, w in reqs)
    by_uri = Counter(w["uri"] for _, w in reqs)
    by_ip = Counter(w["ip"] for _, w in reqs)
    errors = [(r, w) for r, w in reqs if w["status"] >= 400][:5]
    slow = max(reqs, key=lambda x: x[1]["ms"])
    note = " (최근 5000건까지만 셈)" if capped else ""
    lines = [
        f"최근 {minutes}분 웹 요청 {len(reqs)}건{note}",
        "- 상태 코드: " + ", ".join(f"{k} {v}건" for k, v in sorted(by_class.items())),
        "- 많이 요청된 주소: " + ", ".join(f"{u} {n}건" for u, n in by_uri.most_common(5)),
        "- 많이 요청한 IP: " + ", ".join(f"{ip} {n}건" for ip, n in by_ip.most_common(5)),
        f"- 가장 느린 요청: {slow[1]['method']} {slow[1]['uri']} {slow[1]['ms']}ms ({_when(slow[0]['clock'])})",
    ]
    if errors:
        lines.append("- 최근 오류 요청(4xx, 5xx):")
        lines += [f"  - [{_when(r['clock'])}] {w['ip']} {w['method']} {w['uri']} → {w['status']}" for r, w in errors]
    else:
        lines.append("- 오류 요청(4xx, 5xx) 없음")
    return "\n".join(lines)


# Zabbix 점검 이름은 트리거가 가리키고 있어 바꾸지 않고, 보여 줄 때만 지금 하는 일에 맞는 이름으로
SHOW_AS = {"홈·News 백엔드": "홈 AI 백엔드"}


@mcp.tool()
def get_service_checks() -> str:
    """내 웹 서비스(Mova, 홈 AI, News, 쿠모니지)와 앱 백엔드가 도는 WSL 노트북의 지금 상태를 본다.
    Zabbix 가 1분마다 바깥에서 접속해 본 결과(응답 코드, 응답 시간, 실패 여부)와 WSL ping, 지금 열린 경보를 보여 준다.
    "Mova 괜찮아?", "내 서비스들 다 살아 있어?", "쿠모니지 이번 달 가동률?" 같은 질문에 먼저 쓴다. 쿠모니지 한 달 가동률(SLA)도 함께 준다.
    화면(Vercel)은 PC 와 무관하다. Mova, 홈 AI, News 의 백엔드는 PC(WSL)에서 돈다. 쿠모니지는 구글 클라우드 VM 이라 PC 와 무관하다(PC 가 꺼져도 쿠모니지는 돌아야 한다). WSL 꺼짐은 자주 있는 정상 상황이다."""
    # Zabbix 에서 꺼 둔(감시 중지) 서비스는 빼고 본다
    hosts = [h for h in _api("host.get", {"output": ["hostid", "host", "name"], "selectHostGroups": ["name"], "filter": {"status": 0}})
             if any(g["name"] == "웹 서비스" for g in h.get("hostgroups", []))]
    if not hosts:
        return "감시 중인 웹 서비스가 없습니다."
    ids = [h["hostid"] for h in hosts]
    items = _api("item.get", {"output": ["itemid", "hostid", "key_", "lastvalue", "lastclock", "value_type"], "hostids": ids, "webitems": True})
    usual = _usual([it for it in items if (it["key_"].startswith("web.test.time") and it["key_"].endswith(",resp]"))
                    or it["key_"].startswith("web.test.fail[")])
    opened = _api("problem.get", {"output": ["name", "severity", "clock"], "hostids": ids, "recent": False})
    by_host = {}
    for it in items:
        by_host.setdefault(it["hostid"], []).append(it)
    lines = ["서비스 점검 (Zabbix 가 바깥에서 접속한 최근 결과)",
             "판단 기준: 응답 시간은 각 줄의 평소 값과 비교한다. 5분 평균 3초를 넘으면 느림 경보, 연속으로 실패하면 응답 없음 경보가 울린다."
             " Mova, 홈 AI, News 백엔드 실패와 WSL ping 응답 없음이 같이 있으면 장애가 아니라 PC 꺼짐이다."
             " 쿠모니지는 구글 클라우드 VM 이라 PC 와 무관하므로, 쿠모니지 실패는 WSL 상태와 상관없이 장애로 본다."]
    for h in sorted(hosts, key=lambda x: x["name"]):
        lines.append(f"[{h['name']}]")
        its = by_host.get(h["hostid"], [])
        for it in its:
            if it["key_"].startswith("icmpping"):
                state = "응답 있음" if it["lastvalue"] == "1" else "응답 없음 (꺼져 있음)"
                lines.append(f"- WSL ping: {state} ({_when(it['lastclock'])})" if it["lastclock"] != "0" else "- WSL ping: 아직 결과 없음")
        scen = sorted({it["key_"].split("[", 1)[1].split(",")[0].rstrip("]")
                       for it in its if it["key_"].startswith("web.test.fail[")})
        for name in scen:
            v = {it["key_"]: it for it in its if f"[{name}" in it["key_"]}
            fail = v.get(f"web.test.fail[{name}]", {})
            code = next((x["lastvalue"] for k, x in v.items() if k.startswith("web.test.rspcode")), "?")
            tim = next((x for k, x in v.items() if k.startswith("web.test.time") and k.endswith(",resp]")), None)
            sec = tim["lastvalue"] if tim else ""
            when = _when(fail["lastclock"]) if fail.get("lastclock", "0") != "0" else "아직 결과 없음"
            ok = "정상" if fail.get("lastvalue") == "0" else "실패"
            t = f", {float(sec):.2f}초" if sec else ""
            usual_txt = ""
            st_t = usual.get(tim["itemid"]) if tim else None
            st_f = usual.get(fail.get("itemid", ""))
            if st_t:
                usual_txt = f" · 평소(24시간) 중앙 {st_t[2]:.2f}초, 느린 쪽 5% {st_t[3]:.2f}초"
            if st_f:
                usual_txt += f", 실패 {st_f[5]}번/{st_f[0]}번 점검"
            lines.append(f"- {SHOW_AS.get(name, name)}: {ok} (코드 {code}{t}, {when}){usual_txt}")
    # 서비스 가동률(SLA): 이번 기간(한 달) 동안 실제로 살아 있던 비율과 목표
    for sla in _api("sla.get", {"output": ["slaid", "name", "slo"]}):
        try:
            r = _api("sla.getsli", {"slaid": sla["slaid"], "periods": 1})
            v = r["sli"][0][0]
            p0 = r["periods"][0]
            down = int(v.get("downtime", 0))
            lines.append(f"가동률 [{sla['name']}] 이번 달({_when(p0['period_from'])}부터): {float(v['sli']):.3f}% (목표 {sla['slo']}%), 멈춘 시간 {down // 60}분 {down % 60}초")
        except Exception as e:  # 가동률 계산이 안 돼도 점검 결과는 보여 준다
            lines.append(f"가동률 [{sla['name']}]: 계산 못 함 ({type(e).__name__})")
    if opened:
        lines.append("지금 열린 경보:")
        lines += [f"- [{SEVERITY[int(p['severity'])]}] {p['name']} (발생 {_when(p['clock'])})" for p in opened]
    else:
        lines.append("지금 열린 경보: 없음")
    return "\n".join(lines)


# ---------- 쿠모니지 게임 서버 로그 (읽기만) ----------
# 쿠모니지 VM 에 전용 열쇠로 SSH 한다. VM 쪽에서 그 열쇠는 강제 명령(command=)으로
# "docker compose logs --tail 300 server" 한 줄에만 묶여 있어서, 무엇을 보내도 로그 출력 말고는 못 한다.
# 열쇠와 주소는 zabbix/keys/ (git 무시, setup_kumoniji_logs.sh 가 만듦).
K_KEY, K_KNOWN, K_HOST = "/keys/kumoniji_logs", "/keys/known_hosts", "/keys/kumoniji_host"
_REDACT = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "<이메일>"),
    (re.compile(r"(?i)(bearer\s+|token[=:]\s*|password[=:]\s*|secret[=:]\s*|authorization[=:]\s*)\S+"), r"\1<가림>"),
    (re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"), "<긴값>"),
    (re.compile(r"\b(\d{1,3}\.\d{1,3}\.\d{1,3})\.\d{1,3}\b"), r"\1.*"),
]


@mcp.tool()
def get_kumoniji_logs(lines: int = 80, keyword: str = "") -> str:
    """쿠모니지 게임 서버(구글 클라우드 VM 의 server 컨테이너) 최근 로그를 읽기만 한다. 최근 300줄 안에서 마지막 lines 줄(10~300)을 준다.
    keyword 를 주면 그 단어가 든 줄만(대소문자 무시) 고른다. 예: "error", "Traceback", "database".
    쿠모니지가 느리거나 응답이 없을 때, 재시작 전에 원인을 볼 때 쓴다. 이메일, 토큰, 긴 비밀값, IP 끝자리는 가려서 준다."""
    if not (os.path.exists(K_KEY) and os.path.exists(K_HOST)):
        return "쿠모니지 로그 보기는 아직 설정 전입니다 (실습 서버에서 zabbix/setup_kumoniji_logs.sh)."
    host = open(K_HOST, encoding="utf-8").read().strip()
    lines = max(10, min(int(lines), 300))
    try:
        r = subprocess.run(
            ["ssh", "-i", K_KEY, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
             "-o", f"UserKnownHostsFile={K_KNOWN}", "-o", "ConnectTimeout=10", f"kumoniji-logs@{host}"],
            capture_output=True, text=True, timeout=40)
    except subprocess.TimeoutExpired:
        return "쿠모니지 VM 에서 로그를 받지 못했습니다 (40초 초과)."
    if r.returncode != 0:
        return f"쿠모니지 VM 에서 로그를 받지 못했습니다 (코드 {r.returncode}): {r.stderr.strip()[-200:]}"
    rows = r.stdout.splitlines()
    if keyword:
        rows = [x for x in rows if keyword.lower() in x.lower()]
    rows = rows[-lines:]
    for pat, rep in _REDACT:
        rows = [pat.sub(rep, x) for x in rows]
    body = "\n".join(x[:400] for x in rows)[-12000:]
    head = f"쿠모니지 server 로그 {len(rows)}줄" + (f" ('{keyword}' 포함)" if keyword else "") + " (최근 300줄 안에서, 시각은 UTC)"
    return head + "\n" + (body or "(해당하는 줄 없음)")


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
