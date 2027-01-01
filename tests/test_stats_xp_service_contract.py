"""Exercise the unchanged service caller with local synthetic storage."""
import ast
import asyncio
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from test_stats_xp_exact import extract, old_convert

ROOT=Path(__file__).resolve().parents[1]

class Store:
    def __init__(self):
        self.conn=sqlite3.connect(':memory:')
        self.conn.execute('CREATE TABLE levels (guild_id INTEGER,user_id INTEGER,xp INTEGER DEFAULT 0,level INTEGER DEFAULT 0,updated_at INTEGER,PRIMARY KEY(guild_id,user_id))')
    async def ensure_level(self,g,u):
        self.conn.execute('INSERT OR IGNORE INTO levels(guild_id,user_id) VALUES(?,?)',(g,u))
    async def execute(self,sql,args):
        self.conn.execute(sql,args)
        self.conn.commit()

class ServiceContract(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        xp=extract(ROOT/'utils/stats_service.py')
        src=ROOT/'services/levels.py'
        tree=ast.parse(src.read_text())
        nodes=[n for n in tree.body if (isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in {'_get_lock','set_total_xp'}) or (isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='XP_TOTAL_MAX' for t in n.targets))]
        assert len(nodes)==3
        env={'asyncio':asyncio,'stats_service':SimpleNamespace(**{k:v for k,v in xp.items() if not k.startswith('__')}),'now':lambda:42}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),str(src),'exec'),env)
        self.set_xp=env['set_total_xp']
        self.cap=env['XP_TOTAL_MAX']
        self.db=Store();self.addCleanup(self.db.conn.close)
        self.locks={}
    async def check(self,total):
        level,remainder,needed=old_convert(min(int(total),self.cap))
        self.assertEqual(await self.set_xp(self.db,self.locks,10,20,total),(remainder,level))
        self.assertEqual(self.db.conn.execute('SELECT xp,level,updated_at FROM levels WHERE guild_id=10 AND user_id=20').fetchone(),(remainder,level,42))
    async def test_limit_and_boundaries(self):
        self.assertEqual(self.cap,1_000_000_000)
        for val in (0,99,100,254,255,1_000_000_000,2_000_000_000):
            await self.check(val)
    async def test_reset_after_large_import_isolated(self):
        await self.db.ensure_level(11,20)
        self.db.conn.execute('UPDATE levels SET xp=99,level=5 WHERE guild_id=11 AND user_id=20')
        await self.check(1_000_000_000)
        await self.check(0)
        await self.check(-1)
        self.assertEqual(self.db.conn.execute('SELECT xp,level FROM levels WHERE guild_id=11 AND user_id=20').fetchone(),(99,5))
