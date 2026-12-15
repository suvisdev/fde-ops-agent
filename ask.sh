#!/usr/bin/env bash
# 서버 진단 에이전트에게 묻기 (서버에서 실행).
# 예(매번 새로 확인): ./ask.sh "서버 괜찮아?"   ./ask.sh --model qwen "서버 괜찮아?"   ./ask.sh --thread t1 "로그인 실패 있었어?"   ./ask.sh --check
cd "$(dirname "$0")"
exec docker compose -f zabbix/docker-compose.yml --env-file zabbix/.env --profile manual run --rm -T agent "$@"
