"""Zabbix 읽기 전용 MCP 서버 (숙제 02).

Zabbix API 중 '읽기' 메서드만 골라 AI 에이전트용 도구 3개로 감싼다.
- get_server_status   : 서버 지금 상태 (CPU, 부하, 메모리, 디스크, 가동 시간, 에이전트 응답)
- get_recent_problems : 최근 경보(트리거로 잡힌 문제)
- search_logs         : syslog, auth.log 에서 단어 찾기

API 토큰은 환경 변수 ZABBIX_API_TOKEN (서버의 zabbix/mcp.env) 에만 있고, 도구 결과에는 나오지 않는다.
"""
import datetime as dt
import logging
import os

import httpx
from mcp.server.fastmcp import FastMCP

ZABBIX_URL = os.environ.get("ZABBIX_URL", "http://zabbix-web:8080/api_jsonrpc.php")
TOKEN = os.environ.get("ZABBIX_API_TOKEN", "")
DEFAULT_HOST = os.environ.get("ZABBIX_DEFAULT_HOST", "Zabbix server")
KST = dt.timezone(dt.timedelta(hours=9))

# 이 서버가 부를 수 있는 Zabbix 메서드. 전부 읽기(.get)다. 쓰기(create, update, delete)는 넣지 않는다.
ALLOWED_METHODS = {"host.get", "item.get", "history.get", "problem.get"}

LOG_ITEMS = {
    "syslog": "log[/var/log/syslog,,,,skip]",
    "auth": "log[/var/log/auth.log,,,,skip]",
}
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
    "system.uptime": "가동 시간",
}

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


@mcp.tool()
def get_server_status(host: str = DEFAULT_HOST) -> str:
    """서버의 지금 상태를 한눈에 본다: CPU 사용률, 부하(1/5/15분), 메모리, 디스크 사용률, 가동 시간, 에이전트 응답.
    "서버 괜찮아?", "느린데 왜 그래?" 같은 질문에 가장 먼저 쓴다. host 는 Zabbix 호스트 이름(기본 "Zabbix server")."""
    items = _api("item.get", {
        "output": ["key_", "lastvalue", "units", "lastclock"],
        "host": host,
        "filter": {"key_": list(STATUS_KEYS)},
    })
    if not items:
        return f"호스트 '{host}' 의 항목을 찾지 못했습니다."
    by_key = {i["key_"]: i for i in items}
    lines = [f"[{host}] 지금 상태"]
    for key, label in STATUS_KEYS.items():
        i = by_key.get(key)
        if not i or i["lastclock"] == "0":
            lines.append(f"- {label}: 값 없음")
            continue
        lines.append(f"- {label}: {_fmt(i['lastvalue'], i['units'])} (측정 {_when(i['lastclock'])})")
    return "\n".join(lines)


@mcp.tool()
def get_recent_problems(hours: int = 24, limit: int = 20) -> str:
    """최근 hours 시간 동안 Zabbix 가 잡은 문제(경보)를 최신순으로 본다. 아직 열린 문제와 최근에 풀린 문제를 함께 보여 준다.
    "요즘 무슨 문제 있었어?", "장애 경보 떴어?" 같은 질문에 쓴다. hours 는 1~168, limit 는 1~50."""
    hours = max(1, min(int(hours), 168))
    limit = max(1, min(int(limit), 50))
    since = int(dt.datetime.now().timestamp()) - hours * 3600
    problems = _api("problem.get", {
        "output": ["name", "severity", "clock", "r_clock"],
        "time_from": since,
        "recent": True,
        "sortfield": ["eventid"],
        "sortorder": "DESC",
        "limit": limit,
    })
    if not problems:
        return f"최근 {hours}시간 동안 잡힌 문제가 없습니다."
    lines = [f"최근 {hours}시간 문제 {len(problems)}건 (최신순)"]
    for p in problems:
        state = "열림" if p["r_clock"] == "0" else f"해결 {_when(p['r_clock'])}"
        lines.append(f"- [{SEVERITY[int(p['severity'])]}] {p['name']} — 발생 {_when(p['clock'])}, {state}")
    return "\n".join(lines)


@mcp.tool()
def search_logs(keyword: str = "", source: str = "all", minutes: int = 60, limit: int = 20) -> str:
    """서버 로그에서 keyword 가 들어간 최근 줄을 찾는다(대소문자 무시). keyword 를 비우면 최근 줄을 그대로 보여 준다.
    source: "syslog"(시스템 전반), "auth"(로그인, sudo, ssh 기록), "all"(둘 다).
    예: 로그인 실패는 keyword="Failed password", source="auth". minutes 는 1~10080(7일), limit 는 1~100."""
    if source not in ("all", *LOG_ITEMS):
        return 'source 는 "all", "syslog", "auth" 중 하나여야 합니다.'
    minutes = max(1, min(int(minutes), 10080))
    limit = max(1, min(int(limit), 100))
    wanted = LOG_ITEMS.values() if source == "all" else [LOG_ITEMS[source]]
    items = _api("item.get", {
        "output": ["itemid", "key_"],
        "host": DEFAULT_HOST,
        "filter": {"key_": list(wanted)},
    })
    if not items:
        return "로그 수집 항목을 찾지 못했습니다."
    name_of = {i["itemid"]: ("auth" if "auth.log" in i["key_"] else "syslog") for i in items}
    since = int(dt.datetime.now().timestamp()) - minutes * 60
    rows = _api("history.get", {
        "history": 2,  # 2 = 로그 값
        "itemids": list(name_of),
        "time_from": since,
        "sortfield": "clock",
        "sortorder": "DESC",
        "limit": 2000,
    })
    capped = len(rows) >= 2000
    kw = keyword.lower()
    hits = [r for r in rows if kw in r["value"].lower()][:limit]
    title = f"'{keyword}' 이(가) 들어간 줄" if keyword else "최근 줄"
    note = " — 최근 2000줄까지만 봤으니 minutes 를 줄여 다시 찾아보세요" if capped else ""
    if not hits:
        return f"최근 {minutes}분 {source} 로그에서 {title}이 없습니다. (살펴본 줄 {len(rows)}개{note})"
    lines = [f"최근 {minutes}분 {source} 로그 {title} {len(hits)}개 (최신순, 살펴본 줄 {len(rows)}개{note})"]
    for r in hits:
        lines.append(f"- [{name_of[r['itemid']]} {_when(r['clock'])}] {r['value'][:300]}")
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
