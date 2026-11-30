import asyncio
from contextlib import suppress
import io

from telethon import Button, errors


def qr_image(uri):
    import qrcode
    image = io.BytesIO()
    qrcode.make(uri).save(image, format="PNG")
    image.name = "connect-device.png"
    image.seek(0)
    return image


class OwnerLogin:
    def __init__(self, ui, make_candidate, promote, two_step=None, attach_phone=None):
        self.ui = ui
        self.make_candidate = make_candidate
        self.promote = promote
        self.two_step = two_step
        self.attach_phone = attach_phone
        self.task = None

    async def prompt(self):
        await self.ui.say("Connect your Telegram account to read group history and publish copies.",
                          [[Button.inline("Connect my account", b"login")]])

    async def start(self):
        if self.ui.user:
            who = await self.ui.user.get_me()
            if who and who.id == self.ui.owner and not who.bot:
                return await self.ui.say("Your Telegram account is connected.", [[Button.inline("New clone", b"new")]])
            await self.ui.user.disconnect()
            self.ui.user = None
        await self.ui.say("Choose how to connect your Telegram account.", [
            [Button.inline("Phone and code · private terminal", b"login:phone")],
            [Button.inline("Scan QR with Telegram", b"login:qr")]])

    async def phone_instructions(self):
        if self.ui.user:
            return await self.start()
        await self.close()
        await self.ui.say(
            "Open a private interactive terminal on this bot’s host and run the following command. "
            "Enter your number and Telegram code there, then choose Check login here.\n\n"
            "CLONE_STATE_DIR=/home/container/quiz_cloner/state python3 /home/container/quiz_cloner/app.py login-phone",
            [[Button.inline("Check login", b"login:check")], [Button.inline("Use QR instead", b"login:qr")]])

    async def check_phone(self):
        if self.ui.user:
            return await self.start()
        await self.close()
        if self.attach_phone and await self.attach_phone():
            return await self.start()
        await self.ui.say("Waiting for private terminal sign-in.", [[Button.inline("Check login", b"login:check")]])

    async def start_qr(self):
        if self.ui.user:
            return await self.start()
        if self.task and not self.task.done():
            return await self.ui.say("A device approval is already open. Scan the QR shown above, or use /login again after it expires.")
        self.task = asyncio.create_task(self._pair())

    async def _pair(self):
        candidate = self.make_candidate()
        wait = sent = None
        try:
            await candidate.connect()
            qr = await candidate.qr_login()
            wait = asyncio.create_task(qr.wait())
            await asyncio.sleep(0)  # Register the update handler before the code can be scanned.
            sent = await self.ui.bot.send_file(
                self.ui.owner, qr_image(qr.url), force_document=False,
                caption="Connect your account to Quiz Group Cloner. Display this QR on a second screen. On your phone, open "
                        "Telegram → Settings → Devices → Link Desktop Device. Scan this QR and approve the session.")
            try:
                who = await wait
            except errors.SessionPasswordNeededError:
                if not self.two_step:
                    raise
                who = await self.two_step(candidate)
            if not who or who.bot or who.id != self.ui.owner:
                await candidate.log_out()
                await self.ui.say("That account does not match the configured owner. Use /login with the owner account.")
                return
            await self.promote(candidate)
            await self.ui.say("Your Telegram account is connected. Choose New clone to select the source group.",
                              [[Button.inline("New clone", b"new")]])
        except asyncio.TimeoutError:
            await self.ui.say("This login request has expired.", [[Button.inline("Get a new QR", b"login:qr")]])
        except errors.SessionPasswordNeededError:
            await self.ui.say("Your account requires Telegram’s two-step password. Complete the local terminal sign-in "
                              "described in the setup guide, then restart the hosted worker with your owner session.")
        except (errors.RPCError, OSError, RuntimeError, ValueError) as exc:
            print(f"Owner device approval failed: {type(exc).__name__}", flush=True)
            await self.ui.say(f"Telegram could not complete device approval ({type(exc).__name__}). Use /login to try again.")
        finally:
            if wait:
                if not wait.done():
                    wait.cancel()
                await asyncio.gather(wait, return_exceptions=True)
            await candidate.disconnect()
            if sent:
                with suppress(errors.RPCError, OSError):
                    await sent.delete()

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
