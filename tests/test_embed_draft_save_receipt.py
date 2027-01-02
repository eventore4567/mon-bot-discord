import ast
import asyncio
import copy
import json
import logging
import re
import sqlite3
import types
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
class HTTPException(Exception): pass
class Panels:
    @staticmethod
    def depuis_embed(v): return v
    @staticmethod
    async def envoyer(dest, value, **kwargs): dest.messages.append(value)
class Embeds:
    @staticmethod
    def error(m): return ("error",m)
    @staticmethod
    def success(m): return ("success",m)
class Response:
    def __init__(self): self.messages=[]
    def is_done(self): return False
class Interaction:
    def __init__(self):
        self.guild=types.SimpleNamespace(id=10)
        self.user=types.SimpleNamespace(id=20)
        self.response=Response()
        self.followup=Response()
class DB:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:")
        self.conn.row_factory=sqlite3.Row
        src=ROOT/"database/db.py"
        if not src.is_file(): src=ROOT/"reference/database/db.py"
        self.conn.execute(re.search(r"CREATE TABLE IF NOT EXISTS embed_templates \(.*?\);",src.read_text(),re.S).group())
        self.receipt="normal"
        self.wait=False
        self.entered=asyncio.Event()
        self.resume=asyncio.Event()
        self.writes=0
    async def fetchone(self,sql,params): return self.conn.execute(sql,params).fetchone()
    async def execute(self,sql,params):
        self.writes+=1
        if self.wait:
            self.entered.set()
            await self.resume.wait()
        cur=self.conn.execute(sql,params)
        self.conn.commit()
        if self.receipt=="lost": raise RuntimeError("synthetic response lost")
        if self.receipt=="unknown": return types.SimpleNamespace(rowcount=-1,lastrowid=None)
        if self.receipt=="zero": return types.SimpleNamespace(rowcount=0,lastrowid=0)
        return cur
    def rows(self): return [dict(r) for r in self.conn.execute("SELECT * FROM embed_templates ORDER BY id")]
def load():
    tree=ast.parse((ROOT/"cogs/embed_builder.py").read_text())
    constants={"MAX_TITLE","MAX_DESCRIPTION","MAX_FIELD_NAME","MAX_FIELD_VALUE","MAX_FOOTER",
               "MAX_AUTHOR_NAME","MAX_TOTAL","MAX_FIELDS","MAX_BUTTONS","MAX_CONTENT","MAX_URL_LEN"}
    nodes=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)]
    for n in tree.body:
        if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in constants for t in n.targets):nodes.append(n)
        if isinstance(n,(ast.FunctionDef,ast.ClassDef)) and n.name in {"valid_url","EmbedDraft"}:nodes.append(n)
    for name,methods in [("EmbedBuilder",{"__init__","get_template","create_template","update_template"}),
                         ("EmbedBuilderView",{"save","_persist_draft"}),("EmbedSaveModal",{"on_submit"})]:
        cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name==name)
        cls.bases=[];cls.keywords=[]
        cls.body=[n for n in cls.body if getattr(n,"name","") in methods]
        for n in cls.body: n.decorator_list=[]
        nodes.append(cls)
    ns={"copy":copy,"json":json,"now":lambda:123,"discord":types.SimpleNamespace(HTTPException=HTTPException),
        "panels":Panels,"embeds":Embeds,"logger":logging.getLogger("test-embed-save")}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),"embed_ast","exec"),ns)
    return ns
class SaveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns=load()
        self.db=DB()
        self.cog=self.ns["EmbedBuilder"](types.SimpleNamespace(db=self.db))
        self.draft=self.ns["EmbedDraft"]()
        self.draft.title="Titre initial"
        self.draft.fields=[{"name":"Info","value":"Original"}]
        self.draft.dirty=True
        self.view=self.ns["EmbedBuilderView"]()
        self.view.cog=self.cog;self.view.draft=self.draft;self.view._saving=False
        self.refresh_count=0
        self.fail_refresh=False
        async def refresh(i):
            self.refresh_count+=1
            if self.fail_refresh:raise HTTPException("synthetic edit failure")
        self.view.refresh=refresh
    def tearDown(self):self.db.conn.close()
    async def seed(self):
        self.draft.template_id=await self.cog.create_template(10,20,"reglement",self.draft)
        self.draft.template_name="reglement"
        self.db.writes=0
        self.draft.title="Modifié"
    def modal(self,name="reglement"):
        m=self.ns["EmbedSaveModal"]()
        m.view_ref=self.view;m.cog=self.cog;m.name_input=types.SimpleNamespace(value=name)
        return m
    async def test_update_success(self):
        await self.seed();await self.view.save(Interaction(),None)
        self.assertFalse(self.draft.dirty);self.assertEqual(self.db.rows()[0]["title"],"Modifié")
    async def test_missing_row(self):
        await self.seed()
        self.db.conn.execute("DELETE FROM embed_templates");self.db.conn.commit()
        i=Interaction();await self.view.save(i,None)
        self.assertTrue(self.draft.dirty);self.assertEqual(i.response.messages[0][0],"error")
        self.assertEqual(self.refresh_count,0)
    async def test_unknown_update(self):
        await self.seed();self.db.receipt="unknown"
        i=Interaction();await self.view.save(i,None)
        self.assertTrue(self.draft.dirty);self.assertEqual(i.response.messages[0][0],"error")
    async def test_lost_update(self):
        await self.seed();self.db.receipt="lost"
        i=Interaction();await self.view.save(i,None)
        self.assertTrue(self.draft.dirty);self.assertEqual(self.db.rows()[0]["title"],"Modifié")
        self.assertEqual(i.response.messages[0][0],"error")
    async def test_late_edit_kept_dirty(self):
        await self.seed();self.db.wait=True
        task=asyncio.create_task(self.view.save(Interaction(),None));await self.db.entered.wait()
        self.draft.title="Nouveau brouillon";self.draft.fields[0]["value"]="Nouveau"
        self.db.resume.set();await task
        self.assertTrue(self.draft.dirty)
        self.assertEqual(self.db.rows()[0]["title"],"Modifié")
        self.assertEqual(json.loads(self.db.rows()[0]["fields_json"])[0]["value"],"Original")
    async def test_double_save(self):
        await self.seed();self.db.wait=True
        task=asyncio.create_task(self.view.save(Interaction(),None));await self.db.entered.wait()
        i=Interaction();second=asyncio.create_task(self.view.save(i,None));await asyncio.sleep(0)
        self.db.resume.set();await asyncio.gather(task,second)
        self.assertEqual(self.db.writes,1);self.assertEqual(i.response.messages[0][0],"error")
    async def test_modal_create_success(self):
        await self.modal().on_submit(Interaction())
        self.assertFalse(self.draft.dirty)
        self.assertEqual(self.draft.template_id,self.db.rows()[0]["id"])
    async def test_modal_unknown_create(self):
        self.db.receipt="unknown";i=Interaction();await self.modal().on_submit(i)
        self.assertTrue(self.draft.dirty);self.assertIsNone(self.draft.template_id)
        self.assertIsNone(self.draft.template_name);self.assertEqual(i.response.messages[0][0],"error")
    async def test_modal_zero_create(self):
        self.db.receipt="zero";i=Interaction();await self.modal().on_submit(i)
        self.assertTrue(self.draft.dirty);self.assertIsNone(self.draft.template_id)
        self.assertEqual(i.response.messages[0][0],"error")
    async def test_modal_duplicate_preserved(self):
        await self.cog.create_template(10,20,"reglement",self.draft)
        i=Interaction();await self.modal().on_submit(i)
        self.assertEqual(len(self.db.rows()),1);self.assertEqual(i.response.messages[0][0],"error")
    async def test_modal_update_success(self):
        await self.seed();await self.modal().on_submit(Interaction())
        self.assertEqual(self.db.rows()[0]["title"],"Modifié");self.assertFalse(self.draft.dirty)
    async def test_refresh_fail_known_success(self):
        await self.seed();self.fail_refresh=True;i=Interaction();await self.view.save(i,None)
        self.assertFalse(self.draft.dirty);self.assertEqual(i.response.messages[0][0],"success")
    async def test_simultaneous_modal_and_save(self):
        await self.seed();self.db.wait=True
        first=asyncio.create_task(self.view.save(Interaction(),None));await self.db.entered.wait()
        i=Interaction();second=asyncio.create_task(self.modal().on_submit(i));await asyncio.sleep(0)
        self.db.resume.set();await asyncio.gather(first,second)
        self.assertEqual(self.db.writes,1);self.assertEqual(i.response.messages[0][0],"error")
if __name__=="__main__":unittest.main()
