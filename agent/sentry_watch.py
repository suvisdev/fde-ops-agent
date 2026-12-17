"""Sentry 새 오류 지켜보기 (12-16, 코드팀 그림자 모드).

디스코드 봇이 SENTRY_POLL_MIN 분(기본 10)마다 MCP 의 get_recent_errors 로 최근 오류 목록을 읽는다.
처음 보는 issue 가 있으면 채널에 알리고 스레드에서 운영 팀에 "[Sentry] 새 오류 ..."를 맡긴다 → 상황실이 코드팀부터 부른다.
코드팀은 오류와 코드를 읽고 원인과 고칠 안만 적는다. 아무것도 바꾸지 않는다(PR, 배포, 재시작 없음).

- 이미 본 issue 번호는 /data/sentry_seen.json 에 남긴다. 처음 켤 때는 지금 있는 오류를 '본 것'으로만 적고 분석하지 않는다(밀린 것 폭주 방지).
- Sentry 읽기 열쇠가 없으면 목록 대신 안내 글이 오고, 아무것도 하지 않는다.
- 비용 보호는 봇이 한다(1시간에 3건까지).
"""
import json
import os
import re

SEEN_FILE = os.environ.get("SENTRY_SEEN", "/data/sentry_seen.json")
POLL_MIN = int(os.environ.get("SENTRY_POLL_MIN", "10"))
WINDOW_MIN = 180  # 이 몇 분 안에 처음 생긴 오류만 본다(봇이 잠깐 꺼져 있어도 놓치지 않게 넉넉히)
HEAD = "Sentry 오류 ("
ROW = re.compile(r"^- issue (\d+) \[([^\]]*)\] (.+?) · ", re.M)
SERVICE = {"mova": "mova", "news": "news", "home-ai": "home_ai"}
ORG = os.environ.get("SENTRY_ORG", "suvisdev")


def issue_url(issue: str) -> str:
    """사람이 원본(호출 경로 전체, 요청별 기록)을 보러 갈 Sentry 화면 주소. 로그인은 사람 몫."""
    return f"https://{ORG}.sentry.io/issues/{int(issue)}/"


def text_of(result) -> str:
    """MCP 도구 결과(문자열, 또는 {'type':'text','text':...} 목록) → 글."""
    if isinstance(result, str):
        return result
    if isinstance(result, (list, tuple)):
        return "\n".join(x.get("text", "") if isinstance(x, dict) else str(x) for x in result)
    return str(result)


def parse(text: str):
    """get_recent_errors 결과 → [(issue 번호, 서비스, 제목)]. 목록이 아니면(열쇠 없음, 오류) None."""
    if not text.startswith(HEAD):
        return None
    return [(m.group(1), m.group(2), m.group(3)) for m in ROW.finditer(text)]


def load_seen(path: str = SEEN_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            return set(json.load(f))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return set()


def save_seen(seen: set, path: str = SEEN_FILE):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(sorted(seen)[-500:], f)


def pick_new(rows, path: str = SEEN_FILE):
    """처음 보는 issue 만 돌려주고 본 것으로 적는다. 처음 켤 때는 적기만 하고 [] 를 돌려준다."""
    if rows is None:
        return []
    seen = load_seen(path)
    first = seen is None
    seen = seen or set()
    new = [r for r in rows if r[0] not in seen]
    if new or first:
        save_seen(seen | {r[0] for r in rows}, path)
    return [] if first else new


def unsee(issue: str, path: str = SEEN_FILE):
    """'본 것'에서 뺀다. 분석 한도에 걸린 오류를 버리지 않고 다음 확인 때 다시 받게 한다(처음 생긴 지 WINDOW_MIN 분 안이면)."""
    seen = load_seen(path)
    if seen and issue in seen:
        save_seen(seen - {issue}, path)


def question(issue: str, service: str, title: str) -> str:
    return (f"[Sentry] 새 오류 issue {issue} ({service}): {title}\n"
            "이 오류의 원인을 코드에서 찾고 고칠 안을 써 줘. 너는 아무것도 바꾸지 않는다. 마지막 줄에 수리 요청 예/아니요.")


async def poll(fetch, path: str = SEEN_FILE):
    """fetch(args) -> get_recent_errors 결과. 새 오류 [(issue, 서비스, 제목)]."""
    return pick_new(parse(text_of(await fetch({"hours": 24, "new_within_minutes": WINDOW_MIN}))), path)
