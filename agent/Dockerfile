# 서버 진단 에이전트 (숙제 03) + 디스코드 봇(같은 이미지, 실행 파일만 다름)
FROM python:3.12-slim
RUN pip install --no-cache-dir "langchain>=1.0,<2" "langchain-openai>=1.0,<2" "langchain-anthropic>=1.0,<2" \
    "langchain-mcp-adapters>=0.1" "langgraph-checkpoint-sqlite>=2.0" "discord.py>=2.4,<3"
WORKDIR /app
COPY ops_agent.py discord_bot.py ./
RUN mkdir -p /data && chown nobody /data
USER nobody
ENTRYPOINT ["python", "-u", "ops_agent.py"]
