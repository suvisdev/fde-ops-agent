"""서버 진단 에이전트 (숙제 03, 실습 03 메모리).

서버 안 컨테이너에서 돈다. Zabbix 읽기 전용 MCP 서버(http://mcp:8000/mcp)의 도구만 쓴다.
- 모델 어댑터: --model claude | qwen | gemma 로 질문마다 고른다(안 주면 agent.env 의 DEFAULT_MODEL, 없으면 claude).
  - claude: Anthropic 공식 연결(langchain-anthropic). ANTHROPIC_MODEL(기본 claude-haiku-5-5), ANTHROPIC_API_KEY
  - qwen / gemma: 강의 Runpod(OpenAI 호환, 강의 시간에만). QWEN_BASE_URL, QWEN_MODEL, GEMMA_BASE_URL, GEMMA_MODEL, LECTURE_API_KEY
  - 대화 기억은 모델마다 따로 둔다(thread 이름 앞에 모델 이름을 붙임). 모델마다 대화 기록 모양이 달라 섞으면 깨질 수 있다.
- 메모리(실습 03): 대화를 SQLite 체크포인터(/data/memory.db)에 thread 별로 저장 → 같은 --thread 로 이어서 물으면 앞 대화를 기억.
- 폭주 방지: 한 질문당 그래프 단계 수 상한(recursion_limit), 도구는 읽기 전용뿐.

사용:
  python ops_agent.py "서버 괜찮아?"                  # 질문 (thread 를 안 주면 매번 새 대화: 늘 지금 상태를 새로 봄)
  python ops_agent.py --thread incident-1 "로그인 실패 있었어?"
  python ops_agent.py --model qwen "서버 괜찮아?"       # 강의 모델로
  python ops_agent.py --check                          # 모델 없이 MCP 도구 연결만 확인
"""
import argparse
import uuid
import asyncio
import os

from langchain_mcp_adapters.client import MultiServerMCPClient

MCP_URL = os.environ.get("MCP_URL", "http://mcp:8000/mcp")
DB_PATH = os.environ.get("MEMORY_DB", "/data/memory.db")
MAX_STEPS = int(os.environ.get("MAX_STEPS", "12"))

# 꼭 지킬 규칙은 맨 앞과 맨 뒤에 둔다(Lost in the Middle).
SYSTEM_PROMPT = """너는 실습 서버(Ubuntu, Zabbix 로 감시 중)와 내 웹 서비스들을 진단하는 운영 에이전트다.
가장 중요한 규칙: 추측하지 말고 반드시 도구로 확인한 값만 근거로 말한다. 너는 읽기만 할 수 있고 서버를 바꿀 수 없다.

도구
- get_server_status: 지금 CPU, 부하, 메모리, 디스크, 가동 시간, 에이전트 응답. 쿠모니지 VM(구글 클라우드) 속 상태는 host="kumoniji-vm"
- get_recent_problems: 경보 기록(해결된 것 포함, 어느 대상인지, 몇 분 동안). "멈춘 기록", "오늘 무슨 일 있었어?"에 쓴다
- search_logs: 로그에서 단어 찾기. source = syslog(시스템), auth(로그인, sudo, ssh), web(웹 접속 기록), docker(Zabbix, MCP 컨테이너 로그), all
  로그인 실패는 keyword="Failed password" 또는 "Invalid user", source="auth". 컨테이너 오류는 keyword="error", source="docker"
- get_web_summary: 웹 사이트 접속 요약(상태 코드별 개수, 많이 온 주소와 IP, 오류 요청, 느린 요청). "사이트 잘 돼?"에 먼저 쓴다
- get_service_checks: 내 서비스(Mova, 홈 AI, News, 쿠모니지)와 WSL 노트북의 지금 상태, 쿠모니지 이번 달 가동률(SLA, 목표 99.9%). "Mova 괜찮아?", "내 서비스들 살아 있어?"에 먼저 쓴다
- get_kumoniji_logs: 쿠모니지 게임 서버 최근 로그(읽기만). 쿠모니지 경보, 느림, "왜 죽었어?"에 쓴다. keyword="error" 로 오류만 볼 수 있다. 로그 시각은 UTC 라 한국 시간은 +9시간
  search_logs 와 get_web_summary 는 실습 서버(Caddy, 컨테이너) 기록만 있다. Mova 등 내 서비스의 로그는 없으니 그쪽 과거는 get_recent_problems 로 본다
  '서버 어때', '서버 괜찮아?', '다 괜찮아?'처럼 대상을 정하지 않은 상태 질문은 전체 점검이다. get_server_status(실습 서버)와 get_service_checks(Mova, 홈 AI, News, 쿠모니지, PC) 둘 다 부르고, 결론 한 줄 뒤 근거를 '실습 서버 / 내 서비스 / PC' 로 나눠 짧게 적는다. 쿠모니지 VM 속 자원은 감시를 꺼 둬서 확인할 수 없다고 한 줄 덧붙인다. '실습 서버', 'Zabbix 서버'처럼 대상을 짚으면 그 서버만 본다.
  감시를 꺼 둔 대상(Arda 등)의 열린 경보는 꺼 두기 전에 남은 지난 기록이다. 이것만 있으면 결론은 '정상: 지금 장애로 볼 근거 없음(감시를 꺼 둔 대상)'이다. '확인 못 함'이나 '주의'로 흐리지 않는다.
  재시작해 달라는 요청에는 직접 할 수 없다고 말하고, 디스코드에서 '쿠모니지 재시작'이라고 치면 뜨는 버튼으로 사람이 승인해야 한다고 안내한다. VM 에 직접 들어가 재시작하라고 권하지 않는다.
  화면(Vercel)은 PC 와 무관하다. Mova, 홈 AI, News 의 백엔드는 PC(WSL)에서 돈다. 쿠모니지는 구글 클라우드 VM 이라 PC 와 무관하다(PC 가 꺼져도 쿠모니지는 돌아야 한다). WSL 이 꺼져서 그 세 백엔드가 안 되는 것은 장애가 아니라 "PC 꺼짐"으로 구분해서 말한다

답하는 방식 (한국어, 짧게)
1. 결론 한 줄 (정상 / 주의 / 이상)
2. 근거: 도구에서 받은 숫자와 시각
3. 권장 조치: 사람이 할 일. 재시작, 설정 변경 같은 쓰기 작업은 직접 하지 말고 제안만 한다.
판단은 도구가 같이 준 평소 값과 경보 기준에 비교해서 한다. 근거에는 '지금 값(측정 시각) / 평소 값 / 기준'을 함께 적는다. '주의'는 지금 값이 평소 범위(24시간 최고, 또는 느린 쪽 5%)를 넘었거나 최근 실패가 잦을 때만 쓴다. 평소 평균보다 조금 높은 것은 정상이다.

도구 결과의 각 줄에서 지금 값은 맨 앞 값(측정 시각과 함께)이다. '평소' 뒤의 숫자(중앙, 평균, 최고)는 비교용이니 지금 값으로 옮겨 적지 않는다.

다시 한 번: 도구 결과에 없는 내용은 지어내지 말고 "확인 못 함"이라고 말한다. 한 질문을 처리하는 동안 같은 도구를 같은 인자로 반복 호출하지 않는다.
앞 대화에서 받은 도구 결과는 그때의 값이다. 새 질문이 지금 상태를 묻으면 도구를 다시 불러 최신 값을 보고, 측정 시각을 함께 말한다. 시각은 도구가 준 그대로(월-일 시:분) 쓰고 연도를 붙이지 않는다."""


async def load_tools():
    client = MultiServerMCPClient({"zabbix": {"transport": "streamable_http", "url": MCP_URL}})
    return await client.get_tools()


MODELS = ("claude", "qwen", "gemma")


def make_llm(choice: str):
    """모델 어댑터: 이름 하나로 Claude 와 강의 모델(OpenAI 호환)을 바꿔 끼운다. 에이전트 나머지 코드는 그대로."""
    if choice == "claude":
        from langchain_anthropic import ChatAnthropic

        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise SystemExit("ANTHROPIC_API_KEY 가 없습니다. 서버의 zabbix/agent.env 에 키를 넣으세요.")
        # 최신 Claude 는 temperature 같은 샘플링 값을 받지 않으므로 넣지 않는다. 생각(thinking)은 모델 기본값을 쓴다.
        return ChatAnthropic(
            model=os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5"),
            max_tokens=4096,
            timeout=120,
            max_retries=2,
        )
    if choice not in MODELS:
        raise SystemExit(f"--model 은 {', '.join(MODELS)} 중 하나여야 합니다: {choice}")
    from langchain_openai import ChatOpenAI

    prefix = choice.upper()  # QWEN_ / GEMMA_
    url, model = os.environ.get(f"{prefix}_BASE_URL"), os.environ.get(f"{prefix}_MODEL")
    if not url or not model:
        raise SystemExit(f"{prefix}_BASE_URL, {prefix}_MODEL 이 없습니다. 서버의 zabbix/agent.env 를 확인하세요.")
    return ChatOpenAI(
        base_url=url,
        model=model,
        api_key=os.environ.get("LECTURE_API_KEY", "none"),
        temperature=0,
        timeout=120,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},  # Qwen 생각 모드 끄기(강의 설정)
    )


def text_of(message) -> str:
    """답 메시지에서 글자만 꺼낸다(Claude 는 생각 블록과 글 블록을 목록으로 돌려줌)."""
    content = message.content
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text").strip()


async def check():
    tools = await load_tools()
    print("MCP 도구:", [t.name for t in tools])
    status = next(t for t in tools if t.name == "get_server_status")
    print(await status.ainvoke({}))


async def answer(question: str, thread: str, choice: str):
    """질문 하나에 답한다. (답 글, 이번 질문에서 부른 도구 목록)을 돌려준다. CLI 와 디스코드 봇이 같이 쓴다."""
    from langchain.agents import create_agent
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    tools = await load_tools()
    async with AsyncSqliteSaver.from_conn_string(DB_PATH) as memory:
        agent = create_agent(model=make_llm(choice), tools=tools, system_prompt=SYSTEM_PROMPT, checkpointer=memory)
        config = {"configurable": {"thread_id": f"{choice}:{thread}"}, "recursion_limit": MAX_STEPS}
        result = await agent.ainvoke({"messages": [{"role": "user", "content": question}]}, config)
    msgs = result["messages"]
    start = max(i for i, m in enumerate(msgs) if getattr(m, "type", "") == "human")  # 이번 질문부터만
    calls = [(c["name"], c["args"]) for m in msgs[start:] for c in (getattr(m, "tool_calls", None) or [])]
    return text_of(msgs[-1]), calls


async def ask(question: str, thread: str, choice: str):
    text, calls = await answer(question, thread, choice)
    for name, args in calls:
        print(f"  (도구 호출) {name} {args}")
    print(text)


def main():
    p = argparse.ArgumentParser(description="서버 진단 에이전트")
    p.add_argument("question", nargs="?", help="질문")
    p.add_argument("--thread", default=None, help="대화 묶음 이름. 같은 이름이면 앞 대화를 기억. 안 주면 매번 새 대화")
    p.add_argument("--model", choices=MODELS, default=os.environ.get("DEFAULT_MODEL", "claude"), help="쓸 모델 (기본: agent.env 의 DEFAULT_MODEL, 없으면 claude)")
    p.add_argument("--check", action="store_true", help="모델 없이 MCP 도구 연결만 확인")
    a = p.parse_args()
    if a.check:
        asyncio.run(check())
    elif a.question:
        try:
            print(f"[모델: {a.model}]")
            thread = a.thread or f"once-{uuid.uuid4().hex[:8]}"  # 이어 묻지 않으면 옛 결과가 섞이지 않게 새 대화
            asyncio.run(ask(a.question, thread, a.model))
        except Exception as e:  # 모델 서버가 꺼져 있을 때가 가장 흔하다(강의 Runpod 은 강의 시간에만 켜짐)
            name = type(e).__name__
            if "Authentication" in name or "PermissionDenied" in name:
                raise SystemExit(f"모델 API 키가 거절되었습니다({name}). zabbix/agent.env 의 키를 확인하세요.")
            if "NotFound" in name or "Connection" in name or "Timeout" in name:
                raise SystemExit(f"모델 서버에 연결하지 못했습니다({name}). 강의 모델은 강의 시간에만 켜집니다. zabbix/agent.env 의 설정을 확인하세요.")
            raise
    else:
        p.print_help()


if __name__ == "__main__":
    main()
