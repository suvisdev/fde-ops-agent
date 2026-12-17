# Zabbix 읽기 전용 MCP 서버 (숙제 02)
FROM python:3.12.16-slim
# 쿠모니지 로그 보기(get_kumoniji_logs)에 ssh 가 필요하다
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client && rm -rf /var/lib/apt/lists/*
# 버전 고정(12-17). 올릴 때는 범위("mcp>=1.10,<2" "httpx>=0.27")로 설치해 시험한 뒤 pip freeze 로 바꾼다.
COPY requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir -r /tmp/requirements.lock
WORKDIR /app
COPY zabbix_mcp.py smoke_test.py ./
USER nobody
CMD ["python", "-u", "zabbix_mcp.py"]
