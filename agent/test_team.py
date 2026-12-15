"""운영 팀(team.py) 시험: 모델 없이 가짜 담당으로 총괄의 길 고르기와 안전장치를 본다.

  python test_team.py      (이미지 안: docker compose ... run --rm --entrypoint python agent test_team.py)
"""
import asyncio
import os
import tempfile
import unittest

os.environ["TEAM_DB"] = os.path.join(tempfile.mkdtemp(), "team.db")
os.environ["A2A_SPOKE_TIMEOUT"] = "0.5"
import team  # noqa: E402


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
        return a, [("get_service_checks", {})]

    return run_spoke, log


def go(question, answers, thread="t"):
    run_spoke, log = fake(answers)
    llm = FakeLLM()
    final, envs = asyncio.run(team.run(question, thread, run_spoke, llm))
    return final, envs, log, llm


class Parse(unittest.TestCase):
    def test_markers(self):
        self.assertEqual(team.parse("결론: 정상\n[[DONE]]"), ("결론: 정상", "DONE", None))
        self.assertEqual(team.parse("결론: 이상\n질문: PC 켜져 있어?\n[[NEED_INFO:Zabbix]]"),
                         ("결론: 이상", "NEED_INFO:zabbix", "PC 켜져 있어?"))
        self.assertEqual(team.parse("끝 표시를 잊음")[1], "DONE")
        self.assertEqual(team.parse("재시작 필요\n[[NEED_HUMAN]]")[1], "NEED_HUMAN")

    def test_first_spoke(self):
        self.assertEqual(team.first_spoke("쿠모니지 괜찮아?"), "kumoniji")
        self.assertEqual(team.first_spoke("Problem: Kumoniji 백엔드"), "kumoniji")
        self.assertEqual(team.first_spoke("서버 괜찮아?"), "zabbix")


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
        self.assertIn("로그에 오류 없음", log[1][1])  # 진단 담당은 쿠모니지 담당의 보고를 받아 본다
        self.assertEqual(llm.calls, 1)  # 둘 이상이면 총괄이 정리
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
        final, envs, _, llm = go("쿠모니지", {"kumoniji": ["SLOW"], "zabbix": []})
        self.assertEqual(envs[0]["marker"], "TIMEOUT")
        self.assertEqual(llm.calls, 1)  # 응답 없음도 총괄이 정리해서 알린다

    def test_history_and_envelopes_saved(self):
        go("첫 질문", {"zabbix": ["답1\n[[DONE]]"], "kumoniji": []}, thread="h")
        _, _, log, _ = go("PC 문제야?", {"zabbix": ["답2\n[[DONE]]"], "kumoniji": []}, thread="h")
        self.assertIn("첫 질문", log[0][1])  # 같은 스레드의 앞 대화가 담당에게 간다
        with team._db() as con:
            self.assertGreater(con.execute("SELECT COUNT(*) FROM envelopes").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
