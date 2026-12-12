# fde-ops-agent

FDE 강의 4강 숙제용 프로젝트. 발급받은 실습 서버(Tencent Lighthouse)를 Zabbix로 감시하고,
그 정보를 MCP 도구로 감싸 진단 에이전트가 확인하게 만든다.

- 운영 중인 Mova(노트북 온프레미스)와는 **관계없다**. Mova 코드와 운영 환경은 건드리지 않는다.
- 계획과 범위: [docs/PLAN.md](docs/PLAN.md)

## 구조

```text
.github/workflows/deploy.yml   main push → 러너가 SSH로 서버 접속 → 서버가 git fetch/reset → docker compose up -d --build
Dockerfile                     상태 페이지 이미지 (nginx + site/)
docker-compose.yml             서버에서 도는 서비스. 포트는 127.0.0.1:8080 에만
site/                          상태 페이지
docs/                          계획, 설계 문서
```

## 배포

- main에 push하면 `Deploy` 워크플로가 돈다. Actions 탭의 Run workflow로도 돌릴 수 있다.
- Repository secret 3개: `SSH_HOST`(서버 공인 IP), `SSH_USER`(`ubuntu`), `SSH_PRIVATE_KEY`(배포 전용 키의 개인키). 키와 IP는 레포 파일에 쓰지 않는다.
- 서버 쪽 준비(한 번): Docker와 compose, `ubuntu` 계정 docker 그룹, Caddy `:80 → 127.0.0.1:8080`.
- 서버는 `~/fde-ops-agent` 에 이 레포를 SSH로 받아 그 자리에서 빌드한다. 서버의 `~/.ssh/deploy_key`(레포 Deploy key, 읽기 전용)를 쓰므로 비공개로 바꿔도 받을 수 있다.
- 확인: 브라우저에서 `http://<서버 IP>/` → 상태 페이지와 배포한 커밋 번호.
