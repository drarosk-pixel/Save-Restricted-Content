import argparse
import asyncio
import fcntl
import getpass
import io
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from urllib.parse import urlsplit

from telethon import Button, TelegramClient, errors, events, functions, types

from telethon.sessions import MemorySession, SQLiteSession

from login_flow import OwnerLogin
from two_step import complete as complete_two_step
from clone import Clone, resolve_group
from journal import Journal

STATE = Path(os.environ.get("CLONE_STATE_DIR", "state"))


def save(path, obj):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(obj), encoding="utf-8")
    temp.replace(path)


def client(name, config, **kwargs):
    return TelegramClient(str(STATE / name), config["api_id"], config["api_hash"], **kwargs)


async def setup():
    config = {"api_id":int(input("Telegram API ID: ").strip()), "api_hash":getpass.getpass("Telegram API hash: ").strip(),
              "token":getpass.getpass("New clone bot token from BotFather: ").strip()}
    if not config["api_hash"] or ":" not in config["token"]:
        raise ValueError("The API hash and a dedicated bot token are required.")
    user = client("account", config)
    control = client("controller", config)
    try:
        await user.start(phone=lambda:input("Telegram phone number (international format): "),
                         code_callback=lambda:getpass.getpass("Telegram login code: "), password=lambda:getpass.getpass("Two-step password: "))
        if (await user.get_me()).bot:
            raise ValueError("Connect a personal Telegram account for history access.")
        await control.start(bot_token=config["token"])
        bot = await control.get_me()
        if not bot.bot or str(bot.id) != config["token"].split(":")[0]:
            raise ValueError("This state directory is already connected to a different bot.")
        # The two authenticated session files suffice for future runs.
        save(STATE/"config.json", {k:v for k,v in config.items() if k != "token"})
        print(f"Setup complete. Start the worker, then open @{bot.username} in Telegram.")
    finally:
        await control.disconnect()
        await user.disconnect()


async def phone_login():
    """Run on the owner's interactive terminal. The controller only receives a ready session."""
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("Run login-phone in a private interactive terminal.")
    config = runtime_config()
    owner = config.get("owner")
    if not owner:
        raise ValueError("Configure CLONE_OWNER_ID before using phone login.")
    ready = STATE / "phone-ready.session"
    if ready.exists():
        print("A verified login is waiting. Choose Check login in the bot.")
        return
    with tempfile.TemporaryDirectory(dir=STATE) as directory:
        account = TelegramClient(str(Path(directory) / "phone"), config["api_id"], config["api_hash"],
                                 device_model="Quiz Group Cloner")
        try:
            await account.start(phone=lambda: input("Telegram phone number (international format): ").strip(),
                                code_callback=lambda: getpass.getpass("Telegram login code (hidden): ").strip(),
                                password=lambda: getpass.getpass("Telegram two-step password (hidden): "))
            who = await account.get_me()
            if not who or who.bot or who.id != owner:
                await account.log_out()
                raise ValueError("Sign in with the configured owner's Telegram account.")
        finally:
            await account.disconnect()
        os.replace(Path(directory) / "phone.session", ready)
    print("Account verified. Choose Check login in your bot.")


def action(label, data):
    return Button.inline(label, data.encode())


class Console:
    def __init__(self, user, bot, owner):
        self.user, self.bot, self.owner = user, bot, owner
        self.engine = self.task = None
        self.step = self.source = self.source_spec = self.destination = self.ticket = None
        self.notice = ""
        self.login = None

    async def say(self, text, buttons=None):
        await self.bot.send_message(self.owner, text, buttons=buttons, parse_mode=None, link_preview=False)

    def working(self):
        return self.task is not None and not self.task.done()

    async def restore(self):
        path = STATE/"selected.json"
        if path.exists():
            src, dst = json.loads(path.read_text())
            source = await self.user.get_entity(types.PeerChannel(src))
            dest = await self.user.get_entity(types.PeerChannel(dst))
            self.open(source, dest)

    def open(self, src, dst):
        if self.engine:
            self.engine.j.db.close()
        journal = Journal(STATE/f"{src.id}-{dst.id}.sqlite3")
        self.engine = Clone(self.user, src, dst, journal)

    async def status(self):
        e = self.engine
        if not e:
            return await self.say("Select two groups to copy existing messages, quizzes and their index.",
                                  [[action("New clone", "new")]])
        counts, notes = e.j.counts()
        phase = e.j.get("phase","ready")
        state = "Running" if self.working() else ("Finished" if phase == "done" else "Paused")
        lines = [f"{state} · {phase}", f"{e.src.title} → {e.dst.title}",
                 f"Posts copied: {counts.get('post',0)} · Topics mapped: {counts.get('topic',0)}",
                 f"Report entries: {notes}"]
        checks = dict(e.j.db.execute("SELECT result,count(*) FROM indexes GROUP BY result"))
        if checks:
            lines.append(f"Indexes verified: {checks.get('verified', 0)} · "
                         f"Partial: {checks.get('partial', 0)} · Failed: {checks.get('failed', 0)}")
        destination = e.j.get("root")
        if not destination:
            first = e.j.db.execute("SELECT new FROM sent ORDER BY new LIMIT 1").fetchone()
            if first:
                destination = f"{e.links.base}/{first[0]}"
        if destination:
            lines.append(f"Open destination: {destination}")
        if text := self.notice or e.j.get("notice"):
            lines.append(text)
        pending = e.j.get("pending")
        if pending:
            lines.append(f"Unconfirmed source IDs: {', '.join(str(x['old']) for x in pending)}. "
                         "Check the destination. If all arrived, send /resolve followed by the destination message IDs in that order. "
                         "If none arrived, send /retry. For a partial delivery use /resolve with 0 for each missing post.")
        choices = [[action("Refresh", "status"),action("Report", "report")]]
        if self.working():
            choices.append([action("Pause", "pause")])
        else:
            if phase != "done" and not pending:
                choices.append([action("Resume", "resume")])
            choices.append([action("New clone", "new")])
        await self.say("\n".join(lines), choices)

    async def report(self):
        if not self.engine:
            return await self.status()
        output = io.BytesIO()
        output.write(b"Source message ID\tDetail\n")
        for old, detail in self.engine.j.db.execute("SELECT old,detail FROM notes ORDER BY old,detail"):
            output.write(f"{old}\t{detail}\n".encode())
        output.name = "clone-report.txt"
        output.seek(0)
        await self.bot.send_file(self.owner, output, caption="Clone report")

    async def work(self):
        e = self.engine
        e.stop = False
        self.notice = ""
        e.j.set("notice","")
        while not e.stop:
            try:
                await e.run()
                break
            except (errors.FloodWaitError, errors.SlowModeWaitError) as exc:
                self.notice = f"Telegram requested a wait of {exc.seconds} seconds."
                for _ in range(max(1,exc.seconds+1)):
                    if e.stop:
                        break
                    await asyncio.sleep(1)
                self.notice = ""
            except (ValueError, OSError, errors.RPCError) as exc:
                self.notice = str(exc)
                break
            except Exception as exc:
                self.notice = f"Worker paused ({type(exc).__name__}). Check the local worker terminal."
                import traceback
                traceback.print_exc()
                break
        e.j.set("notice",self.notice)
        self.task = None
        await self.status()

    async def prepare(self, dst):
        if dst:
            if dst.id == self.source.id:
                raise ValueError("Select a different destination group.")
            rights = dst.admin_rights
            if not dst.creator and not (rights and rights.pin_messages and (not self.source.forum or rights.manage_topics)):
                raise ValueError("The connected account needs destination administrator rights to pin posts and manage forum topics.")
            if self.source.forum and not dst.forum:
                raise ValueError("Enable Topics in the destination or choose Create a new group.")
        self.destination, self.step, self.ticket = dst, "confirm", secrets.token_hex(5)
        title = dst.title if dst else self.source.title + " (new private group)"
        await self.say(f"Source: {self.source.title} (ID {self.source.id})\nDestination: {title}" +
                       (f" (ID {dst.id})" if dst else "") +
                       "\n\nCopy the history visible now, then repair index links and pin the index. "
                       "The connected account will publish in the destination.",
                       [[action("Start clone", "go:"+self.ticket)], [action("Cancel setup", "cancel")]])

    async def begin(self):
        source = await self.user.get_entity(self.source)
        if source.noforwards:
            raise ValueError("This source has protected content.")
        latest = await self.user.get_messages(source, limit=1)
        if not latest:
            raise ValueError("The source has no visible message history.")
        dst = self.destination
        # Consume the confirmation before any group creation.
        self.ticket, self.step = None, None
        if not dst:
            result = await self.user(functions.channels.CreateChannelRequest(
                source.title, "Quiz group archive", megagroup=True, forum=bool(source.forum)))
            dst = next(x for x in result.chats if isinstance(x, types.Channel) and x.megagroup)
        self.open(source, dst)
        j = self.engine.j
        if j.get("high") is None:
            j.set("high", latest[0].id)
        if dst.username:
            j.set("root","https://t.me/"+dst.username)
        elif dst.forum:
            j.set("root",f"https://t.me/c/{dst.id}/1")
        else:
            # Use an existing destination invitation only when supplied by the operator.
            spec = getattr(self,"dest_spec","")
            u = urlsplit(spec if "://" in spec else "https://"+spec)
            if u.hostname in ("t.me","telegram.me") and (u.path.startswith("/+") or u.path.startswith("/joinchat/")):
                j.set("root","https://t.me"+u.path)
        u = urlsplit(self.source_spec if "://" in self.source_spec else "https://"+self.source_spec)
        if u.hostname in ("t.me","telegram.me") and (u.path.startswith("/+") or u.path.startswith("/joinchat/")):
            j.set("invite",u.path.rstrip("/"))
        self.engine.links.root = j.get("root",self.engine.links.root)
        self.engine.links.source_invite = j.get("invite")
        save(STATE/"selected.json", [source.id,dst.id])
        if j.get("phase") != "done" and not j.get("pending"):
            self.task = asyncio.create_task(self.work())
        await self.status()

    async def reconcile(self, args):
        if self.working() or not self.engine:
            raise ValueError("Pause the worker before reconciling a delivery.")
        j = self.engine.j
        pending = j.get("pending") or []
        if not args or len(args) != len(pending) or any(not a.isdecimal() for a in args):
            raise ValueError("Supply one destination message ID per pending source ID, or 0 if missing.")
        ids = list(map(int,args))
        present = [i for i in ids if i]
        if len(set(present)) != len(present):
            raise ValueError("Destination IDs must be distinct.")
        if present:
            messages = await self.user.get_messages(self.engine.dst, ids=present)
            if any(not m or isinstance(m,types.MessageEmpty) for m in messages):
                raise ValueError("One or more message IDs were not found in the destination.")
            for old, new in zip(pending,ids):
                if new and j.db.execute("SELECT 1 FROM sent WHERE new=?", (new,)).fetchone():
                    raise ValueError("That destination ID is already mapped.")
        # Atomically record the confirmed subset. The history cursor still precedes this delivery.
        with j.db:
            for item, new in zip(pending, ids):
                if new:
                    payload = item.get("edit")
                    j.db.execute("INSERT INTO sent(old,new,kind,edit,pin) VALUES(?,?,?,?,?)",
                                 (item["old"],new,item["kind"],json.dumps(payload) if payload else None,bool(item.get("pin"))))
            j.db.execute("DELETE FROM meta WHERE k='pending'")
        self.notice = ""
        j.set("notice","")
        await self.status()

    async def command(self, cmd):
        if self.login and cmd in ("/login", "login"):
            return await self.login.start()
        if self.login and cmd == "login:qr":
            return await self.login.start_qr()
        if self.login and cmd == "login:phone":
            return await self.login.phone_instructions()
        if self.login and cmd == "login:check":
            return await self.login.check_phone()
        if self.login and not self.user:
            return await self.login.prompt()
        if cmd in ("/start","/status","status"):
            return await self.status()
        if cmd in ("report","/report"):
            return await self.report()
        if cmd in ("pause", "/pause") and self.working():
            self.engine.stop = True
            return await self.say("Pause requested. The current Telegram request will finish first.")
        if self.working():
            return await self.say("A clone is running. Use Status to track it or Pause to stop after the current request.")
        if cmd in ("new","/clone"):
            self.step,self.ticket = "source", None
            return await self.say("Send the source group’s @username, a message link, or its numeric -100 ID.")
        if cmd == "cancel":
            self.step,self.ticket = None,None
            return await self.status()
        if cmd in ("resume","/resume") and self.engine:
            if self.engine.j.get("phase") != "done" and not self.engine.j.get("pending"):
                self.task = asyncio.create_task(self.work())
            return await self.status()
        if cmd.startswith("/resolve "):
            return await self.reconcile(cmd.split()[1:])
        if cmd == "/retry" and self.engine and (pending := self.engine.j.get("pending")):
            return await self.reconcile(["0"] * len(pending))
        if cmd.startswith("go:"):
            if self.step == "confirm" and cmd[3:] == self.ticket:
                return await self.begin()
            return await self.say("This confirmation expired. Use /clone to choose groups again.")
        if self.step == "source":
            src = await resolve_group(self.user, cmd)
            if src.noforwards:
                raise ValueError("This source has protected content.")
            self.source,self.source_spec,self.step = src,cmd,"destination"
            return await self.say(f"Source selected: {src.title}. Send a destination group link or create a new private group.",
                                  [[action("Create a new group", "create")],[action("Cancel setup","cancel")]])
        if self.step == "destination":
            self.dest_spec = "" if cmd == "create" else cmd
            return await self.prepare(None if cmd == "create" else await resolve_group(self.user,cmd))
        return await self.status()

    async def on_event(self, event):
        if not event.is_private or event.sender_id != self.owner:
            return
        if isinstance(event,events.CallbackQuery.Event):
            await event.answer()
            cmd = event.data.decode("utf-8")
        else:
            cmd = event.raw_text.strip()
        try:
            await self.command(cmd)
        except (ValueError, errors.RPCError, OSError) as exc:
            await self.say(str(exc) or type(exc).__name__)


def runtime_config():
    if "CLONE_BOT_TOKEN" in os.environ:
        return {"api_id":int(os.environ["CLONE_API_ID"]), "api_hash":os.environ["CLONE_API_HASH"],
                "token":os.environ["CLONE_BOT_TOKEN"], "owner":int(os.environ["CLONE_OWNER_ID"])}
    return json.loads((STATE/"config.json").read_text())


async def run():
    config = runtime_config()
    bot = client("controller", config, sequential_updates=True)
    user = None
    ui = None
    try:
        await bot.connect()
        if not await bot.is_user_authorized() and config.get("token"):
            await bot.sign_in(bot_token=config["token"])
        identity = await bot.get_me()
        if not identity or not identity.bot or (config.get("token") and str(identity.id) != config["token"].split(":")[0]):
            raise RuntimeError("The controller session does not match the configured bot.")
        owner = config.get("owner")
        if (STATE/"account.session").exists():
            user = client("account",config,flood_sleep_threshold=0)
            await user.connect()
            who = await user.get_me()
            if who and not who.bot and (owner is None or who.id == owner):
                owner = who.id
            else:
                await user.disconnect()
                user = None
        if not owner:
            raise ValueError("Set CLONE_OWNER_ID for hosted login or run the local setup.")
        ui = Console(user,bot,owner)

        async def restore_job():
            if ui.user:
                try:
                    await ui.restore()
                except (ValueError, errors.RPCError) as exc:
                    print(f"Previous job is unavailable ({type(exc).__name__}). Its journal is preserved.", flush=True)

        async def promote(candidate):
            nonlocal user
            session = candidate.session
            dc, address, port, key = session.dc_id, session.server_address, session.port, session.auth_key
            await candidate.disconnect()
            disk = SQLiteSession(str(STATE/"account"))
            try:
                disk.set_dc(dc, address, port)
                disk.auth_key = key
                disk.save()
            finally:
                disk.close()
            user = client("account", config, flood_sleep_threshold=0)
            await user.connect()
            me = await user.get_me()
            if not me or me.bot or me.id != owner:
                await user.disconnect()
                user = None
                raise RuntimeError("Owner session verification failed.")
            ui.user = user
            print("Verified owner session connected.", flush=True)
            await restore_job()

        async def attach_phone():
            ready = STATE / "phone-ready.session"
            if not ready.is_file():
                return False
            account = TelegramClient(str(ready), config["api_id"], config["api_hash"])
            try:
                await account.connect()
                who = await account.get_me()
                if not who or who.bot or who.id != owner:
                    ready.unlink(missing_ok=True)
                    raise ValueError("This login has expired or belongs to a different account. Run phone login again.")
                await promote(account)
            finally:
                await account.disconnect()
            ready.unlink(missing_ok=True)
            return True

        ui.login = OwnerLogin(ui, lambda: TelegramClient(MemorySession(),config["api_id"],config["api_hash"],
                              device_model="Quiz Group Cloner",app_version="1.0"), promote,
                              lambda candidate: complete_two_step(candidate, owner, STATE, ui.say), attach_phone=attach_phone)
        await restore_job()
        bot.add_event_handler(ui.on_event, events.NewMessage(incoming=True))
        bot.add_event_handler(ui.on_event, events.CallbackQuery())
        await bot(functions.bots.SetBotCommandsRequest(types.BotCommandScopeDefault(), "", [
            types.BotCommand("start","Open the control panel"),types.BotCommand("login","Connect your Telegram account"),
            types.BotCommand("clone","Start a group clone"),types.BotCommand("status","Show copy progress")]))
        print(f"Ready. Open @{identity.username} and send /login. Owner session: " +
              ("connected" if ui.user else "awaiting device approval"), flush=True)
        await bot.run_until_disconnected()
    finally:
        if ui and ui.login:
            await ui.login.close()
        await bot.disconnect()
        if user:
            await user.disconnect()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Telegram quiz group cloner")
    parser.add_argument("command", choices=["setup","run","login-phone"], nargs="?", default="run")
    args = parser.parse_args()
    os.umask(0o077)
    STATE.mkdir(parents=True,exist_ok=True)
    lock_name = "phone-login.lock" if args.command == "login-phone" else "worker.lock"
    with (STATE/lock_name).open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run({"setup": setup, "run": run, "login-phone": phone_login}[args.command]())
