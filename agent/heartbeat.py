"""봇 생존 신호 (12-17, A4 데드맨 스위치).

봇이 5분마다 Zabbix 에 값 1을 보낸다. Zabbix 트리거가 15분 동안 값이 없으면(nodata) 경보를 울리고,
그 경보는 봇을 거치지 않고 Zabbix 가 디스코드 웹훅으로 직접 보낸다. 그래서 봇이 죽어도 알림이 온다.

보내는 조건(is_alive): 디스코드에 붙어 있고, Sentry 지켜보기 반복이 최근에 돌았을 것.
봇 프로세스는 살아 있는데 일은 멈춘 경우(연결 끊김, 반복 멈춤)도 신호가 끊겨 잡힌다.

ZABBIX_TRAPPER(예: zabbix-server:10051)가 없으면 아무것도 보내지 않는다.
보내기는 zabbix_sender 와 같은 약속(zabbix/zabbix_heartbeat.py 와 같은 방식)이고 파이썬 기본만 쓴다.
"""
import json
import os
import socket
import struct

KEY = "ops.bot.alive"
EVERY = 300          # 5분마다 보냄
STALE = 3600         # Sentry 지켜보기가 이보다 오래 안 돌면 멈춘 것으로 봄 (한 바퀴 = 분석 몇 분 + 10분 쉼)


def target() -> tuple[str, int, str] | None:
    addr = os.environ.get("ZABBIX_TRAPPER", "").strip()
    if not addr:
        return None
    server, _, port = addr.partition(":")
    return server, int(port or 10051), os.environ.get("HEARTBEAT_HOST", "Zabbix server")


def is_alive(now: float, ready: bool, last_tick: float, watching: bool) -> bool:
    """디스코드에 붙어 있고, 지켜보기를 켠 경우엔 그 반복이 STALE 안에 돌았으면 참."""
    if not ready:
        return False
    if watching and now - last_tick > STALE:
        return False
    return True


def send(server: str, port: int, host: str, key: str = KEY, value: str = "1", timeout: float = 10) -> str:
    """값 하나를 Zabbix trapper 로 보내고 서버의 답(info)을 돌려준다. 실패하면 예외."""
    body = json.dumps({"request": "sender data", "data": [{"host": host, "key": key, "value": str(value)}]}).encode()
    with socket.create_connection((server, port), timeout=timeout) as s:
        s.sendall(b"ZBXD\x01" + struct.pack("<Q", len(body)) + body)
        head = b""
        while len(head) < 13:
            chunk = s.recv(13 - len(head))
            if not chunk:
                raise ConnectionError("Zabbix 가 답 없이 끊음")
            head += chunk
        size = struct.unpack("<Q", head[5:13])[0]
        data = b""
        while len(data) < size:
            chunk = s.recv(size - len(data))
            if not chunk:
                break
            data += chunk
    reply = json.loads(data)
    if reply.get("response") != "success":
        raise RuntimeError(f"Zabbix 가 받지 않음: {reply}")
    info = reply.get("info", "")
    if "processed: 0" in info:  # 호스트나 항목 이름이 틀리면 success 인데 처리 0 건이다
        raise RuntimeError(f"Zabbix 가 값을 버림(호스트·키 확인): {info}")
    return info
