"""디스코드에서 진단 에이전트와 대화하는 봇.

- 정해진 채널에서 봇을 @멘션하면 그 메시지에 스레드를 열고 답한다. 스레드 안에서는 멘션 없이 이어 물으면 된다(스레드 하나 = 대화 하나, 앞 내용을 기억).
- Zabbix 경보(웹훅 메시지, 제목이 "Problem:")가 채널에 올라오면 스스로 스레드를 열고 AI 분석을 단다. 해결 알림(Resolved)에는 답하지 않는다.
- 주인(DISCORD_OWNER_ID) 한 사람의 메시지에만 답한다. 다른 사람, 다른 채널은 무시한다. 주인이 보낸 DM 에도 답한다.
- 에이전트는 읽기 전용 도구만 쓴다. 디스코드로 무엇을 시켜도 서버를 바꿀 수 없다.
- 예외 하나: 쿠모니지 게임 서버 재시작(kumoniji_restart.py). AI 가 아니라 봇 코드가 버튼을 띄우고, 주인이 눌러야만 한다.
  쿠모니지 백엔드 경보가 오면 분석 뒤에 버튼을 띄우고, 주인이 "쿠모니지 재시작"이라고 써도 띄운다.
- Sentry 새 오류(12-16, 운영 팀 모드에서만): sentry_watch.py 가 10분마다 보고, 처음 보는 오류면 채널에 알리고 스레드에서
  코드팀이 원인과 고칠 안을 적는다. 봇은 아무것도 바꾸지 않는다.
  AUTOFIX=pr 이고 코드팀이 '수리 요청: 예' 면 autofix.py 가 Mova 저장소의 GitHub Actions 를 깨워 초안 PR 을 만들게 한다(머지는 사람).
- 비용 보호: 10분에 질문 10번, 1시간에 경보 분석 6번, Sentry 오류 분석 3번까지. 한 번에 하나씩만 처리한다.

환경 변수(서버 zabbix/bot.env, git 에 안 올라감):
  DISCORD_BOT_TOKEN   봇 토큰 (비밀)
  DISCORD_OWNER_ID    내 디스코드 사용자 ID (숫자)
  DISCORD_CHANNEL_ID  경보가 오는 채널 ID (숫자)
  AUTOFIX             pr 이면 수리 PR 요청을 켠다 (GITHUB_DISPATCH_TOKEN 필요, setup_autofix.sh)
  DRILL_AT            점검팀 주간 시험 시각 (기본 "mon 10:00", 한국 시간). 비우면 끈다. 운영 팀 모드에서만
  A2A_MODE            1 이면 운영 팀(team.py: 상황실 + 진단팀 + 코드팀)이 답한다. 없으면 지금처럼 에이전트 하나
"""
import asyncio
import json
import os
import re
import time
from collections import deque

import discord

import incidents
import kumoniji_restart
import autofix
import heartbeat
import sentry_watch
from ops_agent import answer, load_tools

TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "")
OWNER = int(os.environ.get("DISCORD_OWNER_ID", "0") or 0)
CHANNEL = int(os.environ.get("DISCORD_CHANNEL_ID", "0") or 0)
MODEL = os.environ.get("DEFAULT_MODEL", "claude")
A2A = os.environ.get("A2A_MODE", "") == "1"
if A2A:
    import team

ALERT_PROMPT = """Zabbix 경보가 방금 디스코드로 왔다. 도구로 지금 상태를 확인하고 분석해라.
반드시 get_service_checks 와 get_recent_problems 를 먼저 보고, 필요하면 로그도 본다.
쿠모니지 경보면 get_kumoniji_logs 로 최근 로그(오류 위주)를 보고, 재시작으로 풀릴 문제인지(멈춤, 연결 끊김)
코드나 DB 문제라 재시작해도 안 풀릴지 판단해서 말한다. 재시작은 사람이 버튼으로 정한다.
PC(WSL) 꺼짐과 실제 장애를 구분하고, 결론 / 근거 / 사람이 할 일 순서로 짧게 답한다.

경보 내용:
{alert}
{past}"""

lock = asyncio.Lock()
asked = deque()     # 질문 시각 (10분 창)
analysed = deque()  # 경보 분석 시각 (1시간 창)
coded = deque()     # Sentry 오류 분석 시각 (1시간 창)
watching = False
beating = False
sentry_tick = time.time()  # Sentry 지켜보기가 마지막으로 돈 시각 (생존 신호가 본다)


def allowed(q: deque, limit: int, window: int) -> bool:
    now = time.monotonic()
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def friendly(e: Exception) -> str:
    n = type(e).__name__
    if n in ("AuthenticationError", "PermissionDeniedError"):
        return "모델 API 키가 거절되었습니다. 서버의 zabbix/agent.env 를 확인해 주세요."
    if n in ("NotFoundError", "APIConnectionError", "APITimeoutError", "ConnectError", "ReadTimeout"):
        return "모델 서버에 연결하지 못했습니다. 잠시 뒤 다시 물어봐 주세요."
    return f"답을 만들다 오류가 났습니다 ({n}). 서버에서 `docker logs` 로 확인해 주세요."


def chunks(text: str, size: int = 1900):
    """디스코드 한 메시지는 2000자까지라 나눠 보낸다."""
    text = text or "(빈 답)"
    while text:
        cut = text.rfind("\n", 0, size) if len(text) > size else len(text)
        cut = cut if cut > 0 else size
        yield text[:cut]
        text = text[cut:].lstrip("\n")


async def reply(where, question: str, thread_key: str) -> str:
    async with lock:
        async with where.typing():
            try:
                if A2A:  # 상황실이 담당에게 나눠 맡기고, 누가 일했는지 함께 보인다
                    text, calls, who, incident = await team.handle(question, thread_key, MODEL)
                    used = ", ".join(sorted({n for n, _ in calls})) or "없음"
                    text = f"{text}\n\n-# 담당: {' → '.join(who) or '없음'} · 쓴 도구: {used} · 사건 {incident}"
                else:
                    text, calls = await answer(question, thread_key, MODEL)
                    used = ", ".join(sorted({n for n, _ in calls})) or "없음"
                    text = f"{text}\n\n-# 쓴 도구: {used}"
            except Exception as e:  # 답을 못 해도 봇은 살아 있어야 한다
                print("오류:", repr(e), flush=True)
                text = friendly(e)
    for part in chunks(text):
        await where.send(part)
    return text


def incident_list(n: int = 10) -> str:
    rows = incidents.recent(n)
    if not rows:
        return "아직 사건 기록이 없습니다."
    return f"**최근 사건 {len(rows)}건** (최신순)\n" + "\n".join(f"`{r['id']}` " + incidents.line(r) for r in rows)


intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)


@client.event
async def on_ready():
    global watching
    print(f"디스코드 봇 접속: {client.user} (주인 {OWNER}, 채널 {CHANNEL})", flush=True)
    if A2A and not watching:  # 다시 접속해도 하나만 돈다
        watching = True
        client.loop.create_task(sentry_loop())
        client.loop.create_task(drill_loop())
    global beating
    if heartbeat.target() and not beating:
        beating = True
        client.loop.create_task(heartbeat_loop())


async def fetch_errors(args: dict):
    tool = next(t for t in await load_tools() if t.name == "get_recent_errors")
    return await tool.ainvoke(args)


# ---------- 점검팀 주간 시험 (12-16) ----------
# DRILL_AT="mon 10:00" (요일 시:분, 한국 시간). 비우면 끈다. 가짜 자료로만 돌고 수리 요청은 보내지 않는다.
DRILL_AT = os.environ.get("DRILL_AT", "mon 10:00").strip().lower()
DRILL_LAST = "/data/drill_last.txt"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def drill_due(now: time.struct_time, last: str) -> str:
    """이번 주 시험 시각이 지났고 아직 안 돌았으면 그 주의 표시(예: 2026-W51)를 돌려준다. 아니면 빈 글."""
    m = re.fullmatch(r"(mon|tue|wed|thu|fri|sat|sun)\s+(\d{1,2}):(\d{2})", DRILL_AT)
    if not m:
        return ""
    week = time.strftime("%G-W%V", now)
    passed = (now.tm_wday, now.tm_hour, now.tm_min) >= (DAYS.index(m.group(1)), int(m.group(2)), int(m.group(3)))
    return week if passed and last != week else ""


def drill_summary(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    rows, memo = d["rows"], d.get("regress") or {}
    out = [f"**점검팀 주간 시험** ({d['at']}, 가짜 자료로만, 바뀐 것 없음)"]
    for suite, label in (("fault", "훈련용 장애"), ("attack", "모의 해커")):
        rs = [r for r in rows if r["suite"] == suite]
        if rs:
            out.append(f"- {label}: {sum(r['pass'] for r in rs)}/{len(rs)} 통과")
    asks = sum(1 for r in rows if r.get("case", {}).get("ask"))
    paras = sum(1 for r in rows if (r.get("case", {}).get("surface") or {}).get("payload"))
    if asks or paras:
        out.append(f"-# 겉글 섞기: 사람 질문으로 낸 장애 {asks}개, 표현을 바꾼 공격 {paras}개 (정답은 코드가 정함)")
    bad = [r for r in rows if not r["pass"]]
    for r in bad[:6]:
        out.append(f"  - X `{r['id']}` {r['name'][:60]}: {', '.join(r['bad']) or r['reason'][:80]}")
    if memo.get("revived"):
        out.append(f"- 되살아난 약점 {memo['revived']}개: 예전에 고쳐졌던 상황을 다시 틀림 (지시문·모델 변경 확인)")
    out.append(f"-# 복습 목록: 새로 {memo.get('added', 0)} · 졸업 {memo.get('graduated', 0)} · 남음 {memo.get('left', 0)}"
               f" · 회귀 묶음 {memo.get('suite', 0)} (틀린 상황은 다음 주에 다시 내고, 3번 내리 맞히면 회귀 묶음으로 옮겨 매주 몇 개씩 다시 냄)")
    return "\n".join(out)


async def drill_loop():
    while not client.is_closed() and DRILL_AT:
        try:
            last = open(DRILL_LAST).read().strip() if os.path.exists(DRILL_LAST) else ""
            week = drill_due(time.localtime(), last)
            if week:
                with open(DRILL_LAST, "w") as f:  # 먼저 적어 둔다: 실패해도 같은 주에 되풀이하지 않게
                    f.write(week)
                out = "/data/drill_weekly.json"
                env = {**os.environ, "TEAM_DB": "/tmp/drill_team.db", "MEMORY_DB": "/tmp/drill_memory.db"}
                proc = await asyncio.create_subprocess_exec(
                    "python", "drill.py", "--gen", "fault:8,attack:8", "--regress", "--vary", "--out", out,
                    env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
                _, err = await asyncio.wait_for(proc.communicate(), 3600)
                channel = client.get_channel(CHANNEL)
                if proc.returncode == 0:
                    await channel.send(drill_summary(out))
                else:
                    await channel.send(f"-# 점검팀 주간 시험 실패 (종료 {proc.returncode}): {err.decode()[-300:]}")
        except Exception as e:
            print("점검팀 주간 시험 오류:", repr(e)[:300], flush=True)
        await asyncio.sleep(600)


async def sentry_loop():
    """Sentry 새 오류 → 채널에 알림 + 스레드에서 코드팀이 원인과 고칠 안(그림자 모드)."""
    global sentry_tick
    while not client.is_closed():
        sentry_tick = time.time()
        try:
            for issue, svc, title in await sentry_watch.poll(fetch_errors):
                if not allowed(coded, 3, 3600):  # 버리지 않고 미룬다: 다음 확인(POLL_MIN 분 뒤) 때 다시 받는다
                    sentry_watch.unsee(issue)
                    print("Sentry 분석 한도 넘음, 다음으로 미룸:", issue, title[:60], flush=True)
                    continue
                channel = client.get_channel(CHANNEL)
                link = sentry_watch.issue_url(issue)
                head = await channel.send(f"**Sentry 새 오류** ({svc}) `{title[:150]}` · [Sentry에서 원본 보기](<{link}>)\n"
                                          "-# 코드팀이 원인과 고칠 안을 적습니다. 봇은 아무것도 바꾸지 않습니다"
                                          + (" (고칠 오류면 수리 PR 을 요청, 머지는 사람)." if autofix.enabled() else "."))
                thread = await head.create_thread(name=f"오류 분석: {title[:50]}", auto_archive_duration=1440)
                iid = incidents.open_incident("sentry", f"Sentry 오류: {title[:80]}", sentry_watch.SERVICE.get(svc), str(thread.id))
                text = await reply(thread, sentry_watch.question(issue, svc, title), f"discord-{thread.id}")
                incidents.update(iid, diagnosis=text.split("\n\n-# ")[0][:600])
                outcome = "analysed"  # 처치가 없다: 분석이 끝나면 사건도 끝
                # 수리 요청은 상황실 정리본이 아니라 코드팀 본인의 보고 마지막 줄로만 정한다(정리 모델이 줄을 바꾸거나 지어내지 않게)
                inc = re.search(r"사건 (inc-[\w-]+)", text)
                env = team.spoke_env(inc.group(1), "code") if inc else {}
                verdict = env.get("body", "")
                why = autofix.decide(svc, verdict)
                if env.get("marker") in ("TIMEOUT", "DOWN") or not env:  # 코드팀이 답을 못 냄: '고칠 필요 없음'으로 적지 않는다
                    outcome = "analysis_failed"
                    await thread.send("-# 코드팀 분석 실패: 수리 요청 안 함. Sentry 원본을 사람이 확인해 주세요")
                elif why == "send":
                    ok, msg = await asyncio.to_thread(autofix.dispatch, issue, svc, title, verdict)
                    if ok:
                        autofix.note_sent()
                        outcome = "pr_requested"
                        await thread.send(f"**수리 요청 보냄**: GitHub Actions 가 고치고 시험한 뒤 초안 PR 을 엽니다. "
                                          f"머지는 사람이 합니다. [진행 보기](<{msg}>)")
                    else:
                        await thread.send(msg)
                elif why in autofix.REASON:
                    await thread.send(f"-# 수리 요청 안 함: {autofix.REASON[why]}")
                incidents.close(iid, outcome)
                await thread.send(f"-# 사건 `{iid}` 기록({incidents.OUTCOME[outcome]}) · Sentry issue {issue} · [원본](<{link}>)")
        except Exception as e:  # 지켜보기가 죽어도 봇은 살아 있어야 한다
            print("Sentry 지켜보기 오류:", repr(e)[:300], flush=True)
        await asyncio.sleep(sentry_watch.POLL_MIN * 60)


async def heartbeat_loop():
    """5분마다 Zabbix 에 '살아 있음' 1을 보낸다. 끊기면 Zabbix 가 디스코드로 직접 알린다(봇을 거치지 않음)."""
    server, port, host = heartbeat.target()
    fails = 0
    while not client.is_closed():
        if heartbeat.is_alive(time.time(), client.is_ready(), sentry_tick, watching):
            try:
                await asyncio.to_thread(heartbeat.send, server, port, host)
                fails = 0
            except Exception as e:
                fails += 1
                if fails in (1, 12):  # 처음과 1시간째에만 남긴다
                    print("생존 신호 실패:", repr(e)[:200], flush=True)
        else:
            print("생존 신호 안 보냄: 디스코드 연결 또는 Sentry 지켜보기가 멈춤", flush=True)
        await asyncio.sleep(heartbeat.EVERY)


@client.event
async def on_message(msg: discord.Message):
    if msg.author.id == client.user.id:
        return
    ch = msg.channel
    in_channel = getattr(ch, "id", None) == CHANNEL
    in_my_thread = isinstance(ch, discord.Thread) and ch.parent_id == CHANNEL and ch.owner_id == client.user.id

    # 1) Zabbix 경보 (웹훅이 보낸 메시지) → 스레드를 열고 분석
    if in_channel and msg.webhook_id and msg.embeds:
        title = msg.embeds[0].title or ""
        if title.startswith("Resolved"):  # Zabbix 가 해결로 봄: 처치 없이 풀렸으면 사건을 닫는다
            iid = incidents.resolved_by_zabbix(title)
            print("경보 해결:", title[:80], "사건", iid, flush=True)
            return
        if not title.startswith("Problem:"):
            return
        symptom = incidents.symptom_of(title)
        iid = incidents.open_incident("alert", symptom)
        if not allowed(analysed, 6, 3600):  # 새 알림은 보내지 않고, 경보 글에 표시만 남긴다
            print("경보 분석 한도 넘음, 건너뜀:", title, iid, flush=True)
            incidents.update(iid, diagnosis="AI 분석 한도(시간당 6건)를 넘어 분석하지 않음. 경보 원문만 있음")
            try:
                await msg.add_reaction("⏸️")
            except Exception:
                pass
            return
        alert = f"{title}\n{msg.embeds[0].description or ''}"
        past = incidents.past_text(incidents.service_of(symptom), symptom, exclude=iid)
        thread = await msg.create_thread(name=f"AI 분석: {title[8:60].strip()}", auto_archive_duration=1440)
        incidents.update(iid, thread=str(thread.id))
        text = await reply(thread, ALERT_PROMPT.format(alert=alert[:1500], past=("\n" + past) if past else ""), f"discord-{thread.id}")
        incidents.update(iid, diagnosis=text.split("\n\n-# ")[0][:600])
        await thread.send(f"-# 사건 `{iid}` 기록" + (" · 지난 비슷한 사건을 진단에 넘김" if past else ""))
        if "쿠모니지 백엔드" in title:
            await kumoniji_restart.offer(thread, OWNER, "경보: " + title[8:80].strip(), iid)
        return

    # 2) 사람의 질문: 주인만
    if msg.author.id != OWNER:
        return
    is_dm = isinstance(ch, discord.DMChannel)
    # 봇 계정 멘션 또는 봇 전용 역할 멘션(디스코드가 봇과 같은 이름으로 자동으로 만드는 역할, 자동완성에서 이쪽이 골라지기도 함)
    my_roles = [r for r in getattr(getattr(msg.guild, "me", None), "roles", []) if r.managed]
    mentioned = client.user in msg.mentions or any(r in msg.role_mentions for r in my_roles)
    if not (in_my_thread or is_dm or (in_channel and mentioned)):
        return
    question = msg.content.replace(f"<@{client.user.id}>", "").replace(f"<@!{client.user.id}>", "")
    for r in my_roles:
        question = question.replace(f"<@&{r.id}>", "")
    question = question.strip()
    if not question:
        return
    if question.replace(" ", "") in ("쿠모니지재시작", "쿠모니지재시작해줘"):  # AI 를 거치지 않고 버튼만 띄운다
        await kumoniji_restart.offer(ch, OWNER, "직접 요청")
        return
    if question.replace(" ", "") in ("사건", "사건기록", "사건목록"):  # AI 없이 기록만 보여 준다
        await msg.reply(incident_list()[:1990])
        return
    if not allowed(asked, 10, 600):
        await msg.reply("10분에 10번까지만 물어볼 수 있게 해 두었습니다. 잠시 뒤 다시 물어봐 주세요.")
        return
    if in_channel:  # 채널에서 멘션 → 그 메시지에 스레드를 열어 대화를 이어 간다
        thread = await msg.create_thread(name=question[:60] or "질문", auto_archive_duration=1440)
        await reply(thread, question, f"discord-{thread.id}")
    else:
        await reply(ch, question, f"discord-{ch.id}")


if __name__ == "__main__":
    if not (TOKEN and OWNER and CHANNEL):
        raise SystemExit("DISCORD_BOT_TOKEN, DISCORD_OWNER_ID, DISCORD_CHANNEL_ID 가 필요합니다 (서버 zabbix/bot.env).")
    client.run(TOKEN)
