"""Translate source chat links using Telegram's actual message IDs and UTF-16 entity offsets."""
import base64
from copy import copy
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from telethon import helpers, types
from telethon.extensions import BinaryReader


def pack(entities):
    return [base64.b64encode(bytes(e)).decode("ascii") for e in entities]


def unpack(items):
    return [BinaryReader(base64.b64decode(item)).tgread_object() for item in items]


class Links:
    def __init__(self, source, names, destination, lookup, root=None, source_invite=None):
        self.source = str(source)
        self.names = {name.lower() for name in names if name}
        self.base = f"https://t.me/c/{destination}"
        self.lookup = lookup
        self.root = root or f"{self.base}/1"
        self.source_invite = source_invite

    def translate(self, url):
        """Return (URL, is internal, unresolved details). Never invent a destination ID."""
        value = url if "://" in url else "https://" + url
        try:
            parsed = urlsplit(value)
            host = (parsed.hostname or "").lower()
            pairs = parse_qsl(parsed.query, keep_blank_values=True)
        except ValueError:
            return url, False, []
        query = dict(pairs)
        path = parsed.path.strip("/").split("/")
        if parsed.scheme == "tg":
            if host == "privatepost" and query.get("channel") == self.source:
                post = query.get("post")
            elif host == "resolve" and query.get("domain", "").lower() in self.names:
                post = query.get("post")
            elif host == "openmessage" and query.get("chat_id") in (self.source, "-100" + self.source):
                post = query.get("message_id")
            else:
                return url, False, []
            ids = [post] if post else []
            pairs = [(k,v) for k,v in pairs if k not in ("channel","domain","post","message_id","chat_id")]
        elif parsed.scheme in ("https", "http") and host in ("t.me", "telegram.me", "www.t.me", "telegram.dog"):
            if self.source_invite and parsed.path.rstrip("/") == self.source_invite:
                return self.root, True, []
            if path[:1] == ["s"]:
                path = path[1:]
            if path[:2] == ["c", self.source]:
                ids = path[2:]
            elif path and path[0].lower() in self.names:
                ids = path[1:]
            else:
                return url, False, []
        else:
            return url, False, []
        if len(ids) > 2 or any(not re.fullmatch(r"[1-9][0-9]{0,9}", s) for s in ids):
            return url, True, ["unsupported link path"]
        if any(k == "comment" for k, _ in pairs):
            return url, True, ["linked discussion comment"]
        missing = []
        def mapped(item):
            new = self.lookup(int(item))
            if new is None:
                missing.append(item)
                return item
            return str(new)
        mapped_ids = [mapped(s) for s in ids]
        params = []
        for key, val in pairs:
            if key in ("thread", "topic"):
                if not re.fullmatch(r"[1-9][0-9]{0,9}",val):
                    return url, True, ["invalid topic ID"]
                val = mapped(val)
            params.append((key, val))
        if missing:
            return url, True, missing
        out = self.base + "/" + "/".join(mapped_ids) if ids else self.root
        return out + ("?" + urlencode(params) if params else "") + ("#" + parsed.fragment if parsed.fragment else ""), True, []


def rewrite(text, entities, links):
    text16 = helpers.add_surrogate(text)
    edits = {}
    entities = [copy(e) for e in entities]
    internal, missing = False, set()
    for e in entities:
        if isinstance(e, types.MessageEntityTextUrl):
            e.url, matched, problems = links.translate(e.url)
        elif isinstance(e, types.MessageEntityUrl):
            end = e.offset + e.length
            old = helpers.del_surrogate(text16[e.offset:end])
            new, matched, problems = links.translate(old)
            if new != old:
                edits[(e.offset, end)] = helpers.add_surrogate(new)
        else:
            continue
        internal |= matched
        missing.update(problems)
    ordered = sorted(edits.items())
    def offset(pos):
        delta = 0
        for (start, end), value in ordered:
            if pos >= end:
                delta += len(value) - (end - start)
            elif pos > start:
                return start + delta + min(pos-start, len(value))
            else:
                break
        return pos + delta
    for e in entities:
        end = offset(e.offset + e.length)
        e.offset = offset(e.offset)
        e.length = end - e.offset
    for (start, end), value in reversed(ordered):
        text16 = text16[:start] + value + text16[end:]
    return helpers.del_surrogate(text16), entities, internal, missing


def link_targets(text, entities):
    """Read clickable targets with Telegram's UTF-16 offsets for server-side verification."""
    utf16 = helpers.add_surrogate(text)
    targets = []
    for entity in entities or ():
        if isinstance(entity, types.MessageEntityTextUrl):
            url = entity.url
        elif isinstance(entity, types.MessageEntityUrl):
            url = helpers.del_surrogate(utf16[entity.offset:entity.offset + entity.length])
        else:
            continue
        targets.append((entity.offset, entity.length, url))
    return sorted(targets)
