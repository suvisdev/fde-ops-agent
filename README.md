# fde-ops-agent

FDE 강의 4강 숙제용 프로젝트. 발급받은 실습 서버(Tencent Lighthouse)를 Zabbix로 감시하고,
그 정보를 MCP 도구로 감싸 진단 에이전트가 확인하게 만든다.

- 운영 중인 Mova(노트북 온프레미스)와는 **관계없다**. Mova 코드와 운영 환경은 건드리지 않는다.
- 계획과 범위: [docs/PLAN.md](docs/PLAN.md)

## 구조

```text
.github/workflows/deploy.yml   main push → 러너가 deploy/ 를 서버로 복사 → docker compose up
deploy/docker-compose.yml      서버에서 도는 서비스 (지금은 상태 페이지 하나)
deploy/site/                   상태 페이지
docs/                          계획, 설계 문서
```

## 배포

- main에 push하면 `deploy` 워크플로가 돈다. Actions 탭의 Run workflow로도 돌릴 수 있다.
- 필요한 Repository secret: `SSH_HOST`, `SSH_USER`, `SSH_PRIVATE_KEY` (배포 전용 키의 개인키)
- 서버 쪽: Docker, compose, `ubuntu` 계정 docker 그룹, Caddy `:80 → 127.0.0.1:8080`
- 비공개 레포라서 서버가 GitHub에서 직접 받지 않고, 러너가 체크아웃한 `deploy/` 를 SSH로 복사한다.
