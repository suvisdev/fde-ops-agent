"""사건 기록: 증상 → 진단 → 처치(누가 승인) → 확인 → 결과를 한 줄로 쌓는다.

사람은 잊어도 기록은 안 잊는다. 새 경보가 오면 같은 서비스의 지난 사건을 꺼내 진단에 넘긴다
("지난번 같은 증상은 X 였고 Y 로 풀렸다"). 처치별 성공 횟수는 승인 버튼에 같이 보여 준다.

  /data/incidents.db  (봇 볼륨, INCIDENT_DB 로 바꿀 수 있음)

결과(outcome) 값
  open           아직 진행 중
  resolved       처치 뒤 확인까지 끝나 나았다
  self_resolved  처치 없이 Zabbix 가 해결로 봤다(잠깐 끊김, PC 다시 켬 등)
  not_resolved   처치했지만 확인해 보니 안 나았다
"""
import os
import re
import sqlite3
import time
import uuid

DB = os.environ.get("INCIDENT_DB", "/data/incidents.db")

SERVICES = [("쿠모니지", "kumoniji"), ("kumoniji", "kumoniji"), ("mova", "mova"), ("홈 ai", "home_ai"),
            ("news", "news"), ("arda", "arda"), ("wsl", "wsl"), ("디스크", "server"), ("zabbix server", "server"), ("실습 서버", "server")]
OUTCOME = {"open": "진행 중", "resolved": "처치 뒤 나음", "self_resolved": "저절로 풀림", "not_resolved": "처치했지만 안 나음",
           "analysed": "분석만 함(그림자 모드)", "pr_requested": "분석 뒤 수리 PR 요청(머지는 사람)",
           "analysis_failed": "코드팀 분석 실패(사람이 원본 확인)"}  # Sentry 오류: 코드팀이 고칠 안만 적고 닫는다
COLS = ["id", "opened_at", "opened_ts", "source", "service", "symptom", "diagnosis", "action", "approved_by",
        "action_result", "verify", "outcome", "closed_at", "took_min", "thread"]


def _db():
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute(f"CREATE TABLE IF NOT EXISTS incidents ({', '.join(c + (' TEXT PRIMARY KEY' if c == 'id' else '') for c in COLS)})")
    return con


def now() -> str:
    return time.strftime("%m-%d %H:%M")


def service_of(text: str) -> str:
    t = (text or "").lower()
    return next((s for k, s in SERVICES if k in t), "other")


def symptom_of(title: str) -> str:
    """'Problem: X' / 'Resolved in 1m 59s: X' → X"""
    return re.sub(r"^(Problem|Resolved[^:]*):\s*", "", (title or "").strip())


def open_incident(source: str, symptom: str, service: str | None = None, thread: str = "") -> str:
    """같은 증상의 사건이 아직 열려 있으면 그 사건을 이어 쓴다(같은 경보가 두 번 와도 사건은 하나)."""
    service = service or service_of(symptom)
    with _db() as con:
        row = con.execute("SELECT id FROM incidents WHERE symptom=? AND outcome='open' ORDER BY opened_ts DESC LIMIT 1", (symptom,)).fetchone()
        if row:
            return row["id"]
        iid = f"sg-{time.strftime('%m%d-%H%M')}-{uuid.uuid4().hex[:4]}"
        con.execute(f"INSERT INTO incidents ({', '.join(COLS)}) VALUES ({', '.join('?' * len(COLS))})",
                    (iid, now(), time.time(), source, service, symptom, "", "", "", "", "", "open", "", "", thread))
    return iid


def update(iid: str, **fields):
    bad = set(fields) - set(COLS)
    if bad:
        raise ValueError(f"없는 칸: {bad}")
    if not iid or not fields:
        return
    with _db() as con:
        con.execute(f"UPDATE incidents SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), iid))


def get(iid: str) -> dict | None:
    with _db() as con:
        r = con.execute("SELECT * FROM incidents WHERE id=?", (iid,)).fetchone()
    return dict(r) if r else None


def close(iid: str, outcome: str):
    inc = get(iid)
    if not inc:
        return
    took = round((time.time() - float(inc["opened_ts"])) / 60)
    update(iid, outcome=outcome, closed_at=now(), took_min=str(took))


def resolved_by_zabbix(title: str) -> str | None:
    """Zabbix 의 'Resolved in …: X' 알림. 처치 없이 풀렸으면 self_resolved 로 닫는다.
    처치 뒤 확인을 기다리는 중이면(이미 action 이 있으면) 결과는 수리 쪽이 정하므로 그대로 둔다."""
    symptom = symptom_of(title)
    with _db() as con:
        row = con.execute("SELECT id, action FROM incidents WHERE symptom=? AND outcome='open' ORDER BY opened_ts DESC LIMIT 1", (symptom,)).fetchone()
    if not row:
        return None
    if not row["action"]:
        close(row["id"], "self_resolved")
    return row["id"]


def _words(text: str) -> set:
    return {w for w in re.findall(r"[0-9A-Za-z가-힣]+", (text or "").lower()) if len(w) > 1}


def past(service: str, symptom: str, n: int = 3, exclude: str = "") -> list[dict]:
    """같은 서비스의 끝난 사건 중 증상 낱말이 많이 겹치는 순, 같으면 최근 순."""
    with _db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM incidents WHERE service=? AND outcome!='open' AND id!=? ORDER BY opened_ts DESC LIMIT 50", (service, exclude))]
    w = _words(symptom)
    rows.sort(key=lambda r: (len(w & _words(r["symptom"])), float(r["opened_ts"])), reverse=True)
    return rows[:n]


def line(r: dict) -> str:
    s = f"- {r['opened_at']} {r['symptom'][:60]} → {OUTCOME.get(r['outcome'], r['outcome'])}"
    if r.get("took_min"):
        s += f" ({r['took_min']}분)"
    if r.get("action"):
        s += f", 처치: {r['action']}" + (f"(승인 {r['approved_by']})" if r.get("approved_by") else "")
    if r.get("verify"):
        s += f", 확인: {r['verify'][:80]}"
    if r.get("diagnosis"):
        s += f"\n  당시 진단: {r['diagnosis'][:160]}"
    return s


def past_text(service: str, symptom: str, exclude: str = "") -> str:
    rows = past(service, symptom, exclude=exclude)
    if not rows:
        return ""
    return "지난 비슷한 사건(기록, 그때의 값이다. 지금과 다를 수 있다):\n" + "\n".join(line(r) for r in rows)


def stats(action: str) -> tuple[int, int]:
    """처치 하나가 지금까지 몇 번 승인됐고, 그중 확인까지 나은 것이 몇 번인지."""
    with _db() as con:
        rows = con.execute("SELECT outcome FROM incidents WHERE action=? AND outcome!='open'", (action,)).fetchall()
    return len(rows), sum(1 for r in rows if r["outcome"] == "resolved")


def recent(n: int = 10) -> list[dict]:
    with _db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM incidents ORDER BY opened_ts DESC LIMIT ?", (n,))]
