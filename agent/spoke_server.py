"""담당 하나를 혼자 도는 A2A 서버로 띄운다 (A2A 2단계: 진짜로 나뉜 에이전트).

  SPOKE_NAME=kumoniji python spoke_server.py      # 포트 SPOKE_PORT (기본 8300)

A2A 규격 중 꼭 필요한 두 가지만 연다(강의 예제의 listener 가 부르는 모양과 같다).
  GET  /.well-known/agent-card.json   자기소개(Agent Card): 이름, 할 줄 아는 일(skills), 주소
  POST /                              JSON-RPC 2.0 "message/send": 일을 받아 Task(완료, 답 글 + 근거)로 돌려준다
  GET  /health                        살아 있나

- 담당은 기억이 없다(stateless). 앞 대화와 다른 담당의 보고는 상황실이 일감 글에 넣어 보낸다. contextId = 사건 id.
- 포트를 밖으로 열지 않는다. 같은 compose 네트워크의 상황실(봇)만 부른다.
- 모델 키(agent.env)와 MCP 주소만 받는다. 쿠모니지 SSH 열쇠는 MCP 서버에만 있다(담당은 읽기 도구를 부를 뿐).
- 나중에 쿠모니지 담당을 VM 으로 옮기면 이 파일을 그대로 VM 에서 띄우고 상황실의 A2A_URL_KUMONIJI 만 바꾼다.
"""
import asyncio
import datetime as dt
import os
import uuid

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import team

NAME = os.environ.get("SPOKE_NAME", "zabbix")
PORT = int(os.environ.get("SPOKE_PORT", "8300"))
PUBLIC_URL = os.environ.get("SPOKE_URL", f"http://spoke-{NAME}:{PORT}/")


def card(name: str) -> dict:
    spec = team.SPOKES[name]
    return {
        "protocolVersion": "0.3.0",
        "name": f"{name} ({spec['title']})",
        "description": spec["duty"].split("\n")[0],
        "url": PUBLIC_URL,
        "version": "1",
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": [{
            "id": f"{name}-diagnose", "name": spec["title"], "tags": ["ops", "read-only"],
            "description": spec["duty"],
            "examples": ["쿠모니지 괜찮아?"] if name == "kumoniji" else ["서버 괜찮아?", "PC 문제야?"],
        }],
        "x-tools": spec["tools"],   # 이 담당이 쓸 수 있는 도구(읽기 전용)
    }


def rpc_error(rid, code, message, status=200):
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}, status_code=status)


def make_app(name: str, run_task):
    """run_task(task_text) -> (답 글, [(도구, 인자)]). 시험에서는 가짜를 넣는다."""
    busy = asyncio.Semaphore(int(os.environ.get("SPOKE_CONCURRENCY", "2")))  # 작은 서버라 동시에 두 건까지

    async def agent_card(_):
        return JSONResponse(card(name))

    async def health(_):
        return JSONResponse({"ok": True, "spoke": name})

    async def rpc(request: Request):
        try:
            req = await request.json()
        except Exception:
            return rpc_error(None, -32700, "JSON 이 아님", 400)
        rid = req.get("id")
        if req.get("jsonrpc") != "2.0" or req.get("method") != "message/send":
            return rpc_error(rid, -32601, f"지원하지 않는 메서드: {req.get('method')}")
        msg = (req.get("params") or {}).get("message") or {}
        text = "\n".join(p.get("text", "") for p in msg.get("parts") or [] if p.get("kind", "text") == "text").strip()
        if not text:
            return rpc_error(rid, -32602, "글(text part)이 없음")
        ctx = msg.get("contextId") or str(uuid.uuid4())
        from langchain_core.callbacks import get_usage_metadata_callback

        async with busy:
            audit = {}
            tok = team.AUDIT.set(audit)  # 도구 결과 요약을 받아 상황실 감사 기록으로 돌려준다
            with get_usage_metadata_callback() as cb:  # 이 일에 쓴 모델 토큰(상황실이 비용을 합산하도록 돌려준다)
                try:
                    answer, calls = await run_task(text)
                    state, parts = "completed", [{"kind": "text", "text": answer}]
                except Exception as e:  # 담당 안의 실패는 Task 상태로 알린다(상황실이 "응답 실패"로 적는다)
                    state, parts, calls = "failed", [{"kind": "text", "text": f"담당 안에서 실패: {type(e).__name__}"}], []
                finally:
                    team.AUDIT.reset(tok)
            usage = {m: {"input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0)} for m, u in cb.usage_metadata.items()}
        task = {
            "kind": "task", "id": str(uuid.uuid4()), "contextId": ctx,
            "status": {"state": state, "timestamp": dt.datetime.now(dt.timezone.utc).isoformat()},
            "artifacts": [{
                "artifactId": str(uuid.uuid4()), "name": "diagnosis",
                "parts": parts + [{"kind": "data", "data": {"evidence": audit.get("evidence") if len(audit.get("evidence") or []) == len(calls)
                                                              else [{"tool": n, "args": a} for n, a in calls]}}],
            }],
            "metadata": {"spoke": name, "usage": usage, "prompt_sha": audit.get("prompt_sha", "")},
        }
        return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": task})

    return Starlette(routes=[
        Route("/.well-known/agent-card.json", agent_card),
        Route("/.well-known/agent.json", agent_card),   # 옛 규격 이름도 받아 준다
        Route("/health", health),
        Route("/", rpc, methods=["POST"]),
    ])


def real_runner(name: str):
    """MCP 도구와 모델을 처음 일이 왔을 때 한 번만 준비한다(MCP 가 늦게 떠도 서버는 먼저 뜬다)."""
    state = {}

    async def run_task(text: str):
        if "run" not in state:
            from ops_agent import load_tools, make_llm

            state["run"] = team.spoke_runner(await load_tools(), make_llm(os.environ.get("DEFAULT_MODEL", "claude")))
        return await state["run"](name, text)

    return run_task


if __name__ == "__main__":
    import uvicorn

    if NAME not in team.SPOKES:
        raise SystemExit(f"SPOKE_NAME 은 {list(team.SPOKES)} 중 하나")
    uvicorn.run(make_app(NAME, real_runner(NAME)), host="0.0.0.0", port=PORT, log_level="warning")
