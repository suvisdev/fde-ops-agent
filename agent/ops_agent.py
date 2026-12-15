"""서버 진단 에이전트 (숙제 03, 실습 03 메모리).

서버 안 컨테이너에서 돈다. Zabbix 읽기 전용 MCP 서버(http://mcp:8000/mcp)의 도구만 쓴다.
- 모델: OpenAI 호환이면 무엇이든 (강의 Qwen/Gemma 등). 서버의 zabbix/agent.env 에 LLM_BASE_URL, LLM_MODEL, LLM_API_KEY.
- 메모리(실습 03): 대화를 SQLite 체크포인터(/data/memory.db)에 thread 별로 저장 → 같은 --thread 로 이어서 물으면 앞 대화를 기억.
- 폭주 방지: 한 질문당 그래프 단계 수 상한(recursion_limit), 도구는 읽기 전용뿐.

사용:
  python ops_agent.py "서버 괜찮아?"                  # 질문 (기본 thread: default)
  python ops_agent.py --thread incident-1 "로그인 실패 있었어?"
  python ops_agent.py --check                          # 모델 없이 MCP 도구 연결만 확인
"""
import argparse
import asyncio
import os

from langchain_mcp_adapters.client import MultiServerMCPClient

MCP_URL = os.environ.get("MCP_URL", "http://mcp:8000/mcp")
DB_PATH = os.environ.get("MEMORY_DB", "/data/memory.db")
MAX_STEPS = int(os.environ.get("MAX_STEPS", "12"))

# 꼭 지킬 규칙은 맨 앞과 맨 뒤에 둔다(Lost in the Middle).
SYSTEM_PROMPT = """너는 실습 서버(Ubuntu, Zabbix 로 감시 중)를 진단하는 운영 에이전트다.
가장 중요한 규칙: 추측하지 말고 반드시 도구로 확인한 값만 근거로 말한다. 너는 읽기만 할 수 있고 서버를 바꿀 수 없다.

도구
- get_server_status: 지금 CPU, 부하, 메모리, 디스크, 가동 시간, 에이전트 응답
- get_recent_problems: 최근 경보
- search_logs: syslog(시스템), auth(로그인, sudo, ssh) 로그에서 단어 찾기. 로그인 실패는 keyword="Failed password" 또는 "Invalid user", source="auth"

답하는 방식 (한국어, 짧게)
1. 결론 한 줄 (정상 / 주의 / 이상)
2. 근거: 도구에서 받은 숫자와 시각
3. 권장 조치: 사람이 할 일. 재시작, 설정 변경 같은 쓰기 작업은 직접 하지 말고 제안만 한다.

다시 한 번: 도구 결과에 없는 내용은 지어내지 말고 "확인 못 함"이라고 말한다. 같은 도구를 같은 인자로 반복 호출하지 않는다."""


async def load_tools():
    client = MultiServerMCPClient({"zabbix": {"transport": "streamable_http", "url": MCP_URL}})
    return await client.get_tools()


def make_llm():
    from langchain_openai import ChatOpenAI

    for k in ("LLM_BASE_URL", "LLM_MODEL"):
        if not os.environ.get(k):
            raise SystemExit(f"{k} 가 없습니다. 서버의 zabbix/agent.env 를 확인하세요.")
    extra = {"chat_template_kwargs": {"enable_thinking": False}} if os.environ.get("LLM_NO_THINK", "1") == "1" else None
    return ChatOpenAI(
        base_url=os.environ["LLM_BASE_URL"],
        model=os.environ["LLM_MODEL"],
        api_key=os.environ.get("LLM_API_KEY", "none"),
        temperature=0,
        timeout=120,
        extra_body=extra,
    )


async def check():
    tools = await load_tools()
    print("MCP 도구:", [t.name for t in tools])
    status = next(t for t in tools if t.name == "get_server_status")
    print(await status.ainvoke({}))


async def ask(question: str, thread: str):
    from langchain.agents import create_agent
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    tools = await load_tools()
    async with AsyncSqliteSaver.from_conn_string(DB_PATH) as memory:
        agent = create_agent(model=make_llm(), tools=tools, system_prompt=SYSTEM_PROMPT, checkpointer=memory)
        config = {"configurable": {"thread_id": thread}, "recursion_limit": MAX_STEPS}
        result = await agent.ainvoke({"messages": [{"role": "user", "content": question}]}, config)
    for m in result["messages"]:
        for call in getattr(m, "tool_calls", None) or []:
            print(f"  (도구 호출) {call['name']} {call['args']}")
    print(result["messages"][-1].content)


def main():
    p = argparse.ArgumentParser(description="서버 진단 에이전트")
    p.add_argument("question", nargs="?", help="질문")
    p.add_argument("--thread", default="default", help="대화 묶음 이름. 같은 이름이면 앞 대화를 기억")
    p.add_argument("--check", action="store_true", help="모델 없이 MCP 도구 연결만 확인")
    a = p.parse_args()
    if a.check:
        asyncio.run(check())
    elif a.question:
        try:
            asyncio.run(ask(a.question, a.thread))
        except Exception as e:  # 모델 서버가 꺼져 있을 때가 가장 흔하다(강의 Runpod 은 강의 시간에만 켜짐)
            name = type(e).__name__
            if "NotFound" in name or "Connection" in name or "Timeout" in name:
                raise SystemExit(f"모델 서버에 연결하지 못했습니다({name}). 강의 모델은 강의 시간에만 켜집니다. zabbix/agent.env 의 LLM_BASE_URL 을 확인하세요.")
            raise
    else:
        p.print_help()


if __name__ == "__main__":
    main()
