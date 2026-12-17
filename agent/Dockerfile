# 서버 진단 에이전트 (숙제 03) + 디스코드 봇(같은 이미지, 실행 파일만 다름)
FROM python:3.12.16-slim
# 쿠모니지 재시작(승인 버튼)에 ssh 가 필요하다
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client && rm -rf /var/lib/apt/lists/*
# 버전 고정(12-17): 다시 빌드할 때 새 버전이 몰래 들어와 깨지지 않게, 돌고 있던 버전 그대로 설치한다.
# 올릴 때는 범위("langchain>=1.0,<2" "langchain-openai>=1.0,<2" "langchain-anthropic>=1.0,<2" "langchain-mcp-adapters>=0.1"
# "langgraph-checkpoint-sqlite>=2.0" "discord.py>=2.4,<3")로 새 이미지에 설치하고, 시험이 통과하면 pip freeze 로 이 파일을 바꾼다.
COPY requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir -r /tmp/requirements.lock
WORKDIR /app
COPY ops_agent.py discord_bot.py kumoniji_restart.py team.py spoke_server.py test_team.py eval_team.py incidents.py repair.py test_repair.py sentry_watch.py test_sentry_watch.py autofix.py test_autofix.py drill.py drill_gen.py test_drill.py heartbeat.py test_heartbeat.py ./
RUN mkdir -p /data && chown nobody /data
USER nobody
ENTRYPOINT ["python", "-u", "ops_agent.py"]
