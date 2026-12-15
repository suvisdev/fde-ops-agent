#!/usr/bin/env python3
"""Zabbix 에 값 하나 보내기 (zabbix_sender 와 같은 약속, 설치 없이 파이썬 기본만).

  python3 zabbix_heartbeat.py <키> <값> [호스트]
  ZABBIX_SERVER(필수, 예: 서버의 Tailscale 이름), ZABBIX_PORT(기본 10051), ZABBIX_HOST(기본 wsl-laptop)
ZABBIX_SERVER 가 없거나 보내기에 실패해도 종료 코드는 0 이다(신호 때문에 본 작업이 실패하지 않게). 결과는 표준 오류로만 알린다.
"""
import json
import os
import socket
import struct
import sys


def send(server, port, host, key, value, timeout=10):
    body = json.dumps({"request": "sender data", "data": [{"host": host, "key": key, "value": str(value)}]}).encode()
    with socket.create_connection((server, port), timeout=timeout) as s:
        s.sendall(b"ZBXD\x01" + struct.pack("<Q", len(body)) + body)
        head = s.recv(13)
        size = struct.unpack("<Q", head[5:13])[0]
        data = b""
        while len(data) < size:
            chunk = s.recv(size - len(data))
            if not chunk:
                break
            data += chunk
    return json.loads(data).get("info", "")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("사용: zabbix_heartbeat.py <키> <값> [호스트]")
    server = os.environ.get("ZABBIX_SERVER", "")
    if not server:
        print("ZABBIX_SERVER 가 없어 신호를 보내지 않음", file=sys.stderr)
        sys.exit(0)
    host = sys.argv[3] if len(sys.argv) > 3 else os.environ.get("ZABBIX_HOST", "wsl-laptop")
    try:
        info = send(server, int(os.environ.get("ZABBIX_PORT", "10051")), host, sys.argv[1], sys.argv[2])
        print(f"Zabbix 신호: {info}", file=sys.stderr)
    except Exception as e:
        print(f"Zabbix 신호 실패(백업과는 무관): {type(e).__name__}", file=sys.stderr)
    sys.exit(0)
