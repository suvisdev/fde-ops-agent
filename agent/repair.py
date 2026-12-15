"""수리 담당: 정해진 처치 목록(runbook)만 실행하고, 다른 담당이 다시 재서 나았는지 확인한 뒤 사건에 남긴다.

- AI 가 아니라 코드다. 처치 열쇠(SSH)를 AI 에게 주지 않기 위해서다. AI(진단 담당)는 처치를 권하고, 사람이 승인하고,
  이 코드가 실행하고, 진단 담당이 확인한다. 고친 쪽이 "나았다"를 스스로 판정하지 않는다(견제).
- 처치마다 auto(사람 없이 해도 되나)가 있다. 사용자에게 영향이 가는 처치는 늘 False.
- 흐름: 실행 → 코드로 빠른 확인(/health) → 진단 담당이 Zabbix 점검으로 다시 확인 → 결과(나음/안 나음/모름) → 사건 기록
"""
import asyncio
import re
import time

import incidents

RUNBOOK = {
    "쿠모니지 재시작": {
        "service": "kumoniji",
        "does": "쿠모니지 VM 에서 docker compose restart server 한 줄 (DB, 터널은 그대로)",
        "impact": "진행 중인 판은 서버 메모리에만 있어서 사라진다",
        "undo": "되돌릴 것 없음(재시작이라 이전 상태로 돌아갈 수 없음)",
        "auto": False,
        "check": "쿠모니지 백엔드와 쿠모니지 사이트",
    },
}

VERIFY_TASK = """[사건 {iid}] 수리 확인
방금 {at} 에 수리 담당이 '{action}'을 실행했다. 고친 쪽이 아니라 네가 다시 잰다.
get_service_checks 로 {check}의 지금 상태를 보고, {at} 이후에 측정된 값만 근거로 쓴다.
첫 줄은 반드시 아래 셋 중 하나:
확인: 나음      ({at} 이후 측정이 정상)
확인: 안 나음   ({at} 이후 측정이 실패)
확인: 모름      ({at} 이후 측정이 아직 없음)
그다음 근거(값과 측정 시각) 두세 줄. 끝 표시는 [[DONE]]."""

VERDICT = re.compile(r"확인\s*[:：]\s*(나음|안 나음|모름)")


def verdict_of(text: str) -> str:
    m = VERDICT.search(text or "")
    return m.group(1) if m else "모름"


async def run_and_verify(iid: str, action: str, by: str, execute, quick_check, ask_verifier,
                         wait_quick: float = 5, tries_quick: int = 12, wait_verify: float = 60, tries_verify: int = 3):
    """execute() -> 결과 글, quick_check() -> 'ok' 또는 상태 글, ask_verifier(task) -> 진단 담당의 답 글.
    시험에서는 모두 가짜를 넣는다(재시작 열쇠를 쓰지 않는다). 돌려주는 값: 사람에게 보낼 보고 글."""
    spec = RUNBOOK[action]
    at = time.strftime("%H:%M:%S")
    incidents.update(iid, action=action, approved_by=by)
    result = await execute()
    incidents.update(iid, action_result=result)

    quick = "?"
    for _ in range(tries_quick):  # 코드로 빠른 확인(서비스 /health)
        await asyncio.sleep(wait_quick)
        quick = await quick_check()
        if quick == "ok":
            break

    verdict, said = "모름", ""
    for i in range(tries_verify):  # Zabbix 점검은 1분마다라 처치 뒤 새 측정이 나올 때까지 기다리며 묻는다
        if i or wait_verify:
            await asyncio.sleep(wait_verify)
        try:
            said = await ask_verifier(VERIFY_TASK.format(iid=iid, at=at, action=action, check=spec["check"]))
        except Exception as e:
            said = f"확인: 모름 (진단 담당 응답 실패: {type(e).__name__})"
        verdict = verdict_of(said)
        if verdict != "모름":
            break

    if result.startswith("성공") and quick == "ok" and verdict == "나음":
        outcome = "resolved"
    elif verdict == "안 나음" or not result.startswith("성공") or quick != "ok":
        outcome = "not_resolved"
    else:
        outcome = "resolved"  # 코드 확인은 됐고 Zabbix 새 측정만 아직: 나음으로 두되 그렇게 적는다
    body = re.sub(r"\[\[[^\]]*\]\]", "", said).strip()
    verify = f"/health {quick}, 진단 담당: {verdict}"
    incidents.update(iid, verify=verify)
    incidents.close(iid, outcome)

    n, ok = incidents.stats(action)
    lines = [
        f"**수리 보고** · 사건 `{iid}`",
        f"- 한 일: {action} ({spec['does']}) → **{result}**",
        f"- 승인: {by} ({at})",
        f"- 확인: 서비스 /health **{quick}**, 진단 담당(고친 쪽이 아닌 담당) **{verdict}**",
        f"- 결과: **{incidents.OUTCOME[outcome]}**" + (" (Zabbix 새 측정은 아직, /health 로만 확인)" if verdict == "모름" and outcome == "resolved" else ""),
        f"- 되돌리기: {spec['undo']}",
        f"- 이 처치 기록: {n}번 중 {ok}번 나음",
    ]
    if outcome == "not_resolved":
        lines.append("- 다음: 재시작으로 안 풀리는 문제입니다. 코드나 DB 쪽일 수 있어 로그를 직접 봐 주세요.")
    if body:
        lines.append("\n진단 담당의 확인:\n" + body[:700])
    return "\n".join(lines), outcome


async def ask_diagnosis(task: str) -> str:
    """진단 담당(zabbix)에게 확인을 맡긴다. 따로 떠 있으면 A2A 로, 아니면 이 프로그램 안에서."""
    import team

    text, _ = await team.ask_spoke("zabbix", task)
    return text
