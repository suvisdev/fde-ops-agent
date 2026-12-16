"""사건 기록과 수리-확인 고리 시험. 진짜 재시작, 진짜 모델은 쓰지 않는다.

  python test_repair.py
"""
import asyncio
import os
import tempfile
import unittest

os.environ["INCIDENT_DB"] = os.path.join(tempfile.mkdtemp(), "incidents.db")
import incidents  # noqa: E402
import repair  # noqa: E402


def fakes(result="성공", quick=("ok",), verifier=("확인: 나음\n200 (12:00:10)\n[[DONE]]",)):
    log = {"exec": 0, "asked": []}
    quick, verifier = list(quick), list(verifier)

    async def execute():
        log["exec"] += 1
        return result

    async def quick_check():
        return quick.pop(0) if len(quick) > 1 else quick[0]

    async def ask(task):
        log["asked"].append(task)
        return verifier.pop(0) if len(verifier) > 1 else verifier[0]

    return execute, quick_check, ask, log


def fix(iid, **kw):
    ex, qc, ask, log = fakes(**kw)
    report, outcome = asyncio.run(repair.run_and_verify(iid, "쿠모니지 재시작", "주인", ex, qc, ask,
                                                        wait_quick=0, tries_quick=3, wait_verify=0, tries_verify=3))
    return report, outcome, log


class Records(unittest.TestCase):
    def test_same_alert_twice_is_one_incident(self):
        a = incidents.open_incident("alert", "Mova 백엔드 응답 없음 (3번 연속)")
        b = incidents.open_incident("alert", "Mova 백엔드 응답 없음 (3번 연속)")
        self.assertEqual(a, b)
        self.assertEqual(incidents.get(a)["service"], "mova")

    def test_zabbix_resolved_closes_only_untreated(self):
        a = incidents.open_incident("alert", "News 백엔드 응답 없음 (3번 연속)")
        self.assertEqual(incidents.resolved_by_zabbix("Resolved in 2m 0s: News 백엔드 응답 없음 (3번 연속)"), a)
        self.assertEqual(incidents.get(a)["outcome"], "self_resolved")
        b = incidents.open_incident("alert", "쿠모니지 백엔드 응답 없음")
        incidents.update(b, action="쿠모니지 재시작")
        incidents.resolved_by_zabbix("Resolved in 1m 0s: 쿠모니지 백엔드 응답 없음")
        self.assertEqual(incidents.get(b)["outcome"], "open")  # 처치한 사건의 결과는 수리 확인이 정한다

    def test_sentry_analysis_closes(self):
        iid = incidents.open_incident("sentry", "Sentry 오류: ZeroDivisionError x", "mova")
        incidents.update(iid, diagnosis="원인: n 이 0")
        incidents.close(iid, "analysed")
        r = incidents.get(iid)
        self.assertEqual(r["outcome"], "analysed")
        self.assertIn("분석만 함", incidents.line(r))
        self.assertNotEqual(incidents.open_incident("sentry", "Sentry 오류: ZeroDivisionError x", "mova"), iid)  # 닫힌 뒤 같은 제목은 새 사건

    def test_past_finds_similar_same_service(self):
        old = incidents.open_incident("alert", "홈 AI 백엔드 응답 없음 (3번 연속, WSL 은 켜져 있음)")
        incidents.update(old, diagnosis="Ollama 꺼짐")
        incidents.close(old, "self_resolved")
        other = incidents.open_incident("alert", "Mova 화면 접속 실패")
        incidents.close(other, "self_resolved")
        new = incidents.open_incident("alert", "홈 AI 백엔드 응답 없음 (3번 연속)")
        text = incidents.past_text("home_ai", "홈 AI 백엔드 응답 없음 (3번 연속)", exclude=new)
        self.assertIn("Ollama 꺼짐", text)
        self.assertNotIn("Mova", text)
        self.assertEqual(incidents.past_text("arda", "Arda 없음"), "")

    def test_symptom_and_service(self):
        self.assertEqual(incidents.symptom_of("Resolved in 1m 59s: Mova 백엔드 응답 없음"), "Mova 백엔드 응답 없음")
        self.assertEqual(incidents.symptom_of("Problem: 쿠모니지 백엔드 응답 없음"), "쿠모니지 백엔드 응답 없음")
        self.assertEqual(incidents.service_of("쿠모니지 사이트 접속 실패"), "kumoniji")


class Repair(unittest.TestCase):
    def setUp(self):
        self.iid = incidents.open_incident("alert", f"쿠모니지 백엔드 응답 없음 {self._testMethodName}")

    def test_fixed_and_verified_by_other_spoke(self):
        report, outcome, log = fix(self.iid)
        self.assertEqual(outcome, "resolved")
        self.assertEqual(log["exec"], 1)
        self.assertIn("고친 쪽이 아니라 네가 다시 잰다", log["asked"][0])
        inc = incidents.get(self.iid)
        self.assertEqual((inc["action"], inc["approved_by"], inc["outcome"]), ("쿠모니지 재시작", "주인", "resolved"))
        self.assertIn("진단 담당: 나음", inc["verify"])
        self.assertIn("처치 뒤 나음", report)

    def test_waits_for_new_measurement(self):
        _, outcome, log = fix(self.iid, verifier=("확인: 모름\n아직 새 측정 없음", "확인: 나음\n200"))
        self.assertEqual(len(log["asked"]), 2)
        self.assertEqual(outcome, "resolved")

    def test_not_fixed(self):
        report, outcome, _ = fix(self.iid, quick=("응답 없음 (URLError)",), verifier=("확인: 안 나음\n502",))
        self.assertEqual(outcome, "not_resolved")
        self.assertIn("재시작으로 안 풀리는 문제", report)

    def test_restart_failed(self):
        _, outcome, _ = fix(self.iid, result="실패(코드 255)")
        self.assertEqual(outcome, "not_resolved")

    def test_verifier_down_still_records(self):
        async def boom(task):
            raise ConnectionError()

        ex, qc, _, _ = fakes()
        report, outcome = asyncio.run(repair.run_and_verify(self.iid, "쿠모니지 재시작", "주인", ex, qc, boom,
                                                            wait_quick=0, tries_quick=1, wait_verify=0, tries_verify=2))
        self.assertEqual(outcome, "resolved")  # /health 는 ok, Zabbix 확인만 못 함 → 그렇게 적는다
        self.assertIn("/health 로만 확인", report)

    def test_stats_count(self):
        n0, ok0 = incidents.stats("쿠모니지 재시작")
        fix(self.iid)
        n1, ok1 = incidents.stats("쿠모니지 재시작")
        self.assertEqual((n1 - n0, ok1 - ok0), (1, 1))

    def test_never_auto_for_user_impacting(self):
        self.assertFalse(repair.RUNBOOK["쿠모니지 재시작"]["auto"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
