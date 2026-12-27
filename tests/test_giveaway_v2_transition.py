"""Méthodes exactes, données SQLite fictives et Discord simulé."""
import ast
import asyncio
import json
import sqlite3
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
src=ast.parse((Path(__file__).parents[1]/"cogs/giveaway_v2.py").read_text())
cls=next(n for n in src.body if isinstance(n,ast.ClassDef) and n.name=="GiveawayV2")
class HTTP(Exception): pass
class DB:
    def __init__(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        schema=next(n.value for n in src.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="SCHEMA" for t in n.targets))
        for stmt in ast.literal_eval(schema): self.db.execute(stmt)
        for i,g in [(1,10),(2,20)]:
            self.db.execute("INSERT INTO giveaways_v2(id,guild_id,channel_id,message_id,prize,end_at,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(i,g,99,i,"Test",0,1,0))
        self.db.commit()
        self.unknown=False
    async def execute(self,q,p):
        c=self.db.execute(q,p);self.db.commit()
        return NS(rowcount=-1) if self.unknown else c
    async def fetchone(self,q,p): return self.db.execute(q,p).fetchone()
    async def row(self,i=1): return await self.fetchone("SELECT * FROM giveaways_v2 WHERE id=?",(i,))
class Scene:
    def __init__(self):
        self.db=DB()
        self.panel=NS(embeds=[],edit=AsyncMock())
        self.channel=NS(send=AsyncMock(),fetch_message=AsyncMock(return_value=self.panel))
        self.guild=NS(id=10,get_channel=lambda i:self.channel)
        self.ctx=NS(guild=self.guild,send=AsyncMock())
        self.p=NS(editer=AsyncMock(),envoyer=AsyncMock(),texte_court=AsyncMock())
        self.cog=NS(bot=NS(db=self.db,get_guild=lambda g:self.guild),_eligible_pool=AsyncMock(return_value=[(101,1)]),public_panel_from_row=AsyncMock(),_upsert_result_announcement=AsyncMock())
        env=dict(json=json,discord=NS(NotFound=HTTP,Forbidden=HTTP,HTTPException=HTTP),panels=self.p,
                 commands=NS(Context=object),_weighted_unique=lambda pool,count:[uid for uid,w in pool][:count],_ids=json.loads)
        for n in cls.body:
            if isinstance(n,ast.AsyncFunctionDef) and n.name in ("finish","handle_end","handle_cancel"):
                exec(compile(ast.Module(body=[n],type_ignores=[]),"<exact>","exec"),env)
                setattr(self.cog,n.name,env[n.name].__get__(self.cog))
class TestTransition(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self): self.s=Scene()
    async def asyncTearDown(self): self.s.db.db.close()
    async def test_stale_finish_cannot_overwrite_winner(self):
        s=self.s;row=await s.db.row()
        self.assertEqual(await s.cog.finish(row),[101])
        s.cog._eligible_pool.return_value=[(102,1)]
        self.assertIsNone(await s.cog.finish(row))
        self.assertEqual(json.loads((await s.db.row())["winners_json"]),[101])
        s.cog._upsert_result_announcement.assert_awaited_once()
    async def test_cancel_during_pool(self):
        s=self.s;row=await s.db.row()
        async def pool(*a):
            await s.cog.handle_cancel(s.ctx,1);return [(101,1)]
        s.cog._eligible_pool.side_effect=pool
        self.assertIsNone(await s.cog.finish(row))
        self.assertEqual((await s.db.row())["status"],"annule")
        s.cog._upsert_result_announcement.assert_not_awaited()
    async def test_finish_before_cancel_write(self):
        s=self.s;row=await s.db.row();real=s.db.execute
        async def execute(q,p):
            if "status='annule'" in q: await s.cog.finish(row)
            return await real(q,p)
        s.db.execute=execute
        self.assertTrue(await s.cog.handle_cancel(s.ctx,1))
        self.assertEqual((await s.db.row())["status"],"termine")
        s.p.texte_court.assert_not_awaited()
        s.ctx.send.assert_awaited_once()
    async def test_manual_finish_reports_conflict(self):
        s=self.s
        async def pool(*a):
            await s.db.execute("UPDATE giveaways_v2 SET status='annule' WHERE id=?",(1,));return [(101,1)]
        s.cog._eligible_pool.side_effect=pool
        self.assertTrue(await s.cog.handle_end(s.ctx,1))
        self.assertNotIn("Giveaway terminé",s.ctx.send.await_args.args[0])
        s.cog._upsert_result_announcement.assert_not_awaited()
    async def test_unknown_finish_receipt(self):
        s=self.s;s.db.unknown=True
        self.assertIsNone(await s.cog.finish(await s.db.row()))
        s.cog._upsert_result_announcement.assert_not_awaited()
    async def test_unknown_cancel_receipt(self):
        s=self.s;s.db.unknown=True
        self.assertTrue(await s.cog.handle_cancel(s.ctx,1))
        s.p.texte_court.assert_not_awaited()
        s.ctx.send.assert_awaited_once()
    async def test_normal_finish(self):
        s=self.s
        self.assertTrue(await s.cog.handle_end(s.ctx,1))
        self.assertEqual((await s.db.row())["status"],"termine")
        self.assertEqual((await s.db.row(2))["status"],"actif")
        self.assertIn("1 gagnant",s.ctx.send.await_args.args[0])
        s.cog._upsert_result_announcement.assert_awaited_once()
    async def test_no_eligible_participants(self):
        s=self.s;s.cog._eligible_pool.return_value=[]
        self.assertEqual(await s.cog.finish(await s.db.row()),[])
        self.assertEqual((await s.db.row())["status"],"termine")
    async def test_normal_cancel(self):
        s=self.s
        self.assertTrue(await s.cog.handle_cancel(s.ctx,1))
        self.assertEqual((await s.db.row())["status"],"annule")
        self.assertEqual((await s.db.row(2))["status"],"actif")
        s.p.texte_court.assert_awaited_once()
    async def test_explicit_reroll(self):
        s=self.s
        await s.cog.finish(await s.db.row())
        s.cog._eligible_pool.return_value=[(101,1),(102,1)]
        self.assertEqual(await s.cog.finish(await s.db.row(),reroll=True),[102])
