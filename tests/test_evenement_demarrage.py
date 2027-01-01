import ast
import asyncio
import sqlite3
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

class EventStart(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript("""
          CREATE TABLE events(id INTEGER PRIMARY KEY,guild_id INT,channel_id INT,name TEXT,status TEXT,start_at INT);
          INSERT INTO events VALUES(1,8,9,'Planifié','planifie',10),(2,8,9,'Futur','planifie',40);
        """)
        async def fetchall(q,args): return self.db.execute(q,args).fetchall()
        async def execute(q,args): return self.db.execute(q,args)
        self.storage=NS(fetchall=fetchall,execute=execute)
        channel=object()
        self.cog=NS(bot=NS(db=self.storage,get_guild=lambda _:NS(get_channel=lambda _:channel)))
        self.send=AsyncMock()
        src=ast.parse(Path('cogs/events.py').read_text())
        node=next(n for n in ast.walk(src) if isinstance(n,ast.AsyncFunctionDef) and n.name=='check_events')
        node.decorator_list=[]
        ns=dict(now=lambda:20,discord=NS(HTTPException=RuntimeError),
                panels=NS(envoyer=self.send,depuis_embed=lambda e:e),embeds=NS(success=lambda x:x))
        exec(compile(ast.Module(body=[node],type_ignores=[]),'event-start','exec'),ns)
        self.check=ns['check_events']
    def state(self, i):
        return self.db.execute('SELECT status FROM events WHERE id=?',(i,)).fetchone()[0]
    async def test_normal_start_and_future_unchanged(self):
        await self.check(self.cog)
        self.assertEqual((self.state(1),self.state(2)),('en_cours','planifie'))
        self.send.assert_awaited_once()
    async def test_cancellation_after_listing_wins(self):
        fetchall=self.storage.fetchall
        async def cancel(q,args):
            rows=await fetchall(q,args)
            self.db.execute("UPDATE events SET status='annule' WHERE id=1")
            return rows
        self.storage.fetchall=cancel
        await self.check(self.cog)
        self.assertEqual(self.state(1),'annule')
        self.send.assert_not_awaited()
    async def test_overlapping_jobs_announce_once(self):
        gate=asyncio.Event()
        readers=0
        fetchall=self.storage.fetchall
        async def aligned(q,args):
            nonlocal readers
            rows=await fetchall(q,args)
            readers+=1
            if readers==2: gate.set()
            await gate.wait()
            return rows
        self.storage.fetchall=aligned
        await asyncio.wait_for(asyncio.gather(self.check(self.cog),self.check(self.cog)),timeout=1)
        self.assertEqual(self.state(1),'en_cours')
        self.send.assert_awaited_once()
