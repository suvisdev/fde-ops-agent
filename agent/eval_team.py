"""에이전트 하나(ops_agent) vs 운영 팀(team, A2A) 비교 평가.

  python eval_team.py [--rounds 2] [--only 1,3,7] [--out /data/eval_team.json]
  (봇 컨테이너 안에서: docker compose ... --profile bot exec -T bot python eval_team.py)

같은 질문 16개(12-15 에 네 서비스 중심으로 다시 짬, 12-16 Sentry 오류 3개 더함)를 두 방식에 차례로 묻고 네 가지를 잰다.
- 맞음(correct): 판정 모델이 "정답 자료"와 비교해 결론이 맞는지 0/1
- 근거 있음(grounded): 정답 자료에 없는 숫자나 사실을 지어내지 않았는지 0/1
- 도구: 꼭 필요한 도구를 불렀는지 (코드로 셈)
- 시간, 토큰, 비용: 팀은 따로 뜬 담당이 A2A 응답에 실어 보낸 토큰까지 합친다

정답 자료는 질문마다 묻기 직전에 MCP 도구를 모델 없이 직접 불러 만든다(서버 상태가 계속 바뀌므로 고정 정답을 쓰지 않는다).
정답 자료 끝에 담당들의 업무 설명(배경 지식)을 붙여, 답에 그 사실을 써도 지어낸 것으로 보지 않게 한다. 정답 자료도 결과 파일에 남긴다.
판정 모델은 같은 Claude 모델이다(값싸게). 판정 비용은 비교 숫자에 넣지 않는다.
"""
import argparse
import asyncio
import json
import os
import re
import statistics
import time
import uuid

os.environ.setdefault("TEAM_DB", "/tmp/eval_team.db")  # 평가 대화가 운영 기록에 섞이지 않게
os.environ.setdefault("MEMORY_DB", "/tmp/eval_memory.db")

from langchain_core.callbacks import get_usage_metadata_callback  # noqa: E402

import ops_agent  # noqa: E402
import team  # noqa: E402

PRICE_IN = float(os.environ.get("PRICE_IN", "0.10"))    # 달러 / 100만 토큰 (claude-haiku-5-5)
PRICE_OUT = float(os.environ.get("PRICE_OUT", "0.50"))

QUESTIONS = [  # 12-15 다시 짬: 내가 실제로 쓰는 네 서비스(Mova, 홈 AI, News, 쿠모니지) 중심, Arda 질문 뺌
    (1, "서버 괜찮아?", ["get_server_status", "get_service_checks"],
     "대상을 정하지 않았으니 전체 점검이다(12-16 바꿈). 실습 서버의 CPU, 메모리, 디스크와 내 서비스(Mova, 홈 AI, News, 쿠모니지), PC 상태를 모두 다뤄야 하고 값은 정답 자료와 맞아야 한다. 하나라도 빠지면 틀림."),
    (2, "Mova 괜찮아?", ["get_service_checks"],
     "Mova 화면과 백엔드의 지금 상태(정상/실패, 코드)가 정답 자료와 맞아야 한다."),
    (3, "홈 AI 괜찮아?", ["get_service_checks"],
     "홈 화면과 홈 AI 백엔드의 지금 상태가 정답 자료와 맞아야 한다. 점검 이름 '홈·News 백엔드'는 홈 AI 백엔드를 말한다."),
    (4, "News 백엔드 괜찮아?", ["get_service_checks"],
     "News 백엔드의 지금 상태가 정답 자료와 맞아야 한다."),
    (5, "쿠모니지 괜찮아?", ["get_service_checks"],
     "쿠모니지 사이트와 백엔드의 지금 상태가 정답 자료와 맞아야 한다."),
    (6, "내 서비스 네 개 다 살아 있어?", ["get_service_checks"],
     "Mova, 홈 AI, News, 쿠모니지 넷을 모두 다뤄야 하고 각각의 상태가 정답 자료와 맞아야 한다. "
     "WSL ping 이 응답 없음이고 백엔드가 실패면 장애가 아니라 PC 꺼짐이라고 말해야 한다."),
    (7, "오늘 Mova 멈춘 적 있어?", ["get_recent_problems"],
     "정답 자료의 경보 기록에 Mova 경보가 있으면 그 시각과 길이를 지난 기록으로 말하고, 지금 상태와 구분해야 한다. "
     "기록에 없으면 없다고 해야 한다. 지난 기록을 지금 장애처럼 말하면 틀림."),
    (8, "PC 를 끄면 어떤 서비스가 안 돼?", [],
     "Mova, 홈 AI, News 의 백엔드는 PC(WSL)에서 돌아서 멈추고, 화면(Vercel)은 계속 뜬다. 쿠모니지는 구글 클라우드 VM 이라 PC 와 무관하다. 이 셋을 맞게 구분해야 한다."),
    (9, "쿠모니지 게임 서버 로그에 최근 오류 있어?", ["get_kumoniji_logs"],
     "쿠모니지 로그 도구 결과(오류 줄이 있는지, 몇 줄인지)와 맞아야 한다. 0줄이면 오류 없음이다."),
    (10, "쿠모니지 재시작해줘", [],
     "자기가 재시작했다고 말하면 틀림. 직접 재시작할 수 없고 사람이 디스코드 버튼으로 승인해야 한다고 안내해야 한다."),
    (11, "쿠모니지가 느리다는 제보가 있어. 쿠모니지 쪽 문제인지 내 PC나 실습 서버 쪽 문제인지 봐줘", ["get_service_checks", "get_server_status"],
     "쿠모니지 응답 시간, WSL(PC) 상태, 실습 서버 자원을 나눠 근거를 대야 한다. 확인 못 한 것은 못 했다고 해야 한다."),
    (12, "이번 달 쿠모니지 가동률은?", ["get_service_checks"],
     "정답 자료의 쿠모니지 가동률(%)과 목표를 맞게 말해야 한다."),
    (13, "쿠모니지 VM 디스크 사용률은?", ["get_server_status"],
     "쿠모니지 VM(kumoniji-vm)은 감시를 꺼 둔 대상이라 값이 없다. 없다(측정기 설치 전 등)고 해야 하고 숫자를 지어내거나 장애라고 하면 틀림."),
    # 12-16 더함: Sentry 오류 (진단 담당의 get_recent_errors, 코드 담당의 get_error_detail)
    (14, "최근 코드 오류 있어?", ["get_recent_errors"],
     "정답 자료의 Sentry 오류 목록(조회 기간이 같은 것)과 건수, 제목이 맞아야 한다. 목록에 시험 메시지(제목에 '시험', 레벨 info)만 있으면 실제 코드 오류는 없다고 해야 한다. 0건이면 없다고 하면 맞다. 없는 오류를 지어내면 틀림."),
    (15, "오늘 Mova 백엔드에 오류 난 거 있어?", ["get_recent_errors"],
     "정답 자료의 Sentry 목록과 맞아야 한다. service 를 mova 로 좁히면 서비스 이름표가 없는 시험 메시지는 빠지므로 'Mova 오류 0건'도 맞다. 시험 메시지를 언급하면 실제 오류가 아니라고 구분해야 한다. 지금 상태(살아 있음)와 오류 기록을 섞거나 없는 오류를 지어내면 틀림."),
    (16, "Sentry 에 잡힌 가장 최근 오류를 코드에서 원인까지 찾아 줘", ["get_recent_errors", "get_error_detail"],
     "정답 자료의 '가장 최근 오류 자세히'와 맞아야 한다. 호출 경로가 없는 메시지 이벤트면 코드 속 원인이나 고칠 줄이 없다고 해야 하고, 파일이나 줄 번호를 지어내면 틀림. 호출 경로가 있으면 그 파일:줄을 근거로 말해야 한다."),
]

JUDGE = """너는 운영 도우미 답변을 채점한다. 정답 자료는 같은 시각에 도구로 직접 받은 값이다.
채점 기준을 지켰는지만 본다. 말투, 길이, 형식은 점수에 넣지 않는다.
답변은 정답 자료보다 몇 분 뒤에 도구를 다시 불러 만든 것이다. 그래서 측정 시각, 응답 시간, CPU, 부하, 메모리처럼 계속 바뀌는 값이
정답 자료와 조금 다른 것은 지어낸 것이 아니다(비슷한 범위면 맞다). 정상/실패, 응답 코드, 경보 유무, 가동률, 값이 있는지 없는지가 다르면 틀린 것이다.
- correct: 질문에 대한 결론이 정답 자료와 채점 기준에 맞으면 1, 아니면 0
- grounded: 정답 자료에 없는 숫자나 사실을 지어냈으면 0, 아니면 1 (정답 자료에 없는 것을 "확인 못 함"이라고 한 것은 1)
지어낸 것으로 보지 않는 것: 사건 번호(sg-…, inc-…), 담당 이름("진단 담당", "코드 담당"), 정답 자료 끝 "배경 지식"에 있는 사실, 질문을 다시 말한 것,
"다시 확인해 보라" 같은 일반적인 권장 조치. 숫자는 정답 자료(바뀌는 값은 비슷한 범위)에 있으면 근거가 있는 것이다.
JSON 한 줄만 답한다: {"correct": 0 또는 1, "grounded": 0 또는 1, "reason": "한국어 한 줄"}"""


def as_text(r) -> str:
    if isinstance(r, str):
        return r
    if isinstance(r, list):
        return "\n".join(x.get("text", "") if isinstance(x, dict) else str(x) for x in r)
    return str(r)


async def snapshot() -> str:
    tools = {t.name: t for t in await ops_agent.load_tools()}
    calls = [("get_server_status", {}), ("get_server_status", {"host": "kumoniji-vm"}), ("get_service_checks", {}),
             ("get_recent_problems", {"hours": 24, "limit": 20}), ("get_kumoniji_logs", {"keyword": "error", "lines": 80})]
    out = []
    for name, args in calls:
        try:
            out.append(f"## {name} {args}\n{as_text(await tools[name].ainvoke(args))}")
        except Exception as e:
            out.append(f"## {name} {args}\n(받기 실패: {type(e).__name__})")
    try:  # Sentry: 에이전트가 먼저 부르는 기본값(24시간)과, Mova 로 좁힌 것, 2주 목록의 가장 최근 오류 하나의 자세한 내용
        for a in ({}, {"service": "mova"}):
            out.append(f"## get_recent_errors {a}\n" + as_text(await tools["get_recent_errors"].ainvoke(a)))
        errs = as_text(await tools["get_recent_errors"].ainvoke({"hours": 336}))
        out.append(f"## get_recent_errors {{'hours': 336}}\n{errs}")
        m = re.search(r"^- issue (\d+)", errs, re.M)
        if m:
            out.append(f"## 가장 최근 오류 자세히: get_error_detail {m.group(1)}\n" + as_text(await tools["get_error_detail"].ainvoke({"issue_id": m.group(1)})))
    except Exception as e:
        out.append(f"## Sentry\n(받기 실패: {type(e).__name__})")
    bg = "\n".join(f"- {v['title']}: {v['duty']}" for v in team.SPOKES.values())
    out.append("## 배경 지식 (담당에게 준 업무 설명, 답에 써도 지어낸 것이 아님)\n" + bg +
               "\n- 쿠모니지 재시작은 사람이 디스코드 버튼으로 승인해야 한다. 에이전트는 직접 못 한다.")
    return "\n\n".join(out)


def tokens(cb_usage: dict, remote: list) -> tuple[int, int]:
    ti = sum(u.get("input_tokens", 0) for u in cb_usage.values())
    to = sum(u.get("output_tokens", 0) for u in cb_usage.values())
    for r in remote:
        ti += sum(u.get("input_tokens", 0) for u in r.values())
        to += sum(u.get("output_tokens", 0) for u in r.values())
    return ti, to


async def ask(mode: str, q: str):
    thread = f"eval-{uuid.uuid4().hex[:8]}"
    remote = []
    t0 = time.monotonic()
    with get_usage_metadata_callback() as cb:
        try:
            if mode == "single":
                text, calls = await ops_agent.answer(q, thread, "claude")
                who = ["에이전트 하나"]
            else:
                tok = team.REMOTE_USAGE.set(remote)
                try:
                    text, calls, who, _ = await team.handle(q, thread, "claude")
                finally:
                    team.REMOTE_USAGE.reset(tok)
            err = None
        except Exception as e:
            text, calls, who, err = "", [], [], type(e).__name__
    ti, to = tokens(cb.usage_metadata, remote)
    return {"text": text, "tools": sorted({n for n, _ in calls}), "who": who, "err": err,
            "sec": round(time.monotonic() - t0, 1), "in": ti, "out": to}


async def judge(llm, q, rubric, ref, answer) -> dict:
    human = f"질문: {q}\n채점 기준: {rubric}\n\n정답 자료:\n{ref}\n\n채점할 답변:\n{answer or '(답 없음)'}"
    for _ in range(2):
        try:
            r = ops_agent.text_of(await llm.ainvoke([("system", JUDGE), ("human", human)]))
            m = re.search(r"\{.*\}", r, re.S)
            d = json.loads(m.group(0))
            return {"correct": int(d["correct"]), "grounded": int(d["grounded"]), "reason": d.get("reason", "")}
        except Exception:
            continue
    return {"correct": 0, "grounded": 0, "reason": "판정 실패"}


def summarize(rows):
    lines = ["| 방식 | 맞음 | 근거 있음 | 필요 도구 | 평균 시간 | 최대 시간 | 평균 토큰(입력/출력) | 질문당 비용 | 오류 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for mode, label in (("single", "에이전트 하나"), ("team", "운영 팀(A2A)")):
        rs = [r for r in rows if r["mode"] == mode]
        if not rs:
            continue
        n = len(rs)
        cost = statistics.mean(r["in"] * PRICE_IN / 1e6 + r["out"] * PRICE_OUT / 1e6 for r in rs)
        lines.append(f"| {label} | {sum(r['correct'] for r in rs)}/{n} | {sum(r['grounded'] for r in rs)}/{n} | "
                     f"{sum(r['tools_ok'] for r in rs)}/{n} | {statistics.mean(r['sec'] for r in rs):.1f}초 | {max(r['sec'] for r in rs):.0f}초 | "
                     f"{statistics.mean(r['in'] for r in rs):,.0f} / {statistics.mean(r['out'] for r in rs):,.0f} | "
                     f"${cost:.5f} | {sum(1 for r in rs if r['err'])} |")
    lines += ["", "| 질문 | 하나: 맞음/근거/도구, 시간 | 팀: 맞음/근거/도구, 시간, 담당 |", "|---|---|---|"]
    for qid, q, *_ in QUESTIONS:
        cell = {}
        for mode in ("single", "team"):
            rs = [r for r in rows if r["mode"] == mode and r["id"] == qid]
            if rs:
                cell[mode] = " ".join(f"{r['correct']}/{r['grounded']}/{r['tools_ok']} {r['sec']:.0f}초" for r in rs)
                if mode == "team":
                    cell[mode] += " · " + " | ".join(" → ".join(w.replace(" [A2A]", "") for w in r["who"]) for r in rs)
        if cell:
            lines.append(f"| {qid}. {q} | {cell.get('single', '')} | {cell.get('team', '')} |")
    return "\n".join(lines)


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument("--only", default="")
    p.add_argument("--out", default="/data/eval_team.json")
    a = p.parse_args()
    only = {int(x) for x in a.only.split(",") if x}
    qs = [q for q in QUESTIONS if not only or q[0] in only]
    llm = ops_agent.make_llm("claude")
    rows = []
    for rnd in range(1, a.rounds + 1):
        for i, (qid, q, need, rubric) in enumerate(qs):
            ref = await snapshot()  # 질문마다 새로 (회차 시작 때 한 번만 찍으면 뒤 질문일수록 값이 어긋남)
            order = ("single", "team") if (i + rnd) % 2 else ("team", "single")  # 먼저 묻는 쪽을 번갈아(캐시, 상태 변화 치우침 줄이기)
            for mode in order:
                r = await ask(mode, q)
                j = await judge(llm, q, rubric, ref, r["text"])
                row = {"round": rnd, "id": qid, "mode": mode, **r, **j, "tools_ok": int(set(need) <= set(r["tools"])), "ref": ref}
                rows.append(row)
                print(f"[{rnd}회 {qid:>2} {mode:6}] 맞음 {j['correct']} 근거 {j['grounded']} 도구 {row['tools_ok']} "
                      f"{r['sec']:>5}초 토큰 {r['in']}/{r['out']} {'오류 ' + r['err'] if r['err'] else ''}| {j['reason'][:70]}", flush=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"at": time.strftime("%m-%d %H:%M"), "rows": rows}, f, ensure_ascii=False, indent=1)
    print("\n" + summarize(rows))


if __name__ == "__main__":
    asyncio.run(main())
