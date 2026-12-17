"""sentry_watch 시험: 모델, Sentry 없이 목록 읽기와 '처음 보는 것만' 고르기를 본다.  python test_sentry_watch.py"""
import asyncio
import os
import tempfile
import unittest

import sentry_watch as w

LIST = ("Sentry 오류 (운영, 해결 안 됨, 최근 24시간, 180분 안에 처음 생김): 2건\n"
        "- issue 77 [mova] ZeroDivisionError: division by zero · apps.mova.api in score · 3번, 사용자 1명 · 처음 12-16 12:00 · 마지막 12-16 12:10 · error\n"
        "- issue 78 [news] KeyError: 'id' · apps.news · 1번, 사용자 0명 · 처음 12-16 12:05 · 마지막 12-16 12:05 · error")


class Watch(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "seen.json")

    def test_parse(self):
        self.assertEqual(w.parse(LIST)[0], ("77", "mova", "ZeroDivisionError: division by zero"))
        self.assertIsNone(w.parse("Sentry 읽기 열쇠가 아직 없습니다 (...)"))
        self.assertEqual(w.parse("Sentry 오류 (운영): 0건\n(없음)"), [])
        self.assertEqual(w.text_of([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]), "a\nb")

    def test_first_run_only_remembers(self):
        self.assertEqual(w.pick_new(w.parse(LIST), self.path), [])          # 처음: 적기만
        self.assertEqual(w.pick_new(w.parse(LIST), self.path), [])          # 이미 봄
        more = LIST + "\n- issue 79 [home-ai] ValueError: x · y · 1번, 사용자 0명 · 처음 · 마지막 · error"
        self.assertEqual(w.pick_new(w.parse(more), self.path), [("79", "home-ai", "ValueError: x")])
        self.assertEqual(w.pick_new(w.parse(more), self.path), [])

    def test_no_key_does_nothing(self):
        self.assertEqual(w.pick_new(w.parse("Sentry 읽기 열쇠가 아직 없습니다"), self.path), [])
        self.assertFalse(os.path.exists(self.path))  # 열쇠 없을 때 '처음 켬'도 쓰지 않는다

    def test_poll_and_question(self):
        w.save_seen({"77"}, self.path)
        got = asyncio.run(w.poll(lambda args: asyncio.sleep(0, result=LIST), self.path))
        self.assertEqual([g[0] for g in got], ["78"])
        self.assertTrue(w.question("78", "news", "KeyError").startswith("[Sentry] 새 오류 issue 78"))

    def test_issue_url(self):
        self.assertEqual(w.issue_url("168526148"), "https://suvisdev.sentry.io/issues/168526148/")
        with self.assertRaises(ValueError):  # 숫자가 아닌 값은 주소에 넣지 않는다
            w.issue_url("../x")


class Defer(unittest.TestCase):
    def test_unsee_lets_issue_come_back(self):  # 12-17 점검 R5: 한도에 걸린 오류를 버리지 않고 미룬다
        import tempfile
        p = os.path.join(tempfile.mkdtemp(), "seen.json")
        rows = [("1", "mova", "a"), ("2", "mova", "b")]
        w.pick_new(rows, p)  # 처음: 적기만
        new = [("3", "mova", "c")]
        self.assertEqual(w.pick_new(rows + new, p), new)
        self.assertEqual(w.pick_new(rows + new, p), [])
        w.unsee("3", p)
        self.assertEqual(w.pick_new(rows + new, p), new)


if __name__ == "__main__":
    unittest.main()
