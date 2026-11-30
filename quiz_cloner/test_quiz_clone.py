import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telethon import functions, helpers, types
from clone import Clone
from journal import Journal
from links import link_targets
from login_flow import OwnerLogin

M = functions.messages
T = types
SRC, DST = 1234567890, 9876543210


def message(id, **fields):
    return T.Message(id=id, peer_id=T.PeerChannel(SRC), **fields)


def source_messages():
    text = "📝 Paper Index · Grand Test 1 · Start · End"
    def link(label, url):
        start = len(helpers.add_surrogate(text[:text.index(label)]))
        return T.MessageEntityTextUrl(start, len(label), url)
    index = message(20, message=text, pinned=True, entities=[
        link("Grand Test 1", f"https://t.me/c/{SRC}/10/31"),
        link("Start", "https://t.me/exam/31?thread=10"),
        link("End", f"tg://privatepost?channel={SRC}&post=99")])
    def quiz(id):
        options = [T.PollAnswer(T.TextWithEntities(label, []), option)
                   for label, option in [("Yes", b"Y"), ("No", b"N")]]
        poll = T.Poll(id, T.TextWithEntities("Question?", []), options, hash=0, quiz=True)
        return message(id, message="", media=T.MessageMediaPoll(poll, T.PollResults(total_voters=140)))
    topic = message(10, action=T.MessageActionTopicCreate("Grand Tests", 7322096))
    for msg in (index, first := quiz(31), last := quiz(99)):
        msg.reply_to = T.MessageReplyHeader(forum_topic=True, reply_to_msg_id=10)
    return [topic, index, first, last]


class Telegram:
    def __init__(self):
        self.messages = source_messages()
        self.forwarded, self.pins, self.posted = [], [], {}
        self.ids = iter([8, 15, 61, 103])

    def iter_messages(self, source, reverse, min_id, max_id):
        assert reverse
        async def history():
            for m in self.messages:
                if min_id < m.id < max_id:
                    yield m
        return history()

    async def __call__(self, req):
        if isinstance(req, (M.GetForumTopicsByIDRequest, M.GetForumTopicsRequest)):
            return SimpleNamespace(topics=[])
        if isinstance(req, M.EditForumTopicRequest):
            return
        if isinstance(req, M.UpdatePinnedMessageRequest):
            self.pins.append(req.id)
            return
        if isinstance(req, M.EditMessageRequest):
            self.posted[req.id] = message(req.id, message=req.message, entities=req.entities)
            return
        if isinstance(req, M.ForwardMessagesRequest):
            assert req.top_msg_id == 8
            self.forwarded += req.id
            ids = req.random_id
        elif isinstance(req, (M.CreateForumTopicRequest, M.SendMessageRequest)):
            ids = [req.random_id]
        else:
            raise AssertionError(type(req))
        return SimpleNamespace(updates=[T.UpdateMessageID(next(self.ids), rid) for rid in ids])

    async def get_messages(self, dst, ids):
        return self.posted[ids]


class QuizCloneTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Telegram()
        self.source = SimpleNamespace(id=SRC, username="exam", usernames=[], forum=True, noforwards=False)
        self.dest = SimpleNamespace(id=DST, forum=True)
        self.j = Journal(":memory:")
        self.addCleanup(self.j.db.close)
        self.j.set("high", 99)
        self.engine = Clone(self.client, self.source, self.dest, self.j)

    async def test_forward_quizzes_and_repair_pinned_index_in_order(self):
        await self.engine.run()
        self.assertEqual(self.client.forwarded, [31, 99])
        self.assertEqual(self.client.pins, [15])
        index = self.client.posted[15]
        self.assertEqual([target for _, _, target in link_targets(index.message, index.entities)],
                         [f"https://t.me/c/{DST}/8/61", f"https://t.me/c/{DST}/61?thread=8",
                          f"https://t.me/c/{DST}/103"])
        self.assertEqual(self.j.db.execute("SELECT result FROM indexes").fetchone()[0], "verified")
        await self.engine.run()
        self.assertEqual(self.client.forwarded, [31, 99])

    async def test_missing_target_reported(self):
        self.j.set("high", 31)
        await self.engine.run()
        self.assertEqual(self.j.db.execute("SELECT result FROM indexes").fetchone()[0], "partial")
        self.assertTrue(any("99" in row[0] for row in self.j.db.execute("SELECT detail FROM notes")))

    async def test_protected_source(self):
        self.source.noforwards = True
        with self.assertRaisesRegex(ValueError, "protected"):
            await self.engine.run()
        self.assertEqual(self.client.forwarded, [])

    async def test_phone_flow_accepts_only_terminal_completion(self):
        ui = SimpleNamespace(user=None, say=AsyncMock(), owner=1)
        async def attach():
            ui.user = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(id=1, bot=False)))
            return True
        login = OwnerLogin(ui, None, None, attach_phone=attach)
        await login.start()
        self.assertIn("Choose", ui.say.await_args.args[0])
        await login.phone_instructions()
        self.assertIn("interactive terminal", ui.say.await_args.args[0])
        await login.check_phone()
        self.assertIn("connected", ui.say.await_args.args[0])
