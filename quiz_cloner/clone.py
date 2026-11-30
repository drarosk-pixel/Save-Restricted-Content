import json
from urllib.parse import urlsplit

from telethon import errors, functions, helpers, types, utils

from links import Links, link_targets, pack, rewrite, unpack

M = functions.messages


def thread_of(msg):
    header = msg.reply_to
    if header and getattr(header, "forum_topic", False):
        return header.reply_to_top_id or header.reply_to_msg_id or 1
    return 1


async def resolve_group(client, spec):
    value = spec.strip()
    normalized = value if "://" in value else "https://" + value
    url = urlsplit(normalized)
    if url.hostname in ("t.me", "telegram.me"):
        parts = url.path.strip("/").split("/")
        if parts[:1] == ["c"] and len(parts) >= 2 and parts[1].isdigit():
            value = "-100" + parts[1]
        elif parts[0].startswith("+") or parts[0] == "joinchat":
            result = await client(M.CheckChatInviteRequest(parts[-1].lstrip("+")))
            if not isinstance(result, types.ChatInviteAlready):
                raise ValueError("Open and join this group with the connected account first.")
            value = result.chat
        else:
            value = parts[0]
    if isinstance(value, str) and value.lstrip("-").isdigit():
        ident = int(value)
        try:
            entity = await client.get_entity(ident)
        except ValueError:
            async for dialog in client.iter_dialogs():
                if dialog.id == ident:
                    entity = dialog.entity
                    break
            else:
                raise ValueError("The connected account cannot find that group.")
    else:
        entity = await client.get_entity(value)
    if not isinstance(entity, types.Channel) or not entity.megagroup:
        raise ValueError("Select a Telegram supergroup, including groups with forum topics.")
    return entity


def response_ids(result, random_ids, destination=None, topic=False):
    if isinstance(result, types.UpdateShortSentMessage) and len(random_ids) == 1:
        return [result.id]
    updates = getattr(result, "updates", [])
    mapped = {u.random_id:u.id for u in updates if isinstance(u, types.UpdateMessageID)}
    if all(r in mapped for r in random_ids):
        return [mapped[r] for r in random_ids]
    if topic and len(random_ids) == 1:
        created = [u.message.id for u in updates if isinstance(u, types.UpdateNewChannelMessage)
                   and getattr(u.message.peer_id, "channel_id", None) == destination
                   and isinstance(u.message.action, types.MessageActionTopicCreate)]
        if len(created) == 1:
            return created
    raise ValueError("Telegram did not confirm every destination ID. Check the pending delivery.")


async def album_batches(history):
    album = []
    async for msg in history:
        if album and msg.grouped_id != album[0].grouped_id:
            yield album
            album = []
        if msg.grouped_id:
            album.append(msg)
        else:
            yield [msg]
    if album:
        yield album


def content(msg, links):
    text = msg.message or ""
    entities = list(msg.entities or [])
    _, _, internal, _ = rewrite(text, entities, links)
    buttons = [b for row in getattr(msg.reply_markup, "rows", []) for b in row.buttons]
    url_buttons = [b for b in buttons if isinstance(getattr(b, "type", None), types.InlineButtonTypeUrl)]
    button_link = any(links.translate(b.type.url)[1] for b in url_buttons)
    notes = []
    if internal or button_link:
        for button in url_buttons:
            text += "\n" if text else ""
            start = len(helpers.add_surrogate(text))
            text += button.text
            entities.append(types.MessageEntityTextUrl(start, len(helpers.add_surrogate(button.text)), button.type.url))
        if url_buttons:
            notes.append("URL buttons reproduced as clickable text.")
        if len(url_buttons) != len(buttons):
            notes.append("Interactive bot buttons cannot be recreated by the posting account.")
        return {"text":text, "entities":pack(entities), "webpage":isinstance(msg.media, types.MessageMediaWebPage)}, notes
    return None, notes


def editable(msg):
    return not msg.media or isinstance(msg.media, (types.MessageMediaWebPage, types.MessageMediaPhoto, types.MessageMediaDocument))


class Clone:
    def __init__(self, client, source, dest, journal):
        self.client, self.src, self.dst, self.j = client, source, dest, journal
        names = [source.username, *(n.username for n in source.usernames or [])]
        self.links = Links(source.id, names, dest.id, journal.mapped, journal.get("root"), journal.get("invite"))
        self.stop = False

    def check(self):
        if self.stop:
            raise InterruptedError("Paused at your request.")

    async def input_entities(self, items):
        items = unpack(items)
        for i, ent in enumerate(items):
            if isinstance(ent, types.MessageEntityMentionName):
                user = await self.client.get_input_entity(ent.user_id)
                items[i] = types.InputMessageEntityMentionName(ent.offset, ent.length, utils.get_input_user(user))
        return items

    async def send(self, request, items):
        self.check()
        self.j.set("pending", items)
        try:
            result = await self.client(request)
        except errors.RPCError as exc:
            # Server rejection is definite, except for duplicate random IDs and server-side faults.
            if 0 < exc.code < 500 and not isinstance(exc, errors.RandomIdDuplicateError):
                self.j.set("pending", None)
            raise
        self.j.complete(response_ids(result, [self.j.random_id(item["old"]) for item in items], self.dst.id, items[0]["kind"] == "topic"))

    async def ensure_topic(self, old, action=None):
        if not self.src.forum:
            return None
        if new := self.j.mapped(old):
            return new
        response = await self.client(M.GetForumTopicsByIDRequest(self.src, [old]))
        topic = next((t for t in response.topics if isinstance(t, types.ForumTopic)), None)
        if not topic and not action and old != 1:
            raise ValueError(f"Topic {old} is unavailable. Check source group access.")
        title = topic.title if topic else (action.title if action else "General")
        settings = {"title":title, "closed":bool(getattr(topic, "closed", False)),
                    "pinned":bool(getattr(topic, "pinned", False)), "hidden":bool(getattr(topic, "hidden", False))}
        self.j.topic(old, settings)
        item = {"kind":"topic","old":old}
        if old == 1:
            self.j.set("pending", [item])
            self.j.complete([1])
            return 1
        icon = topic or action
        request = M.CreateForumTopicRequest(self.dst, title, icon_color=icon.icon_color,
                                            icon_emoji_id=icon.icon_emoji_id, random_id=self.j.random_id(old))
        try:
            await self.send(request, [item])
        except (errors.PremiumAccountRequiredError, errors.EmojiInvalidError):
            if not request.icon_emoji_id:
                raise
            request.icon_emoji_id = None
            await self.send(request, [item])
            self.j.note(old, "Topic created with the standard icon; Telegram declined the custom emoji.")
        return self.j.mapped(old)

    async def publish(self, batch):
        batch = [m for m in batch if self.j.mapped(m.id) is None]
        if not batch:
            return
        first = batch[0]
        if first.action:
            if isinstance(first.action, types.MessageActionTopicCreate):
                await self.ensure_topic(first.id, first.action)
            else:
                self.j.note(first.id, "Telegram service event (not a transferable post).")
            return
        if any(m.noforwards or m.ttl_period or getattr(m.media, "ttl_seconds", None) for m in batch):
            for m in batch:
                self.j.note(m.id, "Protected or expiring post / album; skipped.")
            return
        topic = await self.ensure_topic(thread_of(first))
        items = []
        for m in batch:
            payload, notes = content(m, self.links)
            for note in notes:
                self.j.note(m.id, note)
            if payload and not editable(m):
                self.j.note(m.id, "Native media forwarded; its embedded links cannot be edited.")
                payload = None
            if isinstance(m.media, types.MessageMediaPoll):
                poll = m.media.poll
                fields = [poll.question, *(a.text for a in poll.answers)]
                entities = getattr(m.media.results, "solution_entities", None) or []
                if any(rewrite(x.text, x.entities, self.links)[2] for x in fields) or rewrite(
                        getattr(m.media.results, "solution", "") or "", entities, self.links)[2]:
                    self.j.note(m.id, "Native poll contains a source link inside its question, choices or explanation.")
            items.append({"old":m.id, "kind":"post", "edit":payload, "pin":bool(m.pinned)})
        if any(item["edit"] for item in items):
            header = first.reply_to
            parent = getattr(header, "reply_to_msg_id", None)
            parent = self.j.mapped(parent) if parent and not getattr(header,"reply_to_peer_id",None) else None
            thread = topic if topic and topic != 1 else None
            reply = types.InputReplyToMessage(parent or thread, top_msg_id=thread if parent and thread != parent else None) if parent or thread else None
            media = []
            for msg, item in zip(batch, items):
                original = item["edit"] or {"text":msg.message or "", "entities":pack(msg.entities or [])}
                entities = await self.input_entities(original["entities"])
                rid = self.j.random_id(msg.id)
                if not msg.media or isinstance(msg.media, types.MessageMediaWebPage):
                    request = M.SendMessageRequest(self.dst, original["text"], entities=entities, random_id=rid,
                                                   no_webpage=not bool(msg.media), reply_to=reply)
                else:
                    inp = utils.get_input_media(msg.media)
                    if len(batch) == 1:
                        request = M.SendMediaRequest(self.dst, inp, original["text"], entities=entities, random_id=rid, reply_to=reply)
                    else:
                        media.append(types.InputSingleMedia(inp, original["text"], random_id=rid, entities=entities))
            if len(batch) > 1:
                if len(media) != len(batch):
                    raise ValueError("Unexpected media album format. Posting is paused.")
                request = M.SendMultiMediaRequest(self.dst, media, reply_to=reply)
        else:
            in_batch = {m.id for m in batch}
            for m in batch:
                reply = getattr(m.reply_to, "reply_to_msg_id", None)
                if reply and reply != thread_of(m) and reply not in in_batch:
                    self.j.note(m.id, "Native forward; the original message reply may not carry across batches.")
            request = M.ForwardMessagesRequest(self.src, [m.id for m in batch], self.dst, top_msg_id=topic if topic != 1 else None,
                                               random_id=[self.j.random_id(m.id) for m in batch])
        try:
            await self.send(request, items)
        except (errors.ChatForwardsRestrictedError, errors.BroadcastPublicVotersForbiddenError, errors.MessageIdInvalidError,
                errors.QuizAnswerMissingError, errors.MediaEmptyError, errors.SlowModeMultiMsgsDisabledError) as exc:
            if len(batch) > 1 and not first.grouped_id:
                for msg in batch:
                    await self.publish([msg])
                return
            for msg in batch:
                self.j.note(msg.id, f"Telegram rejected this post ({type(exc).__name__}).")

    async def deliveries(self, history):
        pack = []
        async for batch in album_batches(history):
            m = batch[0]
            single = (len(batch) == 1 and not m.grouped_id and not m.action and not m.noforwards and not m.ttl_period
                      and not getattr(m.media, "ttl_seconds", None) and not content(m, self.links)[0])
            if pack and (not single or thread_of(pack[0]) != thread_of(m) or len(pack) == 50):
                yield pack
                pack = []
            if single:
                pack.append(m)
            else:
                yield batch
        if pack:
            yield pack

    async def repair_links(self, final):
        if not self.dst.forum and not self.j.get("root"):
            row = self.j.db.execute("SELECT new FROM sent WHERE kind='post' ORDER BY old LIMIT 1").fetchone()
            if row:
                self.links.root = f"{self.links.base}/{row[0]}"
        for row in self.j.db.execute("SELECT old,new,edit FROM sent WHERE edit IS NOT NULL ORDER BY old"):
            self.check()
            payload = json.loads(row["edit"])
            text, ents, _, missing = rewrite(payload["text"], unpack(payload["entities"]), self.links)
            if missing and not final:
                continue
            if missing:
                self.j.note(row["old"], "Unresolved link targets: " + ", ".join(sorted(missing)))
            result = "partial" if missing else "verified"
            try:
                await self.client(M.EditMessageRequest(self.dst, row["new"], message=text, entities=await self.input_entities(pack(ents)),
                                                       no_webpage=not payload.get("webpage", False)))
            except errors.MessageNotModifiedError:
                pass
            except (errors.MessageTooLongError, errors.MediaCaptionTooLongError):
                result = "failed"
                self.j.note(row["old"], "Rewritten links exceed Telegram’s text limit; inspect the original links in this post.")
            except errors.MessageEditTimeExpiredError:
                result = "failed"
                self.j.note(row["old"], "Telegram's editing window expired; inspect the index links.")
            if result != "failed":
                posted = await self.client.get_messages(self.dst, ids=row["new"])
                if (not posted or getattr(posted, "message", None) != text
                        or link_targets(text, posted.entities) != link_targets(text, ents)):
                    self.j.note(row["old"], "Telegram read-back did not match the expected index text and links.")
                    result = "failed"
            with self.j.db:
                self.j.db.execute("INSERT OR REPLACE INTO indexes VALUES(?,?)", (row["old"], result))
                self.j.db.execute("UPDATE sent SET edit=NULL WHERE old=?", (row["old"],))

    async def remaining_topics(self):
        if not self.src.forum:
            return
        offset = (None,0,0)
        while True:
            self.check()
            page = await self.client(M.GetForumTopicsRequest(self.src, *offset, limit=100))
            visible = [t for t in page.topics if isinstance(t, types.ForumTopic)]
            for t in visible:
                if t.id <= self.j.get("high") and not self.j.mapped(t.id):
                    await self.ensure_topic(t.id)
            if not visible:
                break
            last = visible[-1]
            dates = {m.id: m.date for m in page.messages}
            cursor = (last.date if page.order_by_create_date else dates.get(last.top_message,last.date),last.top_message,last.id)
            if cursor == offset:
                break
            offset = cursor

    async def finish(self):
        await self.remaining_topics()
        await self.repair_links(final=True)
        for row in self.j.db.execute("SELECT old,new,pin FROM sent WHERE pin AND NOT finished ORDER BY old"):
            self.check()
            if row["pin"]:
                await self.client(M.UpdatePinnedMessageRequest(self.dst, row["new"], silent=True))
            with self.j.db:
                self.j.db.execute("UPDATE sent SET finished=1 WHERE old=?", (row["old"],))
        for old, raw in self.j.db.execute("SELECT old,settings FROM topics ORDER BY old"):
            self.check()
            flags = json.loads(raw)
            topic = self.j.mapped(old)
            if topic is None:
                continue
            if old == 1 or flags["closed"]:
                try:
                    await self.client(M.EditForumTopicRequest(self.dst, topic, title=flags["title"] if old == 1 else None,
                                      closed=flags["closed"], hidden=True if old == 1 and flags["hidden"] else None))
                except errors.RPCError as exc:
                    if getattr(exc, "message", "") not in ("TOPIC_NOT_MODIFIED", "CHAT_NOT_MODIFIED", "MESSAGE_NOT_MODIFIED"):
                        raise
            if flags["pinned"]:
                try:
                    await self.client(M.UpdatePinnedForumTopicRequest(self.dst, topic, pinned=True))
                except errors.RPCError as exc:
                    if getattr(exc, "message", "") not in ("TOPIC_NOT_MODIFIED", "CHAT_NOT_MODIFIED", "MESSAGE_NOT_MODIFIED"):
                        raise

    async def run(self):
        if self.src.noforwards:
            raise ValueError("The source group has protected content.")
        if self.j.get("pending"):
            raise ValueError("Check the pending delivery in the destination before resuming.")
        if self.j.get("phase") == "done":
            return
        if not self.j.get("phase"):
            self.j.set("phase", "history")
        if self.j.get("phase") == "history":
            if self.src.forum:
                await self.ensure_topic(1)
            history = self.client.iter_messages(self.src, reverse=True, min_id=self.j.get("cursor", 0),
                                                max_id=self.j.get("high") + 1)
            last_repair = self.j.get("cursor", 0)
            async for batch in self.deliveries(history):
                self.check()
                await self.publish(batch)
                self.j.set("cursor", batch[-1].id)
                if batch[-1].id - last_repair >= 500:
                    await self.repair_links(final=False)
                    last_repair = batch[-1].id
            self.j.set("phase", "indexes and pins")
        await self.finish()
        self.j.set("phase", "done")
