"""쿠모니지 게임 서버 재시작: 사람이 디스코드 버튼으로 승인할 때만 한다.

- 할 수 있는 일은 하나뿐이다: 쿠모니지 VM 에서 `docker compose restart server` (DB, 터널은 그대로).
- AI(에이전트)는 이 기능을 부를 수 없다. 봇 코드가 버튼을 띄우고, 주인이 [재시작]을 누를 때만 실행한다.
- 서버 쪽 SSH 열쇠는 VM 에서 강제 명령(command=...)에 묶여 있어서, 이 열쇠로는 그 한 줄 말고 아무것도 못 한다.
- 10분에 한 번까지. 재시작 뒤 /health 가 ok 로 돌아오는지 확인해서 알려 준다.

환경 변수(zabbix/bot.env) / 파일(zabbix/keys/, git 에 안 올라감, setup_kumoniji_restart.sh 가 만듦):
  KUMONIJI_SSH_HOST   쿠모니지 VM 주소
  KUMONIJI_SSH_USER   재시작 전용 사용자 (기본 kumoniji-restart)
  /keys/kumoniji_restart, /keys/known_hosts
"""
import asyncio
import json
import os
import time
import urllib.request

import discord

import incidents
import repair

HOST = os.environ.get("KUMONIJI_SSH_HOST", "")
USER = os.environ.get("KUMONIJI_SSH_USER", "kumoniji-restart")
KEY = "/keys/kumoniji_restart"
KNOWN = "/keys/known_hosts"
HEALTH = "https://kumoniji.suvisdev.cloud/health"
COOLDOWN = 600
_last = 0.0


def ready() -> bool:
    return bool(HOST) and os.path.exists(KEY) and os.path.exists(KNOWN)


def _health() -> str:
    try:
        # Cloudflare 가 파이썬 기본 이름(Python-urllib)은 막아서(403) 이름을 붙인다
        req = urllib.request.Request(HEALTH, headers={"User-Agent": "fde-ops-agent/1.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.load(r).get("status", "?")
    except Exception as e:
        return f"응답 없음 ({type(e).__name__})"


async def health() -> str:
    return await asyncio.to_thread(_health)


async def _restart() -> str:
    p = await asyncio.create_subprocess_exec(
        "ssh", "-i", KEY, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={KNOWN}", "-o", "ConnectTimeout=10",
        f"{USER}@{HOST}",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(p.communicate(), 90)
    except asyncio.TimeoutError:
        p.kill()
        return "시간 초과(90초)"
    text = out.decode(errors="replace").strip()[-300:]
    return "성공" if p.returncode == 0 else f"실패(코드 {p.returncode}) {text}"


class RestartView(discord.ui.View):
    def __init__(self, owner: int, iid: str):
        super().__init__(timeout=1800)  # 30분 안에 안 누르면 버튼이 사라진다
        self.owner = owner
        self.iid = iid

    async def interaction_check(self, it: discord.Interaction) -> bool:
        if it.user.id != self.owner:
            await it.response.send_message("주인만 누를 수 있습니다.", ephemeral=True)
            return False
        return True

    async def _close(self, it: discord.Interaction, note: str):
        for b in self.children:
            b.disabled = True
        await it.response.edit_message(content=f"{it.message.content}\n→ {note}", view=self)
        self.stop()

    @discord.ui.button(label="재시작", style=discord.ButtonStyle.danger)
    async def approve(self, it: discord.Interaction, _):
        global _last
        left = COOLDOWN - (time.monotonic() - _last)
        if _last and left > 0:
            await it.response.send_message(f"방금 재시작했습니다. {int(left // 60) + 1}분 뒤에 다시 할 수 있습니다.", ephemeral=True)
            return
        _last = time.monotonic()
        await self._close(it, f"{it.user.display_name} 님이 승인, 재시작 중…")
        print(f"쿠모니지 재시작 승인: {it.user} {time.strftime('%m-%d %H:%M:%S')}", flush=True)
        await it.followup.send("-# 수리 담당이 재시작하고, 진단 담당이 Zabbix 새 측정으로 다시 확인합니다 (1~3분).")
        report, outcome = await repair.run_and_verify(self.iid, "쿠모니지 재시작", it.user.display_name,
                                                      _restart, health, repair.ask_diagnosis)
        print("쿠모니지 재시작 결과:", outcome, self.iid, flush=True)
        await it.followup.send(report)

    @discord.ui.button(label="취소", style=discord.ButtonStyle.secondary)
    async def cancel(self, it: discord.Interaction, _):
        incidents.update(self.iid, verify="재시작 취소함")
        await self._close(it, "취소함")


async def offer(where, owner: int, why: str, iid: str = ""):
    """재시작 버튼을 띄운다. 설정이 안 되어 있으면 안내만 한다. iid 가 없으면 사건을 새로 연다."""
    if not ready():
        await where.send("-# 쿠모니지 재시작 버튼은 아직 설정 전입니다 (서버에서 zabbix/setup_kumoniji_restart.sh).")
        return
    iid = iid or incidents.open_incident("request", "쿠모니지 재시작 요청", "kumoniji", str(getattr(where, "id", "")))
    state = await health()
    n, ok = incidents.stats("쿠모니지 재시작")
    spec = repair.RUNBOOK["쿠모니지 재시작"]
    await where.send(
        f"**쿠모니지 게임 서버를 재시작할까요?** ({why})\n"
        f"- 지금 /health: **{state}**\n"
        f"- 하는 일: {spec['does']}, 몇 초 걸림\n"
        f"- 주의: {spec['impact']}\n"
        f"- 지난 기록: 이 처치 {n}번 중 {ok}번 나음" + (" (첫 기록)" if not n else "") + f" · 사건 `{iid}`",
        view=RestartView(owner, iid))
