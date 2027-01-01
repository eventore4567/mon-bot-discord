import ast
import random
import sqlite3
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

class HTTPException(Exception):
    pass

class NotFound(HTTPException):
    def __init__(self, code=10008):
        self.code = code

class DB:
    def __init__(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE giveaways(id INTEGER PRIMARY KEY, guild_id INT, channel_id INT,
            message_id INT, status TEXT, winners_count INT, bonus_role_id INT,
            bonus_entries INT, prize TEXT, winners TEXT);
            CREATE TABLE giveaway_entries(giveaway_id INT,user_id INT);
            INSERT INTO giveaways VALUES (1,2,3,4,'actif',1,NULL,2,'Ancien',NULL);
            INSERT INTO giveaways VALUES (9,2,3,10,'actif',1,NULL,2,'Nouveau',NULL);
            INSERT INTO giveaway_entries VALUES (1,5),(9,7);
        """)
    async def fetchone(self,q,args):
        return self.conn.execute(q,args).fetchone()
    async def fetchall(self,q,args):
        return self.conn.execute(q,args).fetchall()
    async def get_design_settings(self,*args):
        return {}
    async def execute(self,q,args):
        cur = self.conn.execute(q,args)
        self.conn.commit()
        return cur

def setup():
    t=ast.parse(Path('cogs/events.py').read_text())
    nodes=[n for n in ast.walk(t) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))
           and n.name in ('weighted_draw','end_giveaway','giveaway_end')]
    for n in nodes:
        n.decorator_list=[]
    send=AsyncMock()
    embed=lambda **kw:NS(**kw)
    scope=dict(random=random, commands=NS(Context=object), discord=NS(HTTPException=HTTPException,NotFound=NotFound,
          Color=NS(dark_grey=lambda:0)), panels=NS(envoyer=send,depuis_embed=lambda e:e),
          embeds=NS(success=lambda s:s,error=lambda s:s),
          design_system=NS(CATEGORY_STYLES={'giveaways':{'emoji':'','colour':0}},
                           COLORS=NS(success=1,warning=2),create_embed=embed))
    exec(compile(ast.Module(body=nodes,type_ignores=[]),'events-extract','exec'),scope)
    msg=NS(embeds=[NS()],edit=AsyncMock())
    channel=NS(fetch_message=AsyncMock(return_value=msg))
    guild=NS(get_channel=lambda i:channel)
    db=DB()
    cog=NS(bot=NS(db=db,get_guild=lambda i:guild))
    cog.end_giveaway=lambda i:scope['end_giveaway'](cog,i)
    return NS(db=db,cog=cog,channel=channel,guild=guild,send=send,msg=msg,manual=scope['giveaway_end'])

def row(s,i=1):
    return tuple(s.db.conn.execute('SELECT status,winners FROM giveaways WHERE id=?',(i,)).fetchone())

class GiveawayPanel(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.s=setup()
        self.addCleanup(self.s.db.conn.close)
    async def test_deleted_panel_never_draws(self):
        s=self.s
        s.channel.fetch_message.side_effect=NotFound()
        await s.cog.end_giveaway(1)
        self.assertEqual(row(s),('annule',None))
        self.assertEqual(row(s,9),('actif',None))
        s.send.assert_not_awaited()

    async def test_transient_error_leaves_active(self):
        s=self.s
        s.channel.fetch_message.side_effect=HTTPException()
        await s.cog.end_giveaway(1)
        self.assertEqual(row(s),('actif',None))
        s.send.assert_not_awaited()

    async def test_channel_not_cached_leaves_active(self):
        s=self.s
        s.guild.get_channel=lambda i:None
        await s.cog.end_giveaway(1)
        self.assertEqual(row(s),('actif',None))
        s.send.assert_not_awaited()

    async def test_valid_panel_draws_and_edits(self):
        s=self.s
        await s.cog.end_giveaway(1)
        self.assertEqual(row(s),('termine','5'))
        self.assertIn('<@5>',s.send.await_args.args[1].description)
        s.msg.edit.assert_awaited_once()

    async def test_empty_panel_keeps_existing_announcement(self):
        s=self.s
        s.db.conn.execute('DELETE FROM giveaway_entries WHERE giveaway_id=1')
        await s.cog.end_giveaway(1)
        self.assertEqual(row(s),('termine',None))
        self.assertIn("personne n'a participé",s.send.await_args.args[1].description)

    async def test_cancelled_while_fetching_is_not_finalized(self):
        s=self.s
        async def cancel(*args):
            await s.db.execute("UPDATE giveaways SET status='annule' WHERE id=?",(1,))
            return s.msg
        s.channel.fetch_message.side_effect=cancel
        await s.cog.end_giveaway(1)
        self.assertEqual(row(s),('annule',None))
        s.send.assert_not_awaited()

    async def test_manual_not_false_success(self):
        s=self.s
        s.channel.fetch_message.side_effect=NotFound()
        await s.manual(s.cog,NS(),'4')
        s.send.assert_awaited_once()
        self.assertIn('supprimé',s.send.await_args.args[1])

    async def test_other_not_found_is_not_proof_of_deleted_message(self):
        s=self.s
        s.channel.fetch_message.side_effect=NotFound(10003)
        await s.cog.end_giveaway(1)
        self.assertEqual(row(s),('actif',None))
        s.send.assert_not_awaited()

    async def test_replacement_panel_can_still_draw(self):
        s=self.s
        async def fetch(message_id):
            if message_id == 4:
                raise NotFound()
            return s.msg
        s.channel.fetch_message.side_effect=fetch
        await s.cog.end_giveaway(1)
        await s.cog.end_giveaway(9)
        self.assertEqual(row(s),('annule',None))
        self.assertEqual(row(s,9),('termine','7'))
        s.send.assert_awaited_once()
        self.assertIn('<@7>',s.send.await_args.args[1].description)

    async def test_two_overlapping_finalizations_send_once(self):
        import asyncio
        s=self.s
        gate=asyncio.Event()
        seen=0
        fetchone = s.db.fetchone
        async def concurrent_read(*args):
            nonlocal seen
            value = await fetchone(*args)
            seen += 1
            if seen == 2:
                gate.set()
            await gate.wait()
            return value
        s.db.fetchone = concurrent_read
        await asyncio.wait_for(asyncio.gather(s.cog.end_giveaway(1),s.cog.end_giveaway(1)),timeout=0.5)
        self.assertEqual(row(s),('termine','5'))
        s.send.assert_awaited_once()
