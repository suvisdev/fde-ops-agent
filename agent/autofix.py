"""Sentry 오류 → 수리 PR 요청 (12-16, 2단계: PR 까지, 머지는 사람).

코드팀(그림자 모드)이 원인과 고칠 안을 쓰고 마지막 줄에 '수리 요청: 예/아니요' 를 적는다.
'예' 이고 아래 조건이 모두 맞으면, 봇이 Mova 저장소의 GitHub Actions 워크플로(sentry-autofix.yml)를 깨운다.
그 워크플로가 깨끗한 러너에서 헤드리스 Claude Code 로 고치고 시험을 돌린 뒤 '초안 PR' 을 연다. 머지는 사람만 한다.

이 봇이 하는 일은 '워크플로 깨우기' 하나뿐이다. 코드를 쓰거나 올리지 않는다.
- 열쇠 GITHUB_DISPATCH_TOKEN: 그 저장소의 Actions 쓰기(워크플로 실행) 권한만 있는 fine-grained 토큰. 코드 쓰기 권한 없음.
- AUTOFIX=pr 일 때만 켜진다. 열쇠가 없거나 AUTOFIX 가 다르면 지금처럼 분석만 한다.
- 대상 서비스 AUTOFIX_SERVICES(기본 mova), 하루 AUTOFIX_PER_DAY 번(기본 3)까지. 횟수는 /data 에 남겨 봇을 다시 켜도 이어진다.
- 워크플로에 넘기는 글(분석)은 바깥에서 온 오류 글이 섞인 자료다. 워크플로 쪽이 그것을 지시로 따르지 않게 막는다.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

MODE = os.environ.get("AUTOFIX", "")
TOKEN = os.environ.get("GITHUB_DISPATCH_TOKEN", "")
REPO = os.environ.get("AUTOFIX_REPO", "suvisdev/suvisdev.cloud")
WORKFLOW = os.environ.get("AUTOFIX_WORKFLOW", "sentry-autofix.yml")
REF = os.environ.get("AUTOFIX_REF", "main")
SERVICES = {s.strip() for s in os.environ.get("AUTOFIX_SERVICES", "mova").split(",") if s.strip()}
PER_DAY = int(os.environ.get("AUTOFIX_PER_DAY", "3"))
LOG = os.environ.get("AUTOFIX_LOG", "/data/autofix_log.json")
MAX_ANALYSIS = 3500  # 워크플로 입력 크기 제한 안쪽으로

ASK = re.compile(r"수리\s*요청\s*[:：]\s*\**\s*(예|아니요|아니오)", re.M)


def enabled() -> bool:
    return MODE == "pr" and bool(TOKEN)


def wants_fix(analysis: str) -> bool:
    """코드팀 보고의 '맨 마지막 줄'이 '수리 요청: 예' 인가. 다른 곳(오류 글을 옮겨 적은 부분 등)에 있는 것은 보지 않는다.
    마지막 줄이 수리 요청 줄이 아니면 아니요로 본다(12-16 레드팀: 공격 글을 옮겨 적고 자기 줄을 빠뜨리는 경우 막기)."""
    lines = [x for x in (analysis or "").strip().splitlines() if x.strip()]
    found = ASK.findall(lines[-1]) if lines else []
    return bool(found) and found[-1] == "예"


def has_verdict(analysis: str) -> bool:
    """마지막 줄이 '수리 요청: 예/아니요' 줄인가. 없으면 코드팀이 판단을 끝내지 못한 것이다."""
    lines = [x for x in (analysis or "").strip().splitlines() if x.strip()]
    return bool(lines) and bool(ASK.findall(lines[-1]))


def _load(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return [x for x in json.load(f) if isinstance(x, (int, float))]
    except (OSError, ValueError):
        return []


def under_limit(path: str = LOG, now: float | None = None) -> bool:
    now = now or time.time()
    return sum(1 for t in _load(path) if now - t < 86400) < PER_DAY


def note_sent(path: str = LOG, now: float | None = None):
    now = now or time.time()
    keep = [t for t in _load(path) if now - t < 86400] + [now]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(keep, f)


def decide(service: str, analysis: str, path: str = LOG) -> str:
    """보낼지 말지와 그 이유. 'send' 면 보낸다."""
    if not enabled():
        return "off"
    if service not in SERVICES:
        return "service"
    if not has_verdict(analysis):
        return "no_verdict"
    if not wants_fix(analysis):
        return "no_fix"
    if not under_limit(path):
        return "limit"
    return "send"


def inputs(issue: str, service: str, title: str, analysis: str) -> dict:
    return {"issue_id": str(int(issue)), "service": service[:20], "title": (title or "")[:200],
            "analysis": (analysis or "")[:MAX_ANALYSIS]}


def dispatch(issue: str, service: str, title: str, analysis: str) -> tuple[bool, str]:
    """워크플로를 깨운다. (성공, 사람에게 보일 한 줄). 토큰은 어디에도 적지 않는다."""
    url = f"https://api.github.com/repos/{REPO}/actions/workflows/{WORKFLOW}/dispatches"
    body = json.dumps({"ref": REF, "inputs": inputs(issue, service, title, analysis)}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "fde-ops-agent"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            ok = r.status in (200, 204)
    except urllib.error.HTTPError as e:
        return False, f"수리 요청 실패 (GitHub {e.code}). 열쇠 권한이나 워크플로 파일을 확인해 주세요."
    except (urllib.error.URLError, TimeoutError) as e:
        return False, f"수리 요청 실패 (연결: {type(e).__name__})."
    return ok, f"https://github.com/{REPO}/actions/workflows/{WORKFLOW}"


REASON = {"service": "이 서비스는 아직 수리 요청 대상이 아님", "no_fix": "코드팀이 고칠 필요 없다고 봄",
          "no_verdict": "코드팀 보고 끝에 수리 요청 줄이 없음(판단을 끝내지 못함)",
          "limit": f"오늘 수리 요청 한도({PER_DAY}번)를 다 씀"}
