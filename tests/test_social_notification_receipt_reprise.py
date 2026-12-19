"""Offline contract tests on the exact caller bodies and SQLite schema."""
import ast
from contextlib import closing
import logging
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace as NS
import unittest

from services import social_providers

ROOT = Path(__file__).resolve().parents[1]
URL = "https://www.youtube.com/watch?v=fixture1234"
PROFILE = "https://www.youtube.com/@fixture"
ITEM = "fixture1234"


class HTTPException(Exception):
    pass


def load_methods():
    source = ROOT / "cogs/notifications.py"
    tree = ast.parse(source.read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Notifications")
    names = {"_send_social_event", "_check_subscription", "handle_provider_webhook",
             "_update_surface_state", "_surface_state", "_update_last_item", "_touch_surface"}
    methods = [n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name in names]
    assert len(methods) == len(names)

    async def extract(url):
        return {"id": ITEM} if url.endswith("/videos") else None

    env = dict(discord=NS(HTTPException=HTTPException, AllowedMentions=lambda **k: k),
               SocialNotificationPanel=lambda **k: k, logger=logging.getLogger("test.social"),
               time=time, social_providers=social_providers, _extract_latest=extract,
               _item_url=lambda *a: URL, _id_de_publication=str)
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), "exec"), env)
    return type("NotificationsHarness", (), {name: env[name] for name in names})


def schema():
    tree = ast.parse((ROOT / "database/db.py").read_text())
    node = next(n for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "SCHEMA" for t in n.targets))
    ddl = ast.literal_eval(node.value)
    start = ddl.index("CREATE TABLE IF NOT EXISTS social_notifications (")
    end = ddl.index("-- Déduplication des webhooks", start) if "-- Déduplication des webhooks" in ddl else len(ddl)
    return ddl[start:end]


class SocialTests(unittest.IsolatedAsyncioTestCase):
    async def test_replays_after_receipt(self):
        cls = load_methods()
        payload = {"event": "CONTENTS.ADDED", "data": {"content": {
            "id": ITEM, "platform": "youtube", "url": URL, "title": "Fictif",
            "creator_name": "fixture", "profile_url": PROFILE, "content_type": "video"}}}
        event, = social_providers.parse_phyllo_webhook(payload)
        for first in ("poll", "webhook"):
            for failure in ("none", "card", "ping"):
                with self.subTest(first=first, failure=failure), closing(sqlite3.connect(":memory:")) as db:
                    db.row_factory = sqlite3.Row
                    db.executescript(schema())
                    db.execute("INSERT INTO social_notifications "
                               "(id,guild_id,source_url,platform,discord_channel_id,role_id,created_at,last_item_id) "
                               "VALUES (25,1,?,'YouTube',7,8,0,'old')", (PROFILE,))
                    db.execute("INSERT INTO social_notification_state "
                               "(subscription_id,surface,last_item_id) VALUES (25,'videos','old')")
                    db.commit()
                    calls = []
                    role = NS(mention="<@&8>")

                    async def send(**kwargs):
                        part = "card" if "view" in kwargs else "ping"
                        calls.append(part)
                        if part == "ping":
                            self.assertEqual(kwargs["allowed_mentions"], dict(
                                roles=[role], everyone=False, users=False, replied_user=False))
                        if part == failure and calls.count(part) == 1:
                            raise HTTPException("synthetic")

                    async def execute(sql, params):
                        db.execute(sql, params)
                        db.commit()

                    async def fetchone(sql, params=()):
                        return db.execute(sql, params).fetchone()

                    async def fetchall(sql):
                        return db.execute(sql).fetchall()

                    async def item_event(*args, **kwargs):
                        return event

                    channel = NS(send=send)
                    guild = NS(get_channel=lambda _: channel, get_role=lambda _: role)
                    cog = cls()
                    cog.bot = NS(get_guild=lambda _: guild, db=NS(
                        execute=execute, fetchone=fetchone, fetchall=fetchall))
                    cog._item_event = item_event

                    async def poll():
                        await cog._check_subscription(await fetchone("SELECT * FROM social_notifications"))

                    async def webhook(expected):
                        self.assertEqual(await cog.handle_provider_webhook(payload), expected)

                    async def assert_state(expected):
                        current = await cog._surface_state(25, "videos")
                        legacy = await fetchone("SELECT * FROM social_notifications")
                        self.assertEqual((current["last_item_id"], legacy["last_item_id"]), (expected, expected))
                        if expected != "old":
                            self.assertEqual((current["last_item_url"], legacy["last_item_url"]), (URL, URL))

                    if first == "poll":
                        await poll()
                    else:
                        await webhook(int(failure != "card"))
                    await assert_state("old" if failure == "card" else ITEM)
                    if first == "poll":
                        await webhook(int(failure == "card"))
                    else:
                        await poll()
                    await poll()
                    await webhook(0)
                    await assert_state(ITEM)
                    self.assertEqual(calls, ["card", "card", "ping"] if failure == "card" else ["card", "ping"])
