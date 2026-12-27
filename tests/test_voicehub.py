from __future__ import annotations
import ast, asyncio, logging, sqlite3, unittest, weakref
from pathlib import Path
from types import SimpleNamespace as NS

class HTTPException(Exception):pass
class Forbidden(HTTPException):pass
class NotFound(HTTPException):pass
class VoiceChannel:
    def __init__(self, ident, members=(), delete_error=None):
        self.id=ident; self.members=list(members); self.delete_error=delete_error
        self.deleted=0; self.permission_calls=[]
    async def delete(self, **kwargs):
        if self.delete_error:raise self.delete_error()
        self.deleted+=1
    def overwrites_for(self,member):return NS()
    async def set_permissions(self, member, **kwargs):self.permission_calls.append((member,kwargs))
class CategoryChannel:
    id=9
discord=NS(HTTPException=HTTPException,Forbidden=Forbidden,NotFound=NotFound,VoiceChannel=VoiceChannel,CategoryChannel=CategoryChannel)
logger=logging.getLogger("voicehub-test");logger.disabled=True
tree=ast.parse(Path("cogs/sentrix_plus.py").read_text())
method=next(n for n in ast.walk(tree) if isinstance(n,ast.AsyncFunctionDef) and n.name=="on_voice_state_update")
method.decorator_list=[]
exec(compile(ast.Module(body=[method],type_ignores=[]),"source","exec"))
class DB:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:");self.conn.row_factory=sqlite3.Row
        for n in ast.walk(tree):
            if isinstance(n,ast.Constant) and isinstance(n.value,str) and any("CREATE TABLE IF NOT EXISTS "+name+" (" in n.value for name in ("sentrix_temp_voice","sentrix_voicehub_config")):
                self.conn.execute(n.value)
        self.conn.execute("INSERT INTO sentrix_voicehub_config VALUES(1,5,9)")
        self.conn.execute("INSERT INTO sentrix_temp_voice VALUES(20,1,7),(30,2,8)")
        self.calls=[]
    async def fetchone(self,q,p):self.calls.append(("read",q,p));return self.conn.execute(q,p).fetchone()
    async def execute(self,q,p):self.calls.append(("write",q,p));return self.conn.execute(q,p)
    def room_ids(self):return [r[0] for r in self.conn.execute("SELECT channel_id FROM sentrix_temp_voice WHERE guild_id=1 ORDER BY channel_id")]
class Case:
    def __init__(self):
        self.db=DB(); self.lobby=VoiceChannel(5); self.room=VoiceChannel(20);self.other=VoiceChannel(21);self.category=CategoryChannel()
        self.channels={5:self.lobby,20:self.room,21:self.other,9:self.category}
        self.cache_missing=False;self.fetch_error=None;self.created=[];self.moves=[];self.move_error=None
        self.guild=NS(id=1,get_channel=self.get_channel,fetch_channel=self.fetch_channel,create_voice_channel=self.create)
        self.member=NS(id=7,bot=False,guild=self.guild,display_name="Test",move_to=self.move,voice=None)
        self.cog=NS(bot=NS(db=self.db), _voicehub_locks=weakref.WeakValueDictionary())
    def get_channel(self,ident):
        if ident==20 and self.cache_missing:return None
        return self.channels.get(ident)
    async def fetch_channel(self,ident):
        if self.fetch_error:raise self.fetch_error()
        if ident not in self.channels:raise NotFound()
        return self.channels[ident]
    async def move(self,channel):
        self.moves.append(channel.id)
        if self.move_error:raise self.move_error()
    async def create(self,*args,**kwargs):
        room=VoiceChannel(40+len(self.created));self.created.append(room);self.channels[room.id]=room;return room
    async def event(self,before,after,bot=False):
        self.member.bot=bot;self.member.voice=NS(channel=after)
        await on_voice_state_update(self.cog,self.member,NS(channel=before),NS(channel=after))
class Tests(unittest.IsolatedAsyncioTestCase):
    def case(self):
        x=Case();self.addCleanup(x.db.conn.close);return x
    def neighbour(self,x):
        self.assertEqual(tuple(x.db.conn.execute("SELECT guild_id,owner_id FROM sentrix_temp_voice WHERE channel_id=30").fetchone()),(2,8))
    async def test_same_channel_no_side_effect(self):
        x=self.case();await x.event(x.lobby,x.lobby)
        self.assertFalse(x.moves);self.assertFalse(x.created);self.assertFalse(x.db.calls)
    async def test_bot_ignored(self):
        x=self.case();await x.event(None,x.lobby,True)
        self.assertFalse(x.moves);self.assertFalse(x.created);self.assertFalse(x.db.calls)
    async def test_reuse(self):
        x=self.case();await x.event(None,x.lobby)
        self.assertEqual(x.moves,[20]);self.assertFalse(x.created);self.assertEqual(x.db.room_ids(),[20]);self.neighbour(x)
    async def test_move_refusal_keeps_reference(self):
        for kind in (Forbidden,HTTPException):
            with self.subTest(kind=kind):
                x=self.case();x.move_error=kind;await x.event(None,x.lobby)
                self.assertEqual(x.moves,[20]);self.assertFalse(x.created);self.assertEqual(x.db.room_ids(),[20]);self.neighbour(x)
    async def test_cache_miss_fetch_reuses_existing(self):
        x=self.case();x.cache_missing=True;await x.event(None,x.lobby)
        self.assertEqual(x.moves,[20]);self.assertEqual(x.db.room_ids(),[20]);self.assertFalse(x.created)
    async def test_cache_miss_ambiguous_keeps_reference(self):
        for kind in (Forbidden,HTTPException):
            with self.subTest(kind=kind):
                x=self.case();x.cache_missing=True;x.fetch_error=kind;await x.event(None,x.lobby)
                self.assertFalse(x.moves);self.assertFalse(x.created);self.assertEqual(x.db.room_ids(),[20])
    async def test_not_found_replacement(self):
        x=self.case();x.cache_missing=True;x.fetch_error=NotFound;await x.event(None,x.lobby)
        self.assertEqual(x.moves,[40]);self.assertEqual(x.db.room_ids(),[40]);self.assertEqual(len(x.created),1)
        self.assertTrue(x.created[0].permission_calls[0][1]["overwrite"].manage_channels)
    async def test_empty_room_removal(self):
        x=self.case();await x.event(x.room,None)
        self.assertEqual(x.room.deleted,1);self.assertFalse(x.db.room_ids());self.neighbour(x)
    async def test_already_missing_room_removal(self):
        x=self.case();x.room.delete_error=NotFound;await x.event(x.room,None)
        self.assertFalse(x.db.room_ids());self.neighbour(x)
    async def test_failed_cleanup_keeps_row(self):
        for kind in (Forbidden,HTTPException):
            with self.subTest(kind=kind):
                x=self.case();x.room.delete_error=kind;await x.event(x.room,None)
                self.assertEqual(x.room.deleted,0);self.assertEqual(x.db.room_ids(),[20]);self.neighbour(x)
    async def test_nonempty_no_cleanup(self):
        x=self.case();x.room.members=[object()];await x.event(x.room,None)
        self.assertEqual(x.room.deleted,0);self.assertEqual(x.db.room_ids(),[20])
    async def test_nonvoice_current_cache_entry(self):
        x=self.case();x.channels[20]=NS(id=20);await x.event(None,x.lobby)
        self.assertFalse(x.moves);self.assertFalse(x.created);self.assertEqual(x.db.room_ids(),[20])

class ConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    case=Tests.case
    neighbour=Tests.neighbour
    async def test_duplicate_lobby_events_create_once(self):
        x=self.case();x.db.conn.execute("DELETE FROM sentrix_temp_voice WHERE guild_id=1")
        entered=asyncio.Event();release=asyncio.Event()
        async def create(*a,**kw):
            entered.set();await release.wait()
            return await x.create(*a,**kw)
        x.guild.create_voice_channel=create
        first=asyncio.create_task(x.event(None,x.lobby))
        await asyncio.wait_for(entered.wait(),1)
        second=asyncio.create_task(x.event(None,x.lobby))
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(asyncio.gather(first,second),1)
        self.assertEqual(len(x.created),1)
        self.assertEqual(x.db.room_ids(),[40]);self.neighbour(x)

    async def test_lobby_departure_during_lookup_no_move(self):
        x=self.case();entered=asyncio.Event();release=asyncio.Event()
        original=x.db.fetchone
        async def read(q,p):
            if "owner_id" in q:
                entered.set();await release.wait()
            return await original(q,p)
        x.db.fetchone=read
        task=asyncio.create_task(x.event(None,x.lobby))
        await asyncio.wait_for(entered.wait(),1)
        x.member.voice=NS(channel=x.other);release.set()
        await asyncio.wait_for(task,1)
        self.assertEqual(x.moves,[]);self.assertFalse(x.created)
        self.assertEqual(x.db.room_ids(),[20])

    async def test_departure_during_creation_no_move_reference_kept(self):
        x=self.case();x.db.conn.execute("DELETE FROM sentrix_temp_voice WHERE guild_id=1")
        entered=asyncio.Event();release=asyncio.Event()
        async def create(*a,**kw):
            entered.set();await release.wait()
            return await x.create(*a,**kw)
        x.guild.create_voice_channel=create
        task=asyncio.create_task(x.event(None,x.lobby))
        await asyncio.wait_for(entered.wait(),1)
        x.member.voice=None;release.set()
        await asyncio.wait_for(task,1)
        self.assertEqual(x.moves,[]);self.assertEqual(x.db.room_ids(),[40])
        await x.event(None,x.lobby)
        self.assertEqual(x.moves,[40]);self.assertEqual(len(x.created),1)

    async def test_departure_during_fetch_no_move(self):
        x=self.case();x.cache_missing=True
        async def fetch(ident):
            x.member.voice=NS(channel=x.other)
            return await x.fetch_channel(ident)
        x.guild.fetch_channel=fetch
        await x.event(None,x.lobby)
        self.assertFalse(x.moves);self.assertFalse(x.created)
        self.assertEqual(x.db.room_ids(),[20])

    async def test_stale_before_creation_no_creation(self):
        x=self.case();x.db.conn.execute("DELETE FROM sentrix_temp_voice WHERE guild_id=1")
        original=x.db.fetchone
        async def read(q,p):
            if "owner_id" in q:x.member.voice=None
            return await original(q,p)
        x.db.fetchone=read
        await x.event(None,x.lobby)
        self.assertFalse(x.created);self.assertFalse(x.moves)
        self.assertEqual(x.db.room_ids(),[])

    async def test_different_owners_not_serialized(self):
        x=self.case();x.db.conn.execute("DELETE FROM sentrix_temp_voice WHERE guild_id=1")
        entered=asyncio.Event();release=asyncio.Event();created_count=0
        async def create(*a,**kw):
            nonlocal created_count
            created_count+=1
            if created_count==2:entered.set()
            await release.wait()
            return await x.create(*a,**kw)
        x.guild.create_voice_channel=create
        second=NS(id=8,bot=False,guild=x.guild,display_name="Autre",move_to=x.move,voice=NS(channel=x.lobby))
        a=asyncio.create_task(x.event(None,x.lobby))
        b=asyncio.create_task(on_voice_state_update(x.cog,second,NS(channel=None),NS(channel=x.lobby)))
        try:
            await asyncio.wait_for(entered.wait(),1)
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(a,b),1)
        self.assertEqual(len(x.created),2)
        self.assertEqual(x.db.room_ids(),[40,41])
        self.neighbour(x)

    async def test_lock_not_retained_after_event(self):
        x=self.case()
        await x.event(None,x.lobby)
        self.assertEqual(len(x.cog._voicehub_locks),0)
