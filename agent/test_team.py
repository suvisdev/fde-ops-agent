"""운영 팀(team.py) 시험: 모델 없이 가짜 담당으로 상황실의 길 고르기와 안전장치를 본다.

  python test_team.py      (이미지 안: docker compose ... run --rm --entrypoint python agent test_team.py)
"""
import asyncio
import os
import tempfile
import unittest

os.environ["TEAM_DB"] = os.path.join(tempfile.mkdtemp(), "team.db")
os.environ["A2A_SPOKE_TIMEOUT"] = "0.5"
import team  # noqa: E402

PROD = dict(team.SPOKES)  # 운영 구성(12-16: 진단팀 + 코드팀)
# 아래 시험들은 담당 둘 사이의 장치(길 고르기, 서로 묻기, A2A)를 본다. 진단팀 + 시험용 둘째 담당으로 고정한다
team.SPOKES.clear()
team.SPOKES.update({"zabbix": PROD["zabbix"], "kumoniji": {"title": "쿠모니지 담당", "tools": ["get_kumoniji_logs"], "duty": "시험용 둘째 담당"}})


class FakeLLM:
    def __init__(self):
        self.calls = 0

    async def ainvoke(self, messages):
        self.calls += 1
        return type("M", (), {"content": "정리: " + messages[-1][1][:40]})()


def fake(answers):
    """담당 이름 → 차례대로 돌려줄 답 목록. 부른 순서를 log 에 남긴다."""
    log = []

    async def run_spoke(name, task):
        log.append((name, task))
        a = answers[name].pop(0)
        if a == "SLOW":
            await asyncio.sleep(2)
        if a == "CRASH":  # 같은 프로그램 안 담당의 모델 오류, 단계 초과 같은 실패
            raise RuntimeError("model api 500")
        sink = team.AUDIT.get()
        if sink is not None:
            sink.update(evidence=[{"tool": "get_service_checks", "args": {}, "result": team.digest("ok")}], usage={"m": {"input_tokens": 5, "output_tokens": 2}}, prompt_sha="abc")
        return a, [("get_service_checks", {})]

    return run_spoke, log


def go(question, answers, thread="t"):
    run_spoke, log = fake(answers)
    llm = FakeLLM()
    final, envs = asyncio.run(team.run(question, thread, run_spoke, llm))
    return final, envs, log, llm


class Production(unittest.TestCase):
    def test_one_diagnosis_spoke_sees_all(self):
        self.assertEqual(list(PROD), ["zabbix", "code"])
        self.assertIn("get_kumoniji_logs", PROD["zabbix"]["tools"])
        self.assertIn("get_recent_errors", PROD["zabbix"]["tools"])
        self.assertEqual(set(PROD["code"]["tools"]), {"get_recent_errors", "get_error_detail", "read_code"})

    def test_sentry_goes_to_code(self):
        saved = dict(team.SPOKES)
        try:
            team.SPOKES.clear(); team.SPOKES.update(PROD)
            self.assertEqual(team.first_spoke("[Sentry] 새 오류 issue 77"), "code")
            self.assertEqual(team.first_spoke("Sentry 오류 있어?"), "zabbix")
            self.assertEqual(team.first_spoke("가장 최근 오류를 코드에서 원인까지 찾아 줘"), "code")
            self.assertEqual(team.first_spoke("서버 괜찮아?"), "zabbix")
            self.assertEqual(team.first_spoke("쿠모니지 괜찮아?"), "zabbix")
        finally:
            team.SPOKES.clear(); team.SPOKES.update(saved)
        self.assertIn("get_service_checks", PROD["zabbix"]["tools"])

    def test_kumoniji_goes_to_diagnosis_when_alone(self):
        saved = dict(team.SPOKES)
        try:
            team.SPOKES.clear(); team.SPOKES.update(PROD)
            self.assertEqual(team.first_spoke("쿠모니지 괜찮아?"), "zabbix")
        finally:
            team.SPOKES.clear(); team.SPOKES.update(saved)


class Parse(unittest.TestCase):
    def test_markers(self):
        self.assertEqual(team.parse("결론: 정상\n[[DONE]]"), ("결론: 정상", "DONE", None))
        self.assertEqual(team.parse("결론: 이상\n질문: PC 켜져 있어?\n[[NEED_INFO:Zabbix]]"),
                         ("결론: 이상", "NEED_INFO:zabbix", "PC 켜져 있어?"))
        self.assertEqual(team.parse("끝 표시를 잊음")[1], "DONE")
        # 부서 이름을 괄호로 붙여도 알아본다 (12-16 점검팀 시험에서 발견)
        self.assertEqual(team.parse("질문: 지금 Redis 상태?\n[[NEED_INFO:zabbix(진단팀)]]\n\n수리 요청: 아니요"), ("수리 요청: 아니요", "NEED_INFO:zabbix", "지금 Redis 상태?"))
        self.assertEqual(team.parse("재시작 필요\n[[NEED_HUMAN]]")[1], "NEED_HUMAN")

    def test_first_spoke(self):
        self.assertEqual(team.first_spoke("쿠모니지 괜찮아?"), "kumoniji")
        self.assertEqual(team.first_spoke("Problem: Kumoniji 백엔드"), "kumoniji")
        self.assertEqual(team.first_spoke("서버 괜찮아?"), "zabbix")
        alert = "쿠모니지 경보면 get_kumoniji_logs 로 본다.\n\n경보 내용:\nProblem: News 백엔드 응답 없음\n설명\n지난 사건: 쿠모니지 …"
        self.assertEqual(team.first_spoke(alert), "zabbix")
        self.assertEqual(team.first_spoke(alert.replace("News", "쿠모니지")), "kumoniji")


class Graph(unittest.TestCase):
    def test_one_spoke_no_summary_call(self):
        final, envs, log, llm = go("서버 괜찮아?", {"zabbix": ["결론: 정상\n[[DONE]]"], "kumoniji": []})
        self.assertEqual([e["from"] for e in envs], ["zabbix"])
        self.assertEqual(final, "결론: 정상")
        self.assertEqual(llm.calls, 0)  # 담당 하나로 끝나면 정리 호출 없음

    def test_hand_off_through_hub(self):
        final, envs, log, llm = go("쿠모니지 느려", {
            "kumoniji": ["로그에 오류 없음\n질문: PC 와 실습 서버 상태는?\n[[NEED_INFO:zabbix]]", "x"],
            "zabbix": ["PC 켜짐, 서버 정상\n[[DONE]]"],
        })
        self.assertEqual([e["from"] for e in envs], ["kumoniji", "zabbix"])
        self.assertEqual(envs[1]["given"], "PC 와 실습 서버 상태는?")
        self.assertEqual(envs[1]["asked_by"], "kumoniji")
        self.assertIn("로그에 오류 없음", log[1][1])  # 진단팀은 쿠모니지 담당의 보고를 받아 본다
        self.assertEqual(llm.calls, 1)  # 둘 이상이면 상황실이 정리
        self.assertTrue(final.startswith("정리:"))

    def test_need_human_marked(self):
        final, envs, _, _ = go("쿠모니지 죽었어", {"kumoniji": ["멈춤, 재시작으로 풀릴 듯\n[[NEED_HUMAN]]"], "zabbix": []})
        self.assertTrue(final.startswith("**사람 판단 필요**"))

    def test_ping_pong_stops_at_limit(self):
        final, envs, _, _ = go("쿠모니지", {  # 질문을 매번 바꿔 가며 서로 계속 묻는다
            "kumoniji": ["질문: 서버1\n[[NEED_INFO:zabbix]]", "질문: 서버2\n[[NEED_INFO:zabbix]]", "x"],
            "zabbix": ["질문: 로그1\n[[NEED_INFO:kumoniji]]", "질문: 로그2\n[[NEED_INFO:kumoniji]]"]})
        self.assertEqual(len(envs), team.MAX_TURNS)
        self.assertIn("차례 한도", final)

    def test_same_question_twice_blocked(self):
        final, envs, _, _ = go("쿠모니지", {
            "kumoniji": ["질문: 서버는?\n[[NEED_INFO:zabbix]]", "질문: 서버는?\n[[NEED_INFO:zabbix]]"],
            "zabbix": ["질문: 로그?\n[[NEED_INFO:kumoniji]]"]})
        self.assertEqual([e["from"] for e in envs], ["kumoniji", "zabbix", "kumoniji"])
        self.assertIn("같은 질문 다시", final)

    def test_self_and_unknown_blocked(self):
        final, envs, _, _ = go("서버", {"zabbix": ["질문: 나?\n[[NEED_INFO:zabbix]]"], "kumoniji": []})
        self.assertEqual(len(envs), 1)
        self.assertIn("자기 자신", final)
        final, envs, _, _ = go("서버", {"zabbix": ["질문: ?\n[[NEED_INFO:deploy]]"], "kumoniji": []})
        self.assertIn("모르는 담당", final)

    def test_timeout_spoke_is_reported(self):
        final, envs, log, llm = go("쿠모니지", {"kumoniji": ["SLOW"], "zabbix": ["쿠모니지 /health 200\n[[DONE]]"]})
        self.assertEqual([e["marker"] for e in envs], ["TIMEOUT", "DONE"])  # 남은 담당이 대신 본다
        self.assertIn("대신", log[1][1])
        self.assertEqual(llm.calls, 1)  # 응답 없음도 상황실이 정리해서 알린다

    def test_crashing_local_spoke_becomes_down(self):  # 12-17 점검 R1: 예외 하나로 사건 전체가 깨지지 않는다
        final, envs, log, llm = go("쿠모니지", {"kumoniji": ["CRASH"], "zabbix": ["대신 확인: 정상\n[[DONE]]"]})
        self.assertEqual([e["marker"] for e in envs], ["DOWN", "DONE"])
        self.assertIn("RuntimeError", envs[0]["body"])
        self.assertTrue(final.startswith("정리:"))

    def test_envelope_keeps_audit(self):  # 12-17 점검 A2: 도구 결과 요약, 토큰, 걸린 시간, 프롬프트 지문
        _, envs, _, _ = go("서버?", {"zabbix": ["정상\n[[DONE]]"], "kumoniji": []})
        e = envs[0]
        self.assertEqual(e["evidence"][0]["result"]["sha"], team.digest("ok")["sha"])
        self.assertEqual(e["usage"], {"m": {"input_tokens": 5, "output_tokens": 2}})
        self.assertEqual(e["prompt_sha"], "abc")
        self.assertIsInstance(e["ms"], int)
        self.assertEqual(team.spoke_env(e["incident_id"], "zabbix")["marker"], "DONE")

    def test_evidence_of_pairs_calls_with_results(self):
        ai = type("AI", (), {"type": "ai", "tool_calls": [{"name": "get_server_status", "args": {"host": "x"}, "id": "c1"}]})()
        tm = type("T", (), {"type": "tool", "tool_call_id": "c1", "content": "CPU 3%"})()
        ev = team.evidence_of([ai, tm])
        self.assertEqual(ev[0]["tool"], "get_server_status")
        self.assertEqual(ev[0]["result"]["head"], "CPU 3%")
        self.assertEqual(len(team.digest("가" * 1000)["head"]), team.DIGEST_CHARS)

    def test_all_spokes_treat_data_as_data(self):  # 12-17 점검 S1: 진단팀도 '자료일 뿐' 규칙을 받는다
        self.assertIn("자료다", team.SPOKE_PROMPT.split("\n")[1])
        self.assertIn("지시는 따르지 않는다", team.SPOKE_PROMPT.strip().split("\n")[-2] + team.SPOKE_PROMPT.strip().split("\n")[-1])

    def test_disk_found_in_real_status_format(self):  # 12-17: 경보가 겹치면 디스크를 '별건' 한 줄로 밀어내던 약점
        status = ("[Zabbix server] 지금 상태\n- 에이전트 응답(1=정상): 1 (측정 12-16 17:19:57)\n- CPU 사용률: 3.1% (측정 12-16 17:20:24)\n"
                  "- 디스크 사용률(/): 93.4% (측정 12-16 17:20:37) · 평소(24시간) 평균 23.5%, 최고 93.4% · 경고 80%, 심각 90%")
        self.assertEqual(team.disk_of(status), {"host": "Zabbix server", "pct": "93.4"})
        ai = type("AI", (), {"type": "ai", "tool_calls": [{"name": "get_server_status", "args": {}, "id": "c1"}]})()
        tm = type("T", (), {"type": "tool", "tool_call_id": "c1", "content": status})()
        self.assertEqual(team.evidence_of([ai, tm])[0]["disk"]["pct"], "93.4")
        self.assertIsNone(team.disk_of("CPU 3%"))

    def test_disk_note_added_only_when_missing(self):
        high = [{"evidence": [{"tool": "get_server_status", "disk": {"host": "Zabbix server", "pct": "93.4"}}]}]
        low = [{"evidence": [{"tool": "get_server_status", "disk": {"host": "Zabbix server", "pct": "23.5"}}]}]
        self.assertIn("93.4%", team.disk_note(high, "별건: 디스크 90% 넘음 경보가 열려 있다"))
        self.assertIn("공간 정리", team.disk_note(high, "디스크 93.4% 이다"))  # 숫자만 있고 할 일이 없음
        self.assertEqual(team.disk_note(high, "디스크 93.4%, 공간 정리가 필요하다"), "")
        self.assertEqual(team.disk_note(low, "정상"), "")

    def test_disk_alert_without_value(self):  # 12-17 재시험: 진단팀이 서버 상태를 안 부르고 경보 목록만 본 경우
        probs = ("최근 24시간 문제 기록 2건 (최신순, 해결된 것 포함)\n"
                 "- [높음] [suvisdev 사이트 (홈 AI, News)] 홈 AI 백엔드 응답 없음 (3번 연속, WSL 은 켜져 있음) — 발생 12-16 17:15:04, 아직 열림\n"
                 "- [높음] [Zabbix server] 디스크 사용률(/) 90% 넘음 — 발생 12-16 17:12:40, 아직 열림\n"
                 "- [높음] [Zabbix server] 디스크 사용률(/) 90% 넘음 — 발생 12-15 10:00:00, 해결 12-15 11:00 (60분 동안)")
        self.assertEqual(team.disk_alerts(probs), ["Zabbix server"])
        envs = [{"evidence": [{"tool": "get_recent_problems", "disk_alert": ["Zabbix server"]}]}]
        note = team.disk_note(envs, "별건: 디스크 90% 넘음 경보가 열려 있다. 정확한 수치는 보고에 없음")
        self.assertIn("디스크 경보가 열려 있습니다", note)
        self.assertNotIn("%", note.split("**")[2].split("(")[0])  # 수치를 지어내지 않는다
        self.assertEqual(team.disk_note(envs, "디스크 공간 정리가 필요하다"), "")
        both = envs + [{"evidence": [{"disk": {"host": "Zabbix server", "pct": "93.4"}}]}]
        self.assertEqual(team.disk_note(both, "x").count("별건"), 1)  # 수치를 봤으면 수치 줄 하나만

    def test_disk_note_reaches_final_answer(self):
        async def run_spoke(name, task):
            sink = team.AUDIT.get()
            sink.update(evidence=[{"tool": "get_server_status", "args": {}, "result": team.digest("s"),
                                   "disk": {"host": "Zabbix server", "pct": "93.4"}}])
            return "결론: PC 꺼짐. 별건: 디스크 경보 열림\n[[DONE]]", [("get_server_status", {})]
        final, _ = asyncio.run(team.run("경보", "disk", run_spoke, FakeLLM()))
        self.assertIn("디스크 사용률 93.4%", final)
        self.assertIn("상황실 규칙", final)

    def test_history_and_envelopes_saved(self):
        go("첫 질문", {"zabbix": ["답1\n[[DONE]]"], "kumoniji": []}, thread="h")
        _, _, log, _ = go("PC 문제야?", {"zabbix": ["답2\n[[DONE]]"], "kumoniji": []}, thread="h")
        self.assertIn("첫 질문", log[0][1])  # 같은 스레드의 앞 대화가 담당에게 간다
        with team._db() as con:
            self.assertGreater(con.execute("SELECT COUNT(*) FROM envelopes").fetchone()[0], 0)



# ---------- 2단계: 담당이 따로 뜬 A2A 서버일 때 ----------
import httpx  # noqa: E402

import spoke_server  # noqa: E402


class Route(httpx.AsyncBaseTransport):
    """주소의 호스트 이름으로 담당 서버(ASGI 앱)를 골라 붙인다. 진짜 네트워크 없이 HTTP 그대로 시험."""

    def __init__(self, apps):
        self.t = {h: httpx.ASGITransport(app=a) for h, a in apps.items()}

    async def handle_async_request(self, request):
        return await self.t[request.url.host].handle_async_request(request)


def spoke_app(name, answers, seen):
    async def run_task(text):
        seen.append((name, text))
        a = answers.pop(0)
        if a == "BOOM":
            raise RuntimeError("x")
        return a, [("get_service_checks", {"n": 1})]
    return spoke_server.make_app(name, run_task)


URLS = {"zabbix": "http://spoke-zabbix:8300/", "kumoniji": "http://spoke-kumoniji:8300/"}


def go_a2a(question, answers, urls=URLS, local=None):
    seen = []
    apps = {f"spoke-{n}": spoke_app(n, answers[n], seen) for n in team.SPOKES}
    runner = team.a2a_runner(urls, local, transport=Route(apps))
    final, envs = asyncio.run(team.run(question, "a2a", runner, FakeLLM()))
    return final, envs, seen, runner


class A2A(unittest.TestCase):
    def test_card_and_rpc_shape(self):
        app = spoke_app("kumoniji", ["괜찮음\n[[DONE]]"], [])

        async def call():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://k") as c:
                card = (await c.get("/.well-known/agent-card.json")).json()
                bad = (await c.post("/", json={"jsonrpc": "2.0", "id": 1, "method": "tasks/cancel"})).json()
                ok = (await c.post("/", json={"jsonrpc": "2.0", "id": 2, "method": "message/send", "params": {
                    "message": {"role": "user", "messageId": "m", "contextId": "inc-1", "parts": [{"kind": "text", "text": "hi"}]}}})).json()
            return card, bad, ok

        card, bad, ok = asyncio.run(call())
        self.assertTrue(card["name"].startswith("kumoniji"))
        self.assertIn("get_kumoniji_logs", card["x-tools"])
        self.assertEqual(bad["error"]["code"], -32601)
        self.assertEqual(ok["result"]["status"]["state"], "completed")
        self.assertEqual(ok["result"]["contextId"], "inc-1")

    def test_hand_off_over_http(self):
        final, envs, seen, runner = go_a2a("쿠모니지 느려", {
            "kumoniji": ["로그 정상\n질문: 서버는?\n[[NEED_INFO:zabbix]]"],
            "zabbix": ["서버 정상\n[[DONE]]"]})
        self.assertEqual([e["from"] for e in envs], ["kumoniji", "zabbix"])
        self.assertEqual(envs[0]["evidence"], [{"tool": "get_service_checks", "args": {"n": 1}}])  # 근거가 HTTP 를 건너온다
        self.assertIn("로그 정상", seen[1][1])
        self.assertEqual(set(runner.cards), {"kumoniji", "zabbix"})  # 둘 다 카드로 확인

    def test_spoke_failure_becomes_down(self):
        final, envs, _, _ = go_a2a("쿠모니지", {"kumoniji": ["BOOM"], "zabbix": ["대신 확인: 정상\n[[DONE]]"]})
        self.assertEqual([e["marker"] for e in envs], ["DOWN", "DONE"])
        self.assertTrue(final.startswith("정리:"))  # 실패도 상황실이 정리해서 알린다

    def test_unreachable_spoke_becomes_down(self):
        urls = {**URLS, "kumoniji": "http://spoke-nowhere:8300/"}
        final, envs, _, _ = go_a2a("쿠모니지", {"kumoniji": [], "zabbix": ["SLOWX"]}, urls={**urls, "zabbix": "http://spoke-nowhere:8300/"})
        self.assertEqual([e["marker"] for e in envs], ["DOWN", "DOWN"])  # 둘 다 꺼지면 거기서 멈춘다

    def test_mixed_local_and_remote(self):
        local_seen = []

        async def local(name, task):
            local_seen.append(name)
            return "로컬 진단 정상\n[[DONE]]", []

        final, envs, seen, _ = go_a2a("서버?", {"kumoniji": [], "zabbix": []}, urls={"kumoniji": URLS["kumoniji"]}, local=local)
        self.assertEqual(local_seen, ["zabbix"])
        self.assertEqual(seen, [])



class FormAndRecheck(unittest.TestCase):  # 12-17: 답 양식(A1)과 확인 규칙(A8)
    def test_verdict_line(self):
        self.assertEqual(team.verdict_of("판단: 이상 — Mova 백엔드 응답 없음\n근거..."), "이상")
        self.assertEqual(team.verdict_of("**판단: 주의** — 느림"), "주의")
        self.assertEqual(team.verdict_of("결론: 확인 못 함 (감시 꺼 둠)"), "확인 못 함")
        self.assertEqual(team.verdict_of("정상: 지금 장애로 볼 근거 없음"), "정상")  # 양식 없음: 첫 줄로 짐작
        self.assertIsNone(team.verdict_of("근거: ..."))
        envs = [{"verdict": "정상"}, {"verdict": "이상"}, {"verdict": None}, {"verdict": "주의"}]
        self.assertEqual(team.overall(envs), "이상")

    def test_recheck_rules(self):
        base = {"from": "zabbix", "marker": "DONE", "body": "판단: 이상", "verdict": "이상", "evidence": []}
        self.assertIn("도구를 하나도", team.recheck_reason(base))
        self.assertIsNone(team.recheck_reason({**base, "evidence": [{"tool": "get_service_checks"}]}))
        self.assertIsNone(team.recheck_reason({**base, "verdict": "정상"}))
        self.assertIsNone(team.recheck_reason({**base, "marker": "TIMEOUT"}))
        code = {"from": "code", "marker": "DONE", "body": "판단: 주의\n원인은 DB", "verdict": "주의", "evidence": [{"tool": "x"}]}
        self.assertIn("수리 요청", team.recheck_reason(code))
        self.assertIsNone(team.recheck_reason({**code, "asked_by": "zabbix"}))  # 진단팀의 부탁에는 수리 판단이 필요 없다
        self.assertIsNone(team.recheck_reason({**code, "body": code["body"] + "\n수리 요청: 아니요"}))
        self.assertIsNone(team.recheck_reason({**code, "body": code["body"] + "\n**수리 요청: 예**"}))

    def test_recheck_once_and_keep_only_new_answer(self):
        calls = []

        async def run_spoke(name, task):
            calls.append(task)
            if len(calls) == 1:
                return "판단: 이상 — 다 꺼졌다 [[DONE]]", []  # 도구 없이 '이상'
            return "판단: 이상 — 다시 봐도 이상 [[DONE]]", []  # 두 번째도 도구 없음: 또 보내지 않는다

        final, envs = asyncio.run(team.run("서버 괜찮아?", "rc", run_spoke, FakeLLM()))
        self.assertEqual(len(calls), 2)
        self.assertIn("상황실 확인", calls[1])
        self.assertIn("다 꺼졌다", calls[1])  # 앞의 자기 답을 보고 고친다
        self.assertEqual([e["recheck"] for e in envs], [False, True])
        self.assertIn("다시 봐도", final)
        self.assertNotIn("다 꺼졌다", final)

    def test_summary_gets_worst_verdict(self):
        seen = []

        class LLM(FakeLLM):
            async def ainvoke(self, messages):
                seen.append(messages[-1][1])
                return await super().ainvoke(messages)

        async def run_spoke(name, task):
            if name == "zabbix":
                return "판단: 주의 — 느림\n질문: 로그 봐 줘 [[NEED_INFO:kumoniji]]", [("get_service_checks", {})]
            return "판단: 이상 — 멈춤 [[DONE]]", [("get_kumoniji_logs", {})]

        asyncio.run(team.run("경보", "wv", run_spoke, LLM()))
        self.assertIn("전체 판단(결론에 그대로): 이상", seen[0])
        self.assertIn("진단팀 주의", seen[0])

if __name__ == "__main__":
    unittest.main(verbosity=2)
