"""Test the exact run_action stats branch with fake Discord and SQLite."""
from __future__ import annotations
import ast
import logging
import sqlite3
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

SOURCE = Path(__file__).resolve().parents[1] / "cogs/fun_social.py"
class Embed:
    def __init__(self, **kw): self.__dict__.update(kw)
    def set_thumbnail(self, **kw): self.thumbnail = kw

class DB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE TABLE fun_social_totals (guild_id INTEGER, user_id INTEGER, action TEXT, total INTEGER)")
        self.failure = None
    async def fetchone(self, sql, params):
        if self.failure == "error": raise RuntimeError("synthetic unavailable")
        if self.failure == "missing": return None
        if self.failure == "invalid": return {"n": "invalid"}
        return self.conn.execute(sql, params).fetchone()

def load_action():
    tree = ast.parse(SOURCE.read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "FunSocial")
    fn = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_action")
    ns = {"discord": NS(Embed=Embed, AllowedMentions=NS(none=lambda: None)), "commands": NS(),
          "ACTIONS": set(), "REACTIONS": {}, "SOLO": {}, "FUN_COLORS": {"social": 123},
          "logger": logging.getLogger("test.fun.stats")}
    future = next(n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "__future__")
    exec(compile(ast.Module(body=[future, fn], type_ignores=[]), str(SOURCE), "exec"), ns)
    return ns["run_action"]

class Stats(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = DB()
        self.addCleanup(self.db.conn.close)
        self.sent = []
        self.user = NS(id=2, display_name="Test", display_avatar=NS(url="avatar"))
        self.ctx = NS(guild=NS(id=1), author=self.user, send=self.send)
        self.cog = NS(bot=NS(db=self.db), _throttle=lambda *args: False)
    async def send(self, **kw): self.sent.append(kw)
    async def read(self, member=None):
        await load_action()(self.cog, self.ctx, "stats", member)
        self.assertEqual(len(self.sent), 1)
        return self.sent[0]["embed"].description
    async def test_zero_confirmed(self):
        self.assertIn("**0**", await self.read())
    async def test_positive_and_scope_preserved(self):
        self.db.conn.executemany("INSERT INTO fun_social_totals VALUES (?,?,?,?)",
                                   [(1,2,"hug",5),(1,2,"other",2),(5,2,"hug",99),(1,3,"hug",77)])
        self.assertIn("**7**", await self.read())
    async def test_selected_member(self):
        self.db.conn.execute("INSERT INTO fun_social_totals VALUES (1,3,'hug',9)")
        self.assertIn("**9**", await self.read(NS(id=3, display_name="Other", display_avatar=NS(url="avatar"))))
    async def test_db_failure_not_zero(self):
        self.db.failure = "error"
        d = await self.read()
        self.assertIn("indisponible", d)
        self.assertNotIn("**0**", d)
    async def test_unexpected_missing_row_not_zero(self):
        self.db.failure = "missing"
        self.assertIn("indisponible", await self.read())
    async def test_invalid_result_not_zero(self):
        self.db.failure = "invalid"
        self.assertIn("indisponible", await self.read())
    async def test_missing_db_not_zero(self):
        self.cog.bot.db = None
        self.assertIn("indisponible", await self.read())
