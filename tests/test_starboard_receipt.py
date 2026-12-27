from __future__ import annotations
import asyncio, unittest
from types import SimpleNamespace as NS
from test_starboard_events import Cog, Forbidden

class ReceiptTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        c=Cog();self.addCleanup(c.db.conn.close);return c
    async def test_two_instances_keep_single_card(self):
        c=self.fixture();other=self.fixture()
        other.db=c.db;other.bot=c.bot;other.source=c.source;other.board=c.board
        c.board.hold=asyncio.Event()
        a=asyncio.create_task(c.refresh());b=asyncio.create_task(other.refresh())
        try:await asyncio.wait_for(c.board.two.wait(),1)
        finally:
            c.board.hold.set();await asyncio.wait_for(asyncio.gather(a,b),1)
        self.assertEqual(c.board.sent,2)
        self.assertEqual(list(c.board.posted),[c.db.refs()[10]])
        self.assertEqual(len(c.db.refs()),1)
        self.assertEqual(c.db.conn.execute("SELECT starboard_message_id FROM sentrix_starboard_items WHERE source_message_id=88").fetchone()[0],99)
    async def test_zero_receipt_removes_own_message_only(self):
        c=self.fixture();original=c.db.execute
        async def execute(q,p):
            if q.startswith("INSERT"):
                c.db.conn.execute("INSERT INTO sentrix_starboard_items VALUES(10,1,5,500)")
                return NS(rowcount=0)
            return await original(q,p)
        c.db.execute=execute
        await c.refresh()
        self.assertEqual(c.db.refs(),{10:500});self.assertFalse(c.board.posted)
    async def test_unknown_receipt_keeps_post(self):
        c=self.fixture();original=c.db.execute
        async def execute(q,p):
            if q.startswith("INSERT"):
                await original(q,p);return NS(rowcount=-1)
            return await original(q,p)
        c.db.execute=execute;await c.refresh()
        self.assertEqual(c.db.refs(),{10:101});self.assertEqual(list(c.board.posted),[101])
    async def test_exception_after_saved_does_not_delete_or_repeat(self):
        c=self.fixture();original=c.db.execute
        async def execute(q,p):
            result=await original(q,p)
            if q.startswith("INSERT"):raise OSError("fictitious uncertain result")
            return result
        c.db.execute=execute
        with self.assertRaises(OSError):await c.refresh()
        self.assertEqual(c.db.refs(),{10:101});self.assertEqual(list(c.board.posted),[101]);self.assertEqual(c.board.sent,1)
