from __future__ import annotations
import ast, asyncio, logging, sqlite3, unittest, weakref
from weakref import WeakValueDictionary
from pathlib import Path
from types import SimpleNamespace as NS

STAR_EMOJI="⭐"
logger=logging.getLogger("starboard-test");logger.disabled=True
class HTTPException(Exception):pass
class NotFound(HTTPException):pass
class Forbidden(HTTPException):pass
class Embed:
    def __init__(self,**kw):self.kw=kw
    def set_author(self,**kw):pass
    def add_field(self,**kw):pass
    def set_footer(self,**kw):pass
    def set_image(self,**kw):pass
class TextChannel:pass
class Thread:pass
discord=NS(HTTPException=HTTPException,NotFound=NotFound,Forbidden=Forbidden,Embed=Embed,Colour=NS(gold=lambda:0),TextChannel=TextChannel,Thread=Thread)
tree=ast.parse(Path("cogs/sentrix_plus.py").read_text())
names=("_refresh_starboard","_refresh_starboard_locked","on_raw_message_delete")
for method in [n for n in ast.walk(tree) if isinstance(n,ast.AsyncFunctionDef) and n.name in names]:
    method.decorator_list=[]
    exec(compile(ast.Module(body=[method],type_ignores=[]),"source","exec"))
class DB:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:");self.conn.row_factory=sqlite3.Row
        for n in ast.walk(tree):
            if isinstance(n,ast.Constant) and isinstance(n.value,str) and any("CREATE TABLE IF NOT EXISTS "+name+" (" in n.value for name in ("sentrix_starboard_config","sentrix_starboard_items")):
                self.conn.execute(n.value)
        self.conn.execute("INSERT INTO sentrix_starboard_config VALUES(1,9,3),(2,19,3)")
        self.conn.execute("INSERT INTO sentrix_starboard_items VALUES(88,2,12,99)")
    async def fetchone(self,q,p):return self.conn.execute(q,p).fetchone()
    async def execute(self,q,p):return self.conn.execute(q,p)
    def refs(self):return dict(self.conn.execute("SELECT source_message_id,starboard_message_id FROM sentrix_starboard_items WHERE guild_id=1"))
class Posted:
    def __init__(self,board,ident):
        self.board=board;self.id=ident;self.edits=[]
    async def edit(self,**kw):self.edits.append(kw)
    async def delete(self):del self.board.posted[self.id]
class Source(TextChannel):
    id=5;mention="#source";name="source"
    def __init__(self):self.counts={10:3,11:4};self.fetches=[]
    async def fetch_message(self,ident):
        self.fetches.append(ident)
        if ident not in self.counts:raise NotFound()
        return NS(id=ident,reactions=[NS(emoji=STAR_EMOJI,count=self.counts[ident])],content="test",created_at=None,author=NS(display_name="test",display_avatar=NS(url="")),jump_url="https://example.invalid",attachments=[])
class Board(TextChannel):
    id=9
    def __init__(self):
        self.posted={};self.sent=0;self.hold=None;self.entered=asyncio.Event();self.two=asyncio.Event();self.started=0;self.error=None
    async def fetch_message(self,ident):
        if ident not in self.posted:raise NotFound()
        return self.posted[ident]
    async def send(self,panel):
        self.started+=1;self.entered.set()
        if self.started>=2:self.two.set()
        if self.hold:await self.hold.wait()
        if self.error:raise self.error()
        self.sent+=1
        p=Posted(self,100+self.sent);self.posted[p.id]=p;return p
async def send(board,panel):return await board.send(panel)
panels=NS(envoyer=send,depuis_embed=lambda x:x)
class Cog:
    def __init__(self):
        self.db=DB();self.source=Source();self.board=Board()
        self.guild=NS(id=1,get_channel=lambda ident:{5:self.source,9:self.board}.get(ident))
        self.bot=NS(db=self.db,get_guild=lambda ident:self.guild if ident==1 else None)
        self._starboard_locks=WeakValueDictionary()
    _refresh_starboard=_refresh_starboard
    on_raw_message_delete=on_raw_message_delete
    if "_refresh_starboard_locked" in globals():_refresh_starboard_locked=_refresh_starboard_locked
    async def refresh(self,ident=10,emoji=STAR_EMOJI):await self._refresh_starboard(1,5,ident,emoji)
    async def remove(self,ident=10):
        self.source.counts.pop(ident,None)
        await self.on_raw_message_delete(NS(message_id=ident,guild_id=1,channel_id=5))
class Tests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        c=Cog();self.addCleanup(c.db.conn.close);return c
    def neighbour(self,c):
        self.assertEqual(tuple(c.db.conn.execute("SELECT guild_id,source_channel_id,starboard_message_id FROM sentrix_starboard_items WHERE source_message_id=88").fetchone()),(2,12,99))
    async def test_reaction_burst_one_card(self):
        c=self.fixture();c.board.hold=asyncio.Event()
        a=asyncio.create_task(c.refresh());await asyncio.wait_for(c.board.entered.wait(),1)
        b=asyncio.create_task(c.refresh());await asyncio.sleep(0);c.board.hold.set()
        await asyncio.wait_for(asyncio.gather(a,b),1)
        self.assertEqual(c.board.sent,1);self.assertEqual(c.db.refs(),{10:101})
        self.assertEqual(list(c.board.posted),[101]);self.neighbour(c)
    async def test_threshold_drop_during_send_removes_card(self):
        c=self.fixture();c.board.hold=asyncio.Event()
        a=asyncio.create_task(c.refresh());await asyncio.wait_for(c.board.entered.wait(),1)
        c.source.counts[10]=2;b=asyncio.create_task(c.refresh());await asyncio.sleep(0);c.board.hold.set()
        await asyncio.wait_for(asyncio.gather(a,b),1)
        self.assertEqual(c.db.refs(),{});self.assertFalse(c.board.posted)
    async def test_source_deleted_during_send_removes_card(self):
        c=self.fixture();c.board.hold=asyncio.Event()
        a=asyncio.create_task(c.refresh());await asyncio.wait_for(c.board.entered.wait(),1)
        b=asyncio.create_task(c.remove());await asyncio.sleep(0);c.board.hold.set()
        await asyncio.wait_for(asyncio.gather(a,b),1)
        self.assertEqual(c.db.refs(),{});self.assertFalse(c.board.posted);self.neighbour(c)
    async def test_delete_first_delayed_reaction_ignored(self):
        c=self.fixture();await c.refresh();await c.remove();await c.refresh()
        self.assertEqual(c.db.refs(),{});self.assertFalse(c.board.posted);self.assertEqual(c.board.sent,1)
    async def test_different_sources_parallel(self):
        c=self.fixture();c.board.hold=asyncio.Event()
        a=asyncio.create_task(c.refresh(10));b=asyncio.create_task(c.refresh(11))
        try:await asyncio.wait_for(c.board.two.wait(),1)
        finally:
            c.board.hold.set();await asyncio.wait_for(asyncio.gather(a,b),1)
        self.assertEqual(set(c.db.refs()),{10,11});self.assertEqual(c.board.sent,2)
    async def test_nonstar_ignored(self):
        c=self.fixture();await c.refresh(emoji="other")
        self.assertFalse(c.source.fetches);self.assertEqual(c.db.refs(),{})
    async def test_normal_edit_and_threshold(self):
        c=self.fixture();await c.refresh();c.source.counts[10]=4;await c.refresh()
        self.assertEqual(c.board.sent,1);self.assertEqual(len(c.board.posted[101].edits),1)
        c.source.counts[10]=2;await c.refresh();self.assertEqual(c.db.refs(),{});self.assertFalse(c.board.posted)
    async def test_send_refusal_releases_lock(self):
        c=self.fixture();c.board.error=Forbidden;await c.refresh()
        self.assertFalse(c.db.refs());c.board.error=None;await asyncio.wait_for(c.refresh(),1)
        self.assertEqual(c.db.refs(),{10:101});self.assertEqual(len(c._starboard_locks),0)
    async def test_lock_reclaimed(self):
        c=self.fixture();await c.refresh();await c.remove()
        self.assertEqual(len(c._starboard_locks),0)
