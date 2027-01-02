import ast
import asyncio
import json
import logging
import re
import sqlite3
import types
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

class HTTPException(Exception):
    pass

class View:
    def __init__(self, timeout):
        self.closed=False
    def stop(self):
        self.closed=True

class Response:
    def __init__(self, fail=False):
        self.fail=fail
        self.messages=[]
    def is_done(self):
        return False
    async def edit_message(self, *, embed, view):
        if self.fail:
            raise HTTPException("transport")
        self.messages.append(embed)

class Interaction:
    def __init__(self, fail=False):
        self.guild=types.SimpleNamespace(id=10)
        self.user=types.SimpleNamespace(id=20)
        self.response=Response(fail)
        self.followup=Response()

class Embeds:
    @staticmethod
    def error(s): return ("error",s)
    @staticmethod
    def success(s): return ("success",s)
    @staticmethod
    def warning(s): return ("warning",s)

class Panels:
    @staticmethod
    def depuis_embed(s): return s
    @staticmethod
    async def envoyer(resp,s,**kwargs):
        resp.messages.append(s)

class DB:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:")
        self.conn.row_factory=sqlite3.Row
        source_path=ROOT/"database/db.py"
        if not source_path.is_file():
            source_path=ROOT/"reference/database/db.py"
        source=source_path.read_text()
        ddl=re.search(r"CREATE TABLE IF NOT EXISTS embed_templates \(.*?\);",source,re.S)
        self.conn.execute(ddl.group())
        self.receipt="normal"
        self.wait=False
        self.entered=asyncio.Event()
        self.resume=asyncio.Event()
        self.writes=0
    async def fetchone(self, sql, params):
        row=self.conn.execute(sql,params).fetchone()
        if self.wait:
            self.entered.set()
            await self.resume.wait()
        return row
    async def execute(self, sql, params):
        self.writes+=1
        if self.receipt=="reject":
            raise RuntimeError("synthetic write failed")
        cur=self.conn.execute(sql,params)
        self.conn.commit()
        if self.receipt=="lost":
            raise RuntimeError("synthetic response lost")
        if self.receipt=="unknown":
            return types.SimpleNamespace(lastrowid=None)
        if self.receipt=="zero":
            return types.SimpleNamespace(lastrowid=0)
        return cur
    def count(self):
        return self.conn.execute("SELECT COUNT(*) FROM embed_templates").fetchone()[0]

def load():
    tree=ast.parse((ROOT/"cogs/embed_builder.py").read_text())
    view=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="EmbedImportConfirmView")
    view.bases=[ast.Name(id="View",ctx=ast.Load())]
    for n in view.body:
        if isinstance(n,(ast.AsyncFunctionDef,ast.FunctionDef)):
            n.decorator_list=[]
    builder=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="EmbedBuilder")
    for n in builder.body:
        if isinstance(n,(ast.AsyncFunctionDef,ast.FunctionDef)) and n.name in {"get_template","create_template"}:
            n.decorator_list=[]
    builder.bases=[]
    builder.keywords=[]
    builder.body=[n for n in builder.body if getattr(n,"name","") in {"__init__","get_template","create_template"}]
    ns={"View":View,"embeds":Embeds,"panels":Panels,"discord":types.SimpleNamespace(HTTPException=HTTPException),
        "json":json,"now":lambda:123,"logger":logging.getLogger("test-import-confirm")}
    nodes=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0),view,builder]
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),"embed_builder_ast","exec"),ns)
    return ns

class ConfirmTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        ns=load()
        self.db=DB()
        self.cog=ns["EmbedBuilder"](types.SimpleNamespace(db=self.db))
        draft=types.SimpleNamespace(content="Message simple",title="Titre",description=None,colour=None,
            author_name=None,author_icon_url=None,thumbnail_url=None,image_url=None,footer_text=None,
            footer_icon_url=None,timestamp_enabled=False,fields=[],buttons=[])
        self.view=ns["EmbedImportConfirmView"](self.cog,20,draft,"reglement")
    def tearDown(self): self.db.conn.close()
    async def test_saved_once(self):
        i=Interaction()
        await self.view.confirm(i,None)
        self.assertEqual(i.response.messages[0][0],"success")
        self.assertEqual(self.db.count(),1)
        self.assertTrue(self.view.closed)
    async def test_same_view_double_confirm(self):
        self.db.wait=True
        a,b=Interaction(),Interaction()
        task=asyncio.create_task(self.view.confirm(a,None))
        await self.db.entered.wait()
        second=asyncio.create_task(self.view.confirm(b,None))
        await asyncio.sleep(0)
        self.db.resume.set()
        await asyncio.gather(task,second)
        self.assertEqual(self.db.writes,1)
        self.assertEqual(self.db.count(),1)
        self.assertEqual(a.response.messages[0][0],"success")
        self.assertNotEqual(b.response.messages[0][0],"success")
    async def test_cancel_before_confirm(self):
        a,b=Interaction(),Interaction()
        await self.view.cancel(a,None)
        await self.view.confirm(b,None)
        self.assertEqual(self.db.count(),0)
        self.assertTrue(self.view.closed)
    async def test_cancel_during_confirm(self):
        self.db.wait=True
        a,b=Interaction(),Interaction()
        task=asyncio.create_task(self.view.confirm(a,None))
        await self.db.entered.wait()
        await self.view.cancel(b,None)
        self.db.resume.set()
        await task
        self.assertEqual(self.db.count(),1)
        self.assertNotIn("Import annulé",str(b.response.messages))
    async def test_unknown_receipt(self):
        self.db.receipt="unknown"
        i=Interaction()
        await self.view.confirm(i,None)
        self.assertEqual(i.response.messages[0][0],"error")
        self.assertEqual(self.db.count(),1)
        self.assertTrue(self.view.closed)
    async def test_zero_receipt(self):
        self.db.receipt="zero"
        i=Interaction()
        await self.view.confirm(i,None)
        self.assertEqual(i.response.messages[0][0],"error")
        self.assertTrue(self.view.closed)
    async def test_lost_receipt(self):
        self.db.receipt="lost"
        i=Interaction()
        await self.view.confirm(i,None)
        self.assertEqual(i.response.messages[0][0],"error")
        self.assertEqual(self.db.count(),1)
        await self.view.confirm(Interaction(),None)
        self.assertEqual(self.db.writes,1)
    async def test_rejected_insert(self):
        self.db.receipt="reject"
        i=Interaction()
        await self.view.confirm(i,None)
        self.assertEqual(i.response.messages[0][0],"error")
        self.assertEqual(self.db.count(),0)
    async def test_edit_failed_after_save(self):
        i=Interaction(fail=True)
        await self.view.confirm(i,None)
        self.assertEqual(i.response.messages[0][0],"success")
        self.assertEqual(self.db.count(),1)
        self.assertTrue(self.view.closed)
    async def test_existing_kept(self):
        self.db.conn.execute("INSERT INTO embed_templates(guild_id,name) VALUES (10,'reglement')")
        self.db.conn.commit()
        i=Interaction()
        await self.view.confirm(i,None)
        self.assertEqual(i.response.messages[0][0],"error")
        self.assertEqual(self.db.count(),1)
        self.assertEqual(self.db.writes,0)
    async def test_other_guild_unchanged(self):
        self.db.conn.execute("INSERT INTO embed_templates(guild_id,name) VALUES (99,'reglement')")
        self.db.conn.commit()
        i=Interaction()
        await self.view.confirm(i,None)
        self.assertEqual(self.db.count(),2)
        self.assertEqual(i.response.messages[0][0],"success")

if __name__=="__main__": unittest.main()
