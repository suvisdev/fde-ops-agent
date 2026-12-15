"""MCP 서버 시험: 도구 목록을 받고 전부 한 번씩 불러 본다. 컨테이너 안에서 실행."""
import asyncio
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000/mcp"
CALLS = [
    ("get_server_status", {}),
    ("get_recent_problems", {"hours": 72}),
    ("search_logs", {"keyword": "sudo", "source": "auth", "minutes": 1440, "limit": 3}),
    ("search_logs", {"keyword": "", "source": "docker", "minutes": 60, "limit": 3}),
    ("search_logs", {"keyword": "", "source": "web", "minutes": 60, "limit": 3}),
    ("get_web_summary", {"minutes": 60}),
    ("get_service_checks", {}), ("get_kumoniji_logs", {"lines": 20}),
]


async def main():
    async with streamablehttp_client(URL) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("도구 목록:", [t.name for t in tools.tools])
            for name, args in CALLS:
                r = await s.call_tool(name, args)
                text = "\n".join(c.text for c in r.content if hasattr(c, "text"))
                print(f"\n== {name}({args}) {'오류' if r.isError else ''}\n{text[:900]}")


asyncio.run(main())
