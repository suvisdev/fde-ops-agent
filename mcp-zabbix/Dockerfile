# Zabbix 읽기 전용 MCP 서버 (숙제 02)
FROM python:3.12-slim
RUN pip install --no-cache-dir "mcp>=1.10,<2" "httpx>=0.27"
WORKDIR /app
COPY zabbix_mcp.py smoke_test.py ./
USER nobody
CMD ["python", "-u", "zabbix_mcp.py"]
