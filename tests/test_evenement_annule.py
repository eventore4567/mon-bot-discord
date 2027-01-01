import ast
import sqlite3
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

class EventState(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript("""
          CREATE TABLE events(id INTEGER PRIMARY KEY,guild_id INT,name TEXT,status TEXT,start_at INT);
          CREATE TABLE event_participants(event_id INT,user_id INT,PRIMARY KEY(event_id,user_id));
          INSERT INTO events VALUES(1,8,'Annulé','annule',1),(2,8,'En cours','en_cours',2),
          (3,8,'Prévu','planifie',3),(4,8,'Terminé','termine',0),(5,9,'Autre serveur','planifie',3),
          (6,8,'Recréé','annule',4),(7,8,'Recréé','planifie',5);
        """)
        self.db=db
        async def one(q,p): return db.execute(q,p).fetchone()
        async def all_(q,p): return db.execute(q,p).fetchall()
        async def execute(q,p): return db.execute(q,p)
        self.cog=NS(bot=NS(db=NS(fetchone=one,fetchall=all_,execute=execute)))
        self.ctx=NS(guild=NS(id=8),author=NS(id=30))
        self.send=AsyncMock()
        source=ast.parse(Path('cogs/events.py').read_text())
        nodes=[n for n in ast.walk(source) if isinstance(n,ast.AsyncFunctionDef) and n.name in ('event_join','event_list')]
        for n in nodes: n.decorator_list=[]
        self.ns=dict(commands=NS(Context=object),panels=NS(envoyer=self.send,depuis_embed=lambda e:e),
                     embeds=NS(error=lambda x:x,info=lambda x:x,success=lambda x:x,neutral=lambda t,d:d),
                     command_refs=NS(reference=lambda ctx,cmd:cmd))
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'event-state','exec'),self.ns)

    async def join(self,name):
        await self.ns['event_join'](self.cog,self.ctx,nom=name)
        return self.send.await_args.args[1]

    def registrations(self):
        return [tuple(r) for r in self.db.execute('SELECT * FROM event_participants ORDER BY event_id')]

    async def test_cancelled_cannot_be_joined(self):
        self.assertIn('introuvable',await self.join('Annulé'))
        self.assertEqual(self.registrations(),[])

    async def test_recreated_event_uses_new_id(self):
        await self.join('Recréé')
        self.assertEqual(self.registrations(),[(7,30)])

    async def test_list_only_shows_planned_and_active(self):
        await self.ns['event_list'](self.cog,self.ctx)
        msg=self.send.await_args.args[1]
        self.assertNotIn('Annulé',msg)
        self.assertNotIn('Terminé',msg)
        self.assertNotIn('Autre serveur',msg)
        self.assertLess(msg.index('En cours'),msg.index('Prévu'))
        self.assertEqual(msg.count('Recréé'),1)

    async def test_valid_registration_still_idempotent(self):
        await self.join('Prévu')
        await self.join('Prévu')
        await self.join('En cours')
        self.assertEqual(self.registrations(),[(2,30),(3,30)])

    async def test_finished_and_other_guild_not_joinable(self):
        for name in ('Terminé','Autre serveur'):
            self.assertIn('introuvable',await self.join(name))
        self.assertEqual(self.registrations(),[])
