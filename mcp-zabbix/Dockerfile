# Zabbix 읽기 전용 MCP 서버 (숙제 02)
FROM python:3.12-slim
# 쿠모니지 로그 보기(get_kumoniji_logs)에 ssh 가 필요하다
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "mcp>=1.10,<2" "httpx>=0.27"
WORKDIR /app
COPY zabbix_mcp.py smoke_test.py ./
USER nobody
CMD ["python", "-u", "zabbix_mcp.py"]
