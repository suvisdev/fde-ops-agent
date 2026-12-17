"""봇 생존 신호 시험: 보내는 조건과, 가짜 Zabbix 서버로 실제 보내기."""
import json
import os
import socket
import struct
import threading
import unittest

import heartbeat


def fake_zabbix(info: str):
    """한 번 받고 정해진 info 로 답하는 가짜 trapper. (포트, 받은 값 목록) 을 돌려준다."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    got = []

    def run():
        conn, _ = srv.accept()
        with conn:
            head = conn.recv(13)
            size = struct.unpack("<Q", head[5:13])[0]
            body = b""
            while len(body) < size:
                body += conn.recv(size - len(body))
            got.append(json.loads(body))
            out = json.dumps({"response": "success", "info": info}).encode()
            conn.sendall(b"ZBXD\x01" + struct.pack("<Q", len(out)) + out)
        srv.close()

    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1], got


class Alive(unittest.TestCase):
    def test_not_ready(self):
        self.assertFalse(heartbeat.is_alive(1000, False, 1000, True))

    def test_watch_stale(self):
        self.assertFalse(heartbeat.is_alive(10000, True, 10000 - heartbeat.STALE - 1, True))

    def test_watch_fresh(self):
        self.assertTrue(heartbeat.is_alive(10000, True, 9000, True))

    def test_no_watch_ignores_tick(self):
        self.assertTrue(heartbeat.is_alive(10000, True, 0, False))


class Send(unittest.TestCase):
    def test_sends_value(self):
        port, got = fake_zabbix("processed: 1; failed: 0; total: 1; seconds spent: 0.0001")
        info = heartbeat.send("127.0.0.1", port, "Zabbix server")
        self.assertIn("processed: 1", info)
        self.assertEqual(got[0]["data"][0], {"host": "Zabbix server", "key": "ops.bot.alive", "value": "1"})

    def test_dropped_value_is_error(self):
        port, _ = fake_zabbix("processed: 0; failed: 1; total: 1; seconds spent: 0.0001")
        with self.assertRaises(RuntimeError):
            heartbeat.send("127.0.0.1", port, "없는 호스트")


class Target(unittest.TestCase):
    def test_off_without_env(self):
        os.environ.pop("ZABBIX_TRAPPER", None)
        self.assertIsNone(heartbeat.target())

    def test_parse(self):
        os.environ["ZABBIX_TRAPPER"] = "zabbix-server:10051"
        try:
            self.assertEqual(heartbeat.target(), ("zabbix-server", 10051, "Zabbix server"))
        finally:
            os.environ.pop("ZABBIX_TRAPPER", None)


if __name__ == "__main__":
    unittest.main()
