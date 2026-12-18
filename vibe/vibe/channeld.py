"""channeld.py — `vibe channel serve`, the one process that listens to the chat
app (vibe-channel.service).

It does four things, and runs no model itself:

  1. RECEIVES. Long-polls Telegram, or holds Discord's Gateway or Slack's
     Socket Mode open (chatlink.Listener makes those look like a long poll).
     Telegram ends a second poller's request, Discord would deliver to both,
     Slack to either at random — one listener per bot, so everything that has
     to hear from the phone comes through here.
  2. STARTS A JOB FOR EACH TASK. A task from the owner goes into a spool file
     and becomes `vibe channel job <id>` in a transient user unit
     (vibe-chat-<id>.service): its own process, as runner.run() needs, and
     outside this one's cgroup, so restarting the daemon (an upgrade does)
     does not kill a task half way. The job sends its own answer.
  3. HOLDS QUESTIONS OPEN. A job's gate connects to channel.sock with a
     question; it goes to the chat with Allow and Decline, and the connection
     is answered when a button is pressed (or "yes"/"no" is written), when
     the wait runs out (a no), or the job goes away.
  4. ANSWERS THE COMMANDS: /status /jobs /job /stop /new /routines /run
     /crew /help, and the pairing code.

⛔ THE OWNER ONLY, AND ONLY IN PRIVATE. A message from any account that is
not paired is dropped without a reply (a pairing code apart); a group chat or
a server channel is dropped whoever writes in it; a button pressed by anybody
else answers nothing.

⛔ AN OLD MESSAGE IS NOT RUN. Telegram keeps messages for a day while nothing
polls; Discord replays what a resumed session missed, and Slack retries an
event for a while. A task that arrives more than ten minutes after it was sent — the
desktop was off, asleep, logged out — is answered "send it again", not done:
an instruction from yesterday evening, carried out this morning with nobody
watching, is not what anybody sent.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from vibe import channel, chatlink

# (name, what it does, its argument — "" for none, ending in "?" if optional).
# Telegram shows the first two as its menu; Discord registers each as a
# command, the argument as its one option.
COMMANDS = [
    ("status", "what is running, and today's spend", ""),
    ("jobs", "the last runs", ""),
    ("job", "one run, by its ID from jobs", "ID"),
    ("stop", "stop what is running, or one run by its ID", "ID?"),
    ("estop", "E-STOP: stop every run, and start none until /resume", ""),
    ("quest", "your active quest: play it, finish it, or the next", "what?"),
    ("resume", "start work again after an E-STOP", ""),
    ("new", "start a fresh conversation", ""),
    ("routines", "the routines", ""),
    ("run", "run a routine now", "NAME"),
    ("crew", "the crew", ""),
    ("flows", "the workflows", ""),
    ("xp", "every agent's level and XP", ""),
    ("usage", "what was used, day by day: jobs, spend or tokens", "what"),
    ("rate", "nailed it or missed, for the last job", "verdict"),
    ("learned", "what ratings and corrections taught it", ""),
    ("forget", "forget a lesson, by its number from learned", "ID"),
    ("help", "what this bot does", ""),
]

# {p} is what a command is typed after: "/" — or "/vibe " in Slack.
HELP = """Send me a task in plain words: I do it on the desktop and answer here. Anything that writes a file, runs a command or acts on the desktop asks you first, with Allow and Decline. No answer in {wait} min is a no.

A message carries on from the last few unless you send {p}new, or six hours have passed.

@name task — give it to a member of the crew, or carry it through a workflow
{p}status — what is running, and today's spend
{p}jobs — the last runs · {p}job ID — one of them
{p}stop — stop what is running · {p}stop ID — one
{p}estop — stop everything, and start nothing until {p}resume ("stop everything" works too)
{p}quest — your active quest, the next step toward a goal: Play, Done, Next · {p}quest add <step> · {p}quest suggest
{p}new — start a fresh conversation
{p}routines — the routines · {p}run NAME — run one now
{p}crew — the crew · {p}flows — the workflows
{p}rate up or {p}rate down — nailed it or missed, for the last job · {p}xp — levels
{p}usage — jobs per day, the last 20 weeks · {p}usage spend, {p}usage tokens
{p}learned — what your ratings and corrections taught it · {p}forget ID — drop one"""

# At most this many tasks from the chat at once.
MAX_RUNNING = 3
# A conversation carries this many earlier tasks, and ends after this long.
CONVO_KEEP = 6
CONVO_IDLE = 6 * 3600

YES = {"yes", "y", "allow", "approve", "ok", "okay", "yep", "sure", "go ahead",
       "do it"}
NO = {"no", "n", "decline", "deny", "nope", "don't", "dont", "cancel"}


def log(msg: str) -> None:
    print(f"vibe channel: {msg}", file=sys.stderr, flush=True)


def _main_py() -> Path:
    return Path(__file__).resolve().parent.parent / "main.py"


# What starts each kind of spooled job: its verb, its unit's name and words.
_SPAWN = {"chat": (("channel", "job"), "vibe-chat", "vibe: a task from the chat app"),
          "hook": (("hook", "job"), "vibe-hook", "vibe: a task from a webhook")}


def spawn_job(job: str, kind: str = "chat") -> str:
    """Start `vibe channel job <job>` (or `vibe hook job <job>`) on its own.
    Returns "" or why not.

    In a transient user unit where there is a systemd user manager; as a plain
    child process where there is none, or when VIBE_CHANNEL_SPAWN=exec (the
    tests — which also must run THIS tree's main.py, never an installed vibe)."""
    verb, prefix, what = _SPAWN[kind]
    direct = (os.environ.get("VIBE_CHANNEL_SPAWN") == "exec"
              or not shutil.which("systemd-run")
              or not Path("/run/systemd/system").is_dir())
    if direct:
        try:
            p = subprocess.Popen([sys.executable, str(_main_py()), *verb, job],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 start_new_session=True)
        except OSError as e:
            return str(e)
        threading.Thread(target=p.wait, daemon=True).start()
        return ""
    exe = shutil.which("vibe")
    cmd = [exe] if exe else [sys.executable, str(_main_py())]
    try:
        r = subprocess.run(
            ["systemd-run", "--user", "--quiet", "--collect", "--no-block",
             f"--unit={prefix}-{job}", f"--description={what}",
             # A backstop, as for a routine: each request has its own timeout.
             "-p", "RuntimeMaxSec=3600",
             *cmd, *verb, job],
            capture_output=True, text=True, timeout=30,
            env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)
    if r.returncode != 0:
        return (r.stderr or r.stdout).strip() or f"systemd-run exited {r.returncode}"
    return ""


def _command(text: str, bot: str) -> tuple[str, str]:
    """("status", "") for "/status", ("run", "x") for "/run@mybot x"."""
    if not text.startswith("/"):
        return "", ""
    head, _, rest = text[1:].partition(" ")
    name, at, to = head.partition("@")
    if at and bot and to.lower() != bot.lstrip("@").lower():
        return "", ""
    return name.lower(), rest.strip()


def _hung_up(conn: socket.socket) -> bool:
    """True once the other end of a question's connection has closed."""
    try:
        r, _, _ = select.select([conn], [], [], 0)
        if not r:
            return False
        return conn.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


def _peer_uid(conn: socket.socket) -> int:
    try:
        creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                struct.calcsize("3i"))
        return struct.unpack("3i", creds)[1]
    except OSError:
        return -1


def _load_offset() -> int:
    try:
        return int(json.loads(channel.state_path().read_text())["offset"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _save_offset(offset: int) -> None:
    try:
        channel._write_private(channel.state_path(), {"offset": offset})
    except OSError as e:
        log(f"cannot keep the update offset: {e}")


class _Question:
    def __init__(self, cid: str, sent: list, text: str, chats: list = ()):
        self.cid = cid
        self.sent = sent            # [(chat, message id)]
        self.chats = list(chats)    # where it is being asked, known before any send
        self.text = text
        self.event = threading.Event()
        self.answer = ""            # yes | no
        self.by = ""


class Daemon:
    """The listening half. `transport` is a channel client (telegram.Telegram,
    discord.Discord, slack.Slack); `spawn` starts a job and returns "" or why
    not."""

    poll_timeout = 50

    def __init__(self, transport, spawn=None, now=time.time):
        self.t = transport
        self.p = getattr(transport, "prefix", "/")
        if hasattr(transport, "log"):
            transport.log = log
        self.spawn = spawn or spawn_job
        self.now = now
        self.bot = ""
        self.lock = threading.Lock()
        self.questions: dict[str, _Question] = {}
        self.convo: dict[int, dict] = {}
        self.started: dict[str, float] = {}
        # What feedback taught (vibe/learn.py), per chat: the last finished
        # job a message may correct, the last rating words may follow, and
        # the jobs that were themselves corrections — whose target stays the
        # work they corrected.
        self.follow: dict = {}
        self.seen: dict = {}
        self.corrections: set[str] = set()
        self.done = threading.Event()
        self._conflict = False

    # ── talking back ────────────────────────────────────────────────────
    def reply(self, ev: dict, text: str, mono: bool = False) -> None:
        try:
            self.t.send(ev["chat"], text, reply_to=ev.get("msg", 0), mono=mono)
        except Exception as e:                      # noqa: BLE001
            log(f"could not reply: {e}")

    # ── what feedback taught (vibe/learn.py) ────────────────────────────
    def _follow(self, chat):
        from vibe import learn
        f = self.follow.get(chat)
        if f is None:
            f = self.follow[chat] = learn.Followup(clock=self.now)
        return f

    def receipt(self, ev: dict, rc: dict | None, then: str = "") -> None:
        """A lesson kept, said in the chat with an Undo under it."""
        from vibe import learn
        if not rc or not rc.get("changed", True):
            return
        text = learn.say(rc)
        if rc.get("task") and rc["task"] not in rc["text"]:
            text += f"\n(on “{rc['task']}”)"
        try:
            self.t.send(ev["chat"], text + (f"\n\n{then}" if then else ""),
                        buttons=[("Undo", f"lu:{rc['id']}")])
        except Exception as e:                      # noqa: BLE001
            log(f"could not say what was learned: {e}")

    def learn_from(self, ev: dict, text: str, conv, job: str) -> None:
        """A message that corrects the chat's last piece of work ("too long,
        three bullets"), adds words to the last rating, or states a rule
        ("from now on, …") is kept as a lesson — and is still run as a task:
        a correction usually wants the work done again.

        ⚠ OWNERS ONLY, and only their own words: on_message has already
        dropped every other account."""
        from vibe import jobs, learn, station
        if not learn.enabled():
            return
        chat = ev["chat"]
        f = self._follow(chat)
        prev = conv["jobs"][-1] if conv and conv.get("jobs") else ""
        if prev and prev != self.seen.get(chat):
            r = jobs.get(prev)
            if r is not None and r["id"] == prev and r["status"] == "done":
                self.seen[chat] = prev
                who = [r["agent"]] if r["agent"] else ([] if r["flow"] else ["assistant"])
                f.did(prev, r["task"] or "", who, None, corrected=prev in self.corrections)
                if f.work is not None:
                    f.work["at"] = station._epoch(r["ended"]) or self.now()
        rc = f.hear(text)
        if rc is not None and rc["verdict"] != learn.RULE:
            self.corrections.add(job)
        self.receipt(ev, rc)

    # ── questions: from a job's gate, to the phone, and back ────────────
    def ask(self, req: dict, conn: socket.socket | None = None) -> dict:
        c = channel.load()
        chat = req.get("chat") or 0
        chats = [chat] if chat else channel.owner_chats(c)
        if not chats:
            return {"ok": False, "answer": "unsent"}
        try:
            wait = int(req.get("wait") or 0)
        except (TypeError, ValueError):
            wait = 0
        wait = max(1, min(channel.WAIT_MAX * 60, wait or channel.wait_minutes(c) * 60))
        cid = os.urandom(4).hex()
        text = channel.question_text(req)
        text = text[:1].upper() + text[1:]
        # ⚠ OPEN BEFORE IT IS SENT. A question recorded only after every send
        # had returned could be answered in that gap — "yes" typed the moment
        # it showed, or in the first chat while the second send was still in
        # flight — and the answer was told "Nothing is waiting" while the
        # question went on to time out as a no.
        sent: list = []
        q = _Question(cid, sent, text, chats)
        with self.lock:
            self.questions[cid] = q
        for ch in chats:
            if q.event.is_set():
                break
            try:
                mid = self.t.send(
                    ch, f"{text}\n\nNo answer in {max(1, wait // 60)} min is a no.",
                    buttons=[("Allow", f"y:{cid}"), ("Decline", f"n:{cid}")],
                    reply_to=req.get("reply_to") or 0 if channel.same(ch, chat) else 0)
                with self.lock:
                    sent.append((ch, mid))
            except Exception as e:                  # noqa: BLE001
                log(f"could not send a question: {e}")
        if not sent:
            with self.lock:
                self.questions.pop(cid, None)
            return {"ok": False, "answer": "unsent"}
        end = time.monotonic() + wait
        gone = False
        while not q.event.wait(0.5):
            if time.monotonic() >= end:
                break
            if conn is not None and _hung_up(conn):
                gone = True
                break
        with self.lock:
            self.questions.pop(cid, None)
        answer = q.answer or ("gone" if gone else "timeout")
        by = f" by {q.by}" if q.by else ""
        mark = {"yes": f"✓ Allowed{by}.", "no": f"✗ Declined{by}.",
                "timeout": "⌛ No answer in time — declined.",
                "gone": "The job ended before an answer."}[answer]
        for ch, mid in sent:
            try:
                self.t.edit(ch, mid, f"{text}\n\n{mark}")
            except Exception as e:                  # noqa: BLE001
                log(f"could not mark a question answered: {e}")
        return {"ok": answer == "yes", "answer": answer}

    def on_button(self, ev: dict) -> None:
        def ack(text, notice=True):
            try:
                self.t.answer_button(ev.get("query", ""), text, notice=notice)
            except Exception:                       # noqa: BLE001
                pass
        if not channel.is_owner(ev["user"]):
            ack("Only this bot's owner can answer.")
            log(f"a button pressed by an account that is not paired ({ev['user']})")
            return
        kind, _, cid = (ev.get("data") or "").partition(":")
        if kind in ("r+", "r-"):
            # Nailed it / Missed, under a job's answer (vibe/xp.py).
            from vibe import learn, xp
            try:
                out = xp.rate(cid, xp.UP if kind == "r+" else xp.DOWN)
                ack(xp.say(out))
                if ev.get("chat"):
                    self._follow(ev["chat"]).rated_it(out["job"], out["verdict"],
                                                      agents=out["agents"])
                    ask = ("Reply with what it should have done, and it will remember."
                           if out["verdict"] == xp.DOWN and not out["same"] else "")
                    self.receipt(ev, out.get("lesson"), then=ask)
            except xp.XPError as e:
                ack(str(e))
            except Exception as e:                  # noqa: BLE001
                ack("The rating was not kept.")
                log(f"a rating failed: {e}")
            return
        if kind in ("qp", "qd", "qn", "qx"):
            # Play / Done / Next under a quest, and Not yet under "did that
            # finish it?" (vibe/quests.py).
            if kind == "qx":
                ack("Still open.")
                return
            if kind == "qn":
                from vibe import quests
                ack("")
                self.show_quest(ev, quests.next_quest())
                return
            why = (self.play_quest if kind == "qp" else self.finish_quest)(ev, cid)
            ack(why or ("Started." if kind == "qp" else "Done."))
            return
        if kind == "lu":
            # Undo, under what was learned (vibe/learn.py).
            from vibe import learn
            try:
                what, ls = learn.undo(cid)
            except Exception as e:                  # noqa: BLE001
                what, ls = "", None
                log(f"an undo failed: {e}")
            if not what:
                ack("Nothing to undo — it was already taken back or forgotten.")
            else:
                ack(("Undone: " if what == "removed" else "Put back as it was: ")
                    + learn.show(ls)["text"])
            return
        with self.lock:
            q = self.questions.get(cid)
            if q is None or q.event.is_set() or kind not in ("y", "n"):
                q = None
            else:
                q.answer = "yes" if kind == "y" else "no"
                q.by = ev.get("name", "")
                q.event.set()
        if q is None:
            ack("This question is no longer open.")
        else:
            # The question's own edit says it too: news only where a toast is.
            ack("Allowed." if kind == "y" else "Declined.", notice=False)

    def _answer_by_text(self, ev: dict, answer: str) -> str:
        """A "yes"/"no" written instead of pressed. Returns what to reply, or
        "" when it answered a question (whose edit says so)."""
        with self.lock:
            open_ = [q for q in self.questions.values() if not q.event.is_set()
                     and any(channel.same(ch, ev["chat"]) for ch in q.chats)]
            if ev.get("reply_to"):
                q = next((q for q in open_
                          if any(channel.same(m, ev["reply_to"]) for _, m in q.sent)), None)
                if q is None:
                    return "That question is no longer open."
            elif len(open_) == 1:
                q = open_[0]
            elif not open_:
                return "Nothing is waiting for an answer."
            else:
                return (f"{len(open_)} questions are waiting — press a button, "
                        f"or reply to the one you mean.")
            q.answer = answer
            q.by = ev.get("name", "")
            q.event.set()
        return ""

    # ── messages ────────────────────────────────────────────────────────
    def handle(self, ev: dict) -> None:
        if ev.get("type") == "button":
            self.on_button(ev)
        elif ev.get("type") == "message":
            self.on_message(ev)

    def on_message(self, ev: dict) -> None:
        if not ev.get("private") or not ev.get("user"):
            return
        text = (ev.get("text") or "").strip()
        cmd, arg = _command(text, self.bot)
        if cmd in ("pair", "start") and arg:
            self.pair(ev, arg)
            return
        if not channel.is_owner(ev["user"]):
            log(f"ignored a message from an account that is not paired ({ev['user']})")
            return
        if ev.get("date") and self.now() - ev["date"] > channel.STALE_SECONDS:
            sent = time.strftime("%a %H:%M", time.localtime(ev["date"]))
            self.reply(ev, f"This arrived while vibe was not listening (sent "
                           f"{sent}), so it was not run. Send it again to run it.")
            return
        photos = list(ev.get("photos") or [])
        if not text and not photos:
            self.reply(ev, "I read words and pictures, and that was neither.")
            return
        # "stop everything" is an E-STOP, and while held "resume" ends it.
        from vibe import halt
        halt_ask = "" if cmd else halt.asked(text)
        if halt_ask:
            self.command(ev, halt_ask, "")
            return
        word = text.lower().rstrip(".!")
        if not cmd and not photos and (word in YES or word in NO):
            said = self._answer_by_text(ev, "yes" if word in YES else "no")
            if said:
                self.reply(ev, said)
            return
        if cmd:
            self.command(ev, cmd, arg)
            return
        self.start_job(ev, text, photos)

    def pair(self, ev: dict, code: str) -> None:
        r = channel.try_code(code, ev["user"], ev["chat"], ev.get("name", ""))
        said = {"paired": "Paired — this account can give vibe work now. "
                          f"Send a task, or {self.p}help.",
                "already": "This account is already paired.",
                "wrong": "That is not the code.",
                "expired": "That code has expired — `vibe channel pair` on the "
                           "desktop makes a new one."}.get(r)
        if r != "none":
            log(f"pairing: {r} ({ev['user']})")
        if said:
            self.reply(ev, said)

    # ── tasks ───────────────────────────────────────────────────────────
    def running(self) -> list[str]:
        """The tasks from the chat that are still going."""
        from vibe import jobs
        live = []
        for job, at in list(self.started.items()):
            row = jobs.get(job)
            if row is None:
                # Spawned, and the job has not written its row yet.
                if time.monotonic() - at < 60:
                    live.append(job)
                else:
                    self.started.pop(job, None)
            elif jobs.state(row) == "running":
                live.append(job)
            else:
                self.started.pop(job, None)
        return live

    def start_job(self, ev: dict, text: str, photos: list | None = None,
                  quest: int = 0) -> bool:
        """Start a task as its own process; False when it was not (and the
        chat was told why)."""
        from vibe import halt, spend
        if halt.held() is not None:
            self.reply(ev, halt.said_held(f"{self.p}resume"))
            return
        agent = flow = ""
        if text.startswith("@"):
            name, _, rest = text[1:].partition(" ")
            from vibe import crew, flows
            # A member first, then a workflow: a name both use is the member's.
            if rest.strip() and crew.load(name.lower()) is not None:
                agent, text = name.lower(), rest.strip()
            elif rest.strip() and flows.load(name.lower()) is not None:
                flow, text = name.lower(), rest.strip()
            elif rest.strip():
                who = ", ".join(m["name"] for m in crew.members()) or "nobody yet"
                fl = ", ".join(f["name"] for f in flows.all_flows())
                self.reply(ev, f"Nobody on the crew is called {name}, and no workflow "
                               f"is. The crew: {who}." + (f" Workflows: {fl}." if fl else ""))
                return
        live = self.running()
        if len(live) >= MAX_RUNNING:
            self.reply(ev, f"{len(live)} tasks are already running — {self.p}stop, or "
                           f"wait for one to finish.")
            return
        conv = self.convo.get(ev["chat"])
        if conv and self.now() - conv["at"] > CONVO_IDLE:
            conv = None
        history = list(conv["jobs"][-CONVO_KEEP:]) if conv else []
        job = spend.new_job()
        try:
            # A played quest's words are the quest's, not a correction.
            if not quest:
                self.learn_from(ev, text, conv, job)
        except Exception as e:                      # noqa: BLE001
            log(f"could not keep what that message taught: {e}")
        # The pictures go as the app's references: the job's own process
        # fetches them, so a slow download holds up nobody else's message.
        channel.spool_write(job, {"task": text, "chat": ev["chat"],
                                  "msg": ev.get("msg", 0), "history": history,
                                  "agent": agent, "flow": flow,
                                  "photos": list(photos or []),
                                  **({"quest": int(quest)} if quest else {})})
        why = self.spawn(job)
        if why:
            channel.spool_take(job)
            self.reply(ev, f"Could not start it: {why}")
            log(f"could not start a task: {why}")
            return
        self.started[job] = time.monotonic()
        self.convo[ev["chat"]] = {"jobs": history + [job], "at": self.now()}
        try:
            self.t.typing(ev["chat"])
        except Exception:                           # noqa: BLE001
            pass
        return True

    # ── commands ────────────────────────────────────────────────────────
    def command(self, ev: dict, cmd: str, arg: str) -> None:
        fn = {"start": self.cmd_help, "help": self.cmd_help,
              "status": self.cmd_status, "jobs": self.cmd_jobs,
              "job": self.cmd_job, "stop": self.cmd_stop, "new": self.cmd_new,
              "estop": self.cmd_estop, "resume": self.cmd_resume,
              "quest": self.cmd_quest, "quests": self.cmd_quest,
              "routines": self.cmd_routines, "run": self.cmd_run,
              "crew": self.cmd_crew, "flows": self.cmd_flows, "xp": self.cmd_xp,
              "usage": self.cmd_usage,
              "rate": self.cmd_rate, "learned": self.cmd_learned,
              "forget": self.cmd_forget}.get(cmd)
        if fn is None:
            self.reply(ev, f"I don't know {self.p}{cmd}. {self.p}help lists what I do.")
            return
        try:
            fn(ev, arg)
        except Exception as e:                      # noqa: BLE001
            self.reply(ev, f"{self.p}{cmd} failed: {e}")

    def cmd_help(self, ev, arg):
        self.reply(ev, HELP.format(wait=channel.wait_minutes(), p=self.p))

    def _live_rows(self) -> list:
        """Every run going now that the chat may stop: its own tasks, and the
        routines. Top-level only — a crew member stops with its job."""
        from vibe import jobs
        rows = []
        for r in jobs.recent(200):
            if "." in r["id"] or jobs.state(r) != "running":
                continue
            if r["routine"] or r["origin"] == "chat" or r["id"] in self.started:
                rows.append(r)
        return rows

    @staticmethod
    def _what(r) -> str:
        from vibe import jobs
        who = (f"routine {r['routine']}" if r["routine"]
               else f"@{r['agent']}" if r["agent"]
               else f"@{r['flow']}" if r["flow"] else "task")
        task = (r["task"] or "").replace("\n", " ")
        if len(task) > 60:
            task = task[:59] + "…"
        return f"{jobs.short(r['id'])}  {who}: {task}"

    def cmd_status(self, ev, arg):
        from vibe import spend
        rows = self._live_rows()
        with self.lock:
            waiting = sum(1 for q in self.questions.values() if not q.event.is_set())
        from vibe import halt
        lines = [f"Listening as @{self.bot.lstrip('@')}." if self.bot else "Listening."]
        if halt.held() is not None:
            lines.append(f"E-STOP: everything is stopped ({halt.since() or 'held'}). "
                         f"{self.p}resume starts work again.")
        lines.append(f"Running: {len(rows)}" if rows else "Nothing is running.")
        lines += [f"  {self._what(r)}" for r in rows]
        if waiting:
            lines.append(f"Waiting for your answer: {waiting}")
        lines.append(f"Spent: {spend.summary_line()}")
        self.reply(ev, "\n".join(lines))

    def cmd_jobs(self, ev, arg):
        from vibe import jobs, spend
        rows = [r for r in jobs.recent(10)]
        if not rows:
            self.reply(ev, "No runs yet.")
            return
        out = []
        for r in rows:
            cost = spend.job_total(r["id"])
            out.append(f"{jobs.short(r['id']):<10} {jobs.state(r):<7} "
                       f"{r['started'][5:16]}" + (f"  ${cost:.2f}" if cost >= 0.005 else ""))
            who = (r["routine"] and f"routine {r['routine']}") or \
                  (r["agent"] and f"@{r['agent']}") or \
                  (r["flow"] and f"@{r['flow']}") or \
                  ("chat" if r["origin"] == "chat" else "run")
            task = (r["task"] or "").replace("\n", " ")
            out.append(f"  {who} · {task[:48] + ('…' if len(task) > 48 else '')}")
        self.reply(ev, "\n".join(out), mono=True)

    def cmd_job(self, ev, arg):
        import contextlib
        import io
        from vibe import routine_cli
        if not arg:
            self.reply(ev, f"Which one? {self.p}job ID — {self.p}jobs lists them.")
            return
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            routine_cli.verb_jobs(["show", arg.split()[0]])
        self.reply(ev, buf.getvalue().rstrip() or "(nothing)", mono=True)

    def cmd_stop(self, ev, arg):
        rows = self._live_rows()
        if arg:
            from vibe import jobs
            rows = [r for r in rows if r["id"].startswith(arg) or jobs.short(r["id"]) == arg]
        if not rows:
            self.reply(ev, "Nothing like that is running." if arg else "Nothing is running.")
            return
        stopped = []
        for r in rows:
            try:
                os.kill(int(r["pid"]), signal.SIGTERM)
                stopped.append(self._what(r))
            except (OSError, TypeError, ValueError) as e:
                stopped.append(f"{self._what(r)} — could not stop it: {e}")
        self.reply(ev, "Stopping:\n" + "\n".join(f"  {s}" for s in stopped))

    def cmd_estop(self, ev, arg):
        from vibe import halt
        who = ev.get("name") or "the chat app"
        self.reply(ev, halt.said_estop(halt.hold(f"the chat app ({who})"), f"{self.p}resume"))

    def cmd_resume(self, ev, arg):
        from vibe import halt
        self.reply(ev, halt.said_resume(halt.release()))

    def cmd_new(self, ev, arg):
        self.convo.pop(ev["chat"], None)
        self.follow.pop(ev["chat"], None)
        self.seen.pop(ev["chat"], None)
        self.reply(ev, "Starting fresh — the next task has no earlier context.")
        # A new conversation opens on the active quest.
        from vibe import quests
        if quests.active() is not None:
            self.show_quest(ev)

    # ── quests (vibe/quests.py) ─────────────────────────────────────────
    @staticmethod
    def quest_buttons(q) -> list:
        return [("▶ Play", f"qp:{q['id']}"), ("✓ Done", f"qd:{q['id']}"), ("Next", "qn:")]

    def show_quest(self, ev, q=None, head: str = "") -> None:
        from vibe import quests
        q = q if q is not None else quests.active()
        text = (head + "\n\n" if head else "") + quests.card(q)
        try:
            self.t.send(ev["chat"], text, buttons=self.quest_buttons(q) if q else None)
        except Exception as e:                      # noqa: BLE001
            log(f"could not show the quest: {e}")

    def play_quest(self, ev, mid) -> str:
        """Start the quest as a task of this chat; "" or why not."""
        from vibe import quests
        q = quests.get(mid) if mid else quests.active()
        if q is None or q["completed"]:
            return "That quest is not open any more."
        if not self.start_job(ev, quests.task_text(q), quest=q["id"]):
            return "Not started."
        return ""

    def finish_quest(self, ev, mid) -> str:
        from vibe import quests
        try:
            q, nxt = quests.done(int(mid) if mid else None)
        except (quests.QuestError, ValueError) as e:
            return str(e)
        head = f"Quest done: {q['title']}. {quests.score_line()}."
        if nxt is None:
            self.reply(ev, head + " No open quest left.")
        else:
            self.show_quest(ev, nxt, head=head + " Next:")
        return ""

    def cmd_quest(self, ev, arg):
        from vibe import quests
        sub, _, words = (arg or "").strip().partition(" ")
        sub = sub.lower()
        if sub == "add":
            try:
                q = quests.add(words)
            except quests.QuestError as e:
                self.reply(ev, str(e).replace("`vibe goal add <goal>`", "`vibe goal add <goal>` on the computer"))
                return
            self.reply(ev, f"Added quest #{q['id']} toward “{q['goal']}”.")
        elif sub in ("", "show", "list"):
            self.show_quest(ev)
        elif sub == "next":
            self.show_quest(ev, quests.next_quest())
        elif sub == "done":
            why = self.finish_quest(ev, None)
            if why:
                self.reply(ev, why)
        elif sub == "play":
            why = self.play_quest(ev, None)
            if why:
                self.reply(ev, why)
        elif sub == "suggest":
            # ONE model call, off this thread: the listener keeps answering.
            def go():
                try:
                    got = quests.suggest()
                except Exception as e:              # noqa: BLE001
                    self.reply(ev, f"No suggestions: {e}")
                    return
                if not got:
                    self.reply(ev, "No new steps came back.")
                    return
                self.reply(ev, f"Suggested for “{got[0]['goal']}”:\n"
                           + "\n".join(f"  ✦ #{q['id']} {q['title']}" for q in got)
                           + f"\n\n{self.p}quest next shows them one at a time.")
            threading.Thread(target=go, daemon=True).start()
            self.reply(ev, "Asking for next steps…")
        else:
            self.reply(ev, f"{self.p}quest, {self.p}quest next, {self.p}quest play, "
                           f"{self.p}quest done, {self.p}quest add <step> or {self.p}quest suggest.")

    def cmd_routines(self, ev, arg):
        from vibe import jobs, routines
        rows = routines.all_routines()
        if not rows:
            self.reply(ev, "No routines. `vibe routine add` on the desktop makes one.")
            return
        out = []
        for r in rows:
            if r.get("broken"):
                out.append(f"{r['name']}  (its file does not read)")
                continue
            last = jobs.last_for(r["name"])
            out.append(f"{r['name']}  {'on' if r.get('enabled', True) else 'off'}  "
                       f"{r['schedule']}"
                       + (f"  last {jobs.state(last)} {last['started'][5:16]}" if last else ""))
        self.reply(ev, "\n".join(out), mono=True)

    def cmd_run(self, ev, arg):
        from vibe import routines
        from vibe.routines import RoutineError
        if not arg:
            self.reply(ev, f"Which routine? {self.p}run NAME — {self.p}routines lists them.")
            return
        try:
            r = routines.load(arg.split()[0].lower())
        except RoutineError as e:
            self.reply(ev, str(e))
            return
        from vibe import halt
        if halt.held() is not None:
            self.reply(ev, halt.said_held(f"{self.p}resume"))
            return
        rc, msg = routines._systemctl("start", "--no-block",
                                      routines.service_name(r["name"]))
        if rc != 0:
            self.reply(ev, f"Could not start it: {msg}")
            return
        rep = channel.reports()
        self.reply(ev, f"Started {r['name']}."
                   + (" Its result comes here when it ends." if rep == "all" else
                      " You hear from it here only if it fails." if rep == "failures"
                      else " Results are not sent here (`vibe channel set --reports`)."))

    def cmd_crew(self, ev, arg):
        from vibe import crew
        rows = crew.members()
        if not rows:
            self.reply(ev, "No crew. `vibe crew add NAME --preset researcher` on "
                           "the desktop adds one.")
            return
        self.reply(ev, "\n".join(f"@{m['name']} — {m['role']}" for m in rows)
                   + "\n\n@name task gives one of them a task.")

    def cmd_usage(self, ev, arg):
        """The calendar, a character a day so twenty weeks fit a phone."""
        from vibe import usage
        word = (arg or "").strip().lower()
        metric = {"runs": "jobs", "cost": "spend", "money": "spend"}.get(word, word or "jobs")
        if metric not in usage.METRICS:
            self.reply(ev, f"{self.p}usage, {self.p}usage spend or {self.p}usage tokens")
            return
        self.reply(ev, usage.render(usage.calendar(), metric, cell=1), mono=True)

    def cmd_xp(self, ev, arg):
        from vibe import crew, xp
        t = xp.table()
        names = [xp.ASSISTANT] + [m["name"] for m in crew.members()]
        names += [n for n in t if n not in names]
        zero = {"xp": 0, "level": 1}
        y = xp.total(t)
        from vibe import quests
        st = quests.stats()
        lines = [f"You: level {y['level']} · {y['xp']} XP"
                 + (f" · {quests.score_line(st)}" if st["done"] else "")]
        lines += [f"{n}: level {t.get(n, zero)['level']} · {t.get(n, zero)['xp']} XP"
                  for n in names]
        if not t:
            lines.append(f"\nNothing rated yet. Press ▲ Nailed it under an answer, or "
                         f"{self.p}rate up.")
        self.reply(ev, "\n".join(lines))

    def cmd_rate(self, ev, arg):
        from vibe import jobs, xp
        words = arg.split()
        if not words or words[0].lower() not in xp.VERDICTS or len(words) > 2:
            self.reply(ev, f"{self.p}rate up — nailed it · {self.p}rate down — missed. "
                           f"It rates the last job that did work, or {self.p}rate up ID.")
            return
        if len(words) == 2:
            job = words[1]
        else:
            r = xp.last_rateable()
            if r is None:
                self.reply(ev, "Nothing to rate yet.")
                return
            job = r["id"]
        try:
            out = xp.rate(job, words[0])
            self.reply(ev, f"{jobs.short(out['job'])}: {xp.say(out)}")
        except xp.XPError as e:
            self.reply(ev, str(e))

    def cmd_learned(self, ev, arg):
        from vibe import learn
        rows = learn.lessons()
        if not rows:
            self.reply(ev, "Nothing learned yet. Press ▼ Missed under an answer and say "
                           "what it should have done, or correct it in your next message.")
            return
        mark = {"keep": "▲", "avoid": "▼", "rule": "◆"}
        lines = [f"{ls['id']}. {mark[learn.show(ls)['tone']]} {learn.show(ls)['text']}"
                 for ls in rows[:12]]
        more = f"\n…and {len(rows) - 12} more on the desktop (`vibe learn`)." if len(rows) > 12 else ""
        off = "" if learn.enabled() else "Learning is off: none of these is used.\n\n"
        self.reply(ev, off + "\n".join(lines) + more
                   + f"\n\n{self.p}forget ID drops one.")

    def cmd_forget(self, ev, arg):
        from vibe import learn
        if not arg.strip():
            self.reply(ev, f"{self.p}forget ID — the number from {self.p}learned.")
            return
        had = learn.forget(arg.strip())
        self.reply(ev, f"Forgot: {learn.show(had)['text']}" if had
                   else f"No lesson {arg.strip()} — {self.p}learned lists them.")

    def cmd_flows(self, ev, arg):
        from vibe import flows
        rows = flows.all_flows()
        if not rows:
            self.reply(ev, "No workflows. `vibe flow add NAME --preset research-line` "
                           "on the desktop adds one.")
            return
        self.reply(ev, "\n".join(f"@{f['name']} — {f['description'] or f['steps']}"
                                 for f in rows)
                   + "\n\n@name task carries a task through one of them.")

    # ── the socket ──────────────────────────────────────────────────────
    def listen(self) -> socket.socket:
        path = channel.sock_path()
        channel._private_dir(path.parent)
        if path.exists() or path.is_symlink():
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(2)
            try:
                probe.connect(str(path))
            except OSError:
                path.unlink()
            else:
                raise channel.ChannelError("another `vibe channel serve` is already running")
            finally:
                probe.close()
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(path))
        os.chmod(path, 0o600)
        srv.listen(16)
        return srv

    def accept_loop(self, srv: socket.socket) -> None:
        while not self.done.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=self.handle_conn, args=(conn,), daemon=True).start()

    def handle_conn(self, conn: socket.socket) -> None:
        try:
            if _peer_uid(conn) != os.getuid():
                return
            conn.settimeout(10)
            buf = b""
            while not buf.endswith(b"\n") and len(buf) < (1 << 20):
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            conn.settimeout(None)
            try:
                req = json.loads(buf)
            except ValueError:
                return
            op = req.get("op") if isinstance(req, dict) else ""
            if op == "ping":
                with self.lock:
                    waiting = len(self.questions)
                out = {"ok": True, "bot": self.bot, "waiting": waiting,
                       "running": len(self.running())}
            elif op == "ask":
                out = self.ask(req, conn)
            else:
                out = {"ok": False, "answer": "unknown"}
            conn.sendall(json.dumps(out).encode() + b"\n")
        except OSError:
            pass
        finally:
            conn.close()

    # ── the loop ────────────────────────────────────────────────────────
    def _refused(self, e: channel.TransportError) -> str:
        """The log line a fatal error ends the listener with."""
        name = getattr(self.t, "name", "telegram")
        if e.code in (401, 4004):
            return (f"{getattr(self.t, 'title', 'the chat app')} refused the bot token — "
                    f"`vibe channel add {name}` takes a new one")
        return f"{e} — `vibe channel add {name}` sets it up again"

    def run(self) -> int:
        srv = self.listen()
        threading.Thread(target=self.accept_loop, args=(srv,), daemon=True).start()
        try:
            offset = _load_offset()
            delay = 0
            while not self.done.is_set():
                if not self.bot:
                    try:
                        self.bot = self.t.me()
                    except channel.TransportError as e:
                        if e.fatal:
                            log(self._refused(e))
                            return 1
                    # The menu once the app has answered at all: set before,
                    # a network that was down at start left it unset for good.
                    if self.bot:
                        try:
                            self.t.set_commands(COMMANDS)
                        except Exception as e:      # noqa: BLE001
                            log(f"could not set the command menu: {e}")
                try:
                    events, nxt = self.t.poll(offset, timeout=self.poll_timeout)
                    delay = 0
                    if self._conflict:
                        log("polling again")
                        self._conflict = False
                except channel.TransportError as e:
                    if e.fatal:
                        log(self._refused(e))
                        return 1
                    if e.conflict:
                        if not self._conflict:
                            log(f"{e} — another program is reading this bot's "
                                f"messages (vibe on another machine with the same "
                                f"token, or a webhook); waiting")
                            self._conflict = True
                        delay = 30
                    else:
                        delay = e.retry_after or min(60, max(2, delay * 2))
                        log(f"{e} — trying again in {delay}s")
                    self.done.wait(delay)
                    continue
                for ev in chatlink.albums(events):
                    try:
                        self.handle(ev)
                    except Exception as e:          # noqa: BLE001
                        log(f"while handling a message: {type(e).__name__}: {e}")
                if nxt != offset:
                    offset = nxt
                    _save_offset(offset)
            return 0
        finally:
            self.done.set()
            close = getattr(self.t, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:                   # noqa: BLE001
                    pass
            try:
                srv.close()
            except OSError:
                pass
            try:
                channel.sock_path().unlink()
            except OSError:
                pass


def serve() -> int:
    """`vibe channel serve`: what vibe-channel.service runs."""
    c = channel.load()
    k = channel.kind(c)
    if not k:
        log("no chat app is set up — `vibe channel add telegram|discord|slack`")
        return 0
    t = channel.transport(k)
    if t is None:
        log(f"no bot token — `vibe channel add {k}`")
        return 0
    if k in ("discord", "slack") and channel.websockets_missing():
        # ⚠ 0, NOT 1: a failed unit is restarted, and restarting will not
        # install a package. The status line says what to do.
        log(channel.websockets_missing())
        return 0

    def _term(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, _term)
    d = Daemon(t)
    try:
        return d.run()
    except channel.ChannelError as e:
        log(str(e))
        return 1
    except KeyboardInterrupt:
        return 0
