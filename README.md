# fde-ops-agent

FDE 강의 4강 숙제용 프로젝트. 발급받은 실습 서버(Tencent Lighthouse)를 Zabbix로 감시하고,
그 정보를 MCP 도구로 감싸 진단 에이전트가 확인하게 만든다.

- 운영 중인 Mova(노트북 온프레미스)와는 **관계없다**. Mova 코드와 운영 환경은 건드리지 않는다.
- 계획과 범위: [docs/PLAN.md](docs/PLAN.md)
- 에이전트 협업 설계 (dev, deploy, 총괄): [docs/COLLAB_DESIGN.md](docs/COLLAB_DESIGN.md)
- 내 서비스 감시와 발표 시연 대본 (Mova, 디스코드 경보): [docs/DEMO_MOVA.md](docs/DEMO_MOVA.md)

## 구조

```text
.github/workflows/deploy.yml   main push → 러너가 SSH로 서버 접속 → 서버가 git fetch/reset
site/                          상태 페이지 (서버의 Caddy가 직접 보여 줌)
zabbix/docker-compose.yml      Zabbix 7.0 (postgres·server·agent2·web) + MCP. 웹 127.0.0.1:8081, MCP 127.0.0.1:8090
mcp-zabbix/                    Zabbix 읽기 전용 MCP 서버 (도구 6개: 상태, 경보, 로그 검색[syslog/auth/web/docker], 웹 요약, 내 서비스 점검, 쿠모니지 로그) + smoke_test.py
agent/                         서버 진단 에이전트 (LangChain + MCP 도구 + SQLite 메모리). 서버에서 ./ask.sh "질문"
docs/                          계획, 설계 문서
```

## 배포

- main에 push하면 `Deploy` 워크플로가 돈다. Actions 탭의 Run workflow로도 돌릴 수 있다.
- Repository secret 3개: `SSH_HOST`(서버 공인 IP), `SSH_USER`(`ubuntu`), `SSH_PRIVATE_KEY`(배포 전용 키의 개인키). 키와 IP는 레포 파일에 쓰지 않는다.
- 서버는 `~/fde-ops-agent` 에 이 레포를 SSH로 받는다. 서버의 `~/.ssh/deploy_key`(레포 Deploy key, 읽기 전용)를 쓰므로 비공개로 바꿔도 받을 수 있다.
- 서버의 Caddy(`/etc/caddy/Caddyfile`)가 `:80` 에서 `~/fde-ops-agent/site` 를 `file_server` 로 보여 준다. 앱 컨테이너는 아직 없다(숙제 단계에서 Zabbix 등이 추가되면 Caddy가 주소별로 넘긴다).
- 확인: 브라우저에서 `http://<서버 IP>/` → 상태 페이지와 배포한 커밋 번호.
