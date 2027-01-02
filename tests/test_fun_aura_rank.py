"""Exact aura ranking method, synthetic SQLite only."""
from __future__ import annotations
import ast, sqlite3, logging, unittest, random
from pathlib import Path
from types import SimpleNamespace as NS
from datetime import datetime,timezone
SRC=Path(__file__).resolve().parents[1]/"cogs/fun_social.py"
DAY="2026-12-29"
class FixedDate:
    @staticmethod
    def now(tz): return datetime(2026,12,29,tzinfo=timezone.utc)
DDL="CREATE TABLE IF NOT EXISTS fun_aura_daily (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, day TEXT NOT NULL, score INTEGER NOT NULL, PRIMARY KEY (guild_id, user_id, day))"
class DB:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:");self.conn.row_factory=sqlite3.Row
        self.conn.execute(DDL);self.rows=0;self.select=None;self.args=None
        self.drop_target=False;self.ignore_insert=False;self.fail=False
    async def execute(self,sql,args=()):
        if self.fail:raise RuntimeError()
        if self.ignore_insert and sql.startswith("INSERT"):return NS(rowcount=0)
        c=self.conn.execute(sql,args);self.conn.commit();return c
    async def fetchall(self,sql,args=()):
        if self.drop_target:self.conn.execute("DELETE FROM fun_aura_daily WHERE guild_id=1 AND user_id=10 AND day=?",(DAY,))
        cur=self.conn.execute(sql,args)
        result=cur.fetchall();self.rows=len(result);self.select=sql;self.args=args
        return result
def build(db,source=SRC,score=500):
    calls=[]
    def fixed_score(gid,uid,key,limit=100,day=None):
        calls.append(day);return score
    tree=ast.parse(source.read_text())
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="FunSocial")
    method=next(n for n in cls.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="_aura_classement")
    future=next(n for n in tree.body if isinstance(n,ast.ImportFrom) and n.module=="__future__")
    ns={"datetime":FixedDate,"timezone":timezone,"fixed_score":fixed_score,"logger":logging.getLogger("test.aura")}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[future,method],type_ignores=[])),str(source),"exec"),ns)
    return ns["_aura_classement"],calls
class TestAuraRank(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db=DB();self.addCleanup(self.db.conn.close)
        self.target=NS(id=10,display_name="Target")
        self.guild=NS(id=1,get_member=lambda id:NS(display_name=f"Member {id}") if id!=3 else None)
        self.cog=NS(bot=NS(db=self.db))
    def seed(self,rows):self.db.conn.executemany("INSERT INTO fun_aura_daily VALUES (?,?,?,?)",rows);self.db.conn.commit()
    async def run_rank(self,score=500):
        method,calls=build(self.db,score=score)
        result=await method(self.cog,self.guild,self.target)
        return result,calls
    async def test_podium_and_rank_unchanged(self):
        self.seed([(1,1,DAY,999),(1,2,DAY,900),(1,3,DAY,800),(1,4,DAY,700),(1,5,DAY,600)])
        r,_=await self.run_rank()
        self.assertEqual(r,"1. **Member 1** — 999\n2. **Member 2** — 900\n3. **membre parti** — 800\n… Target : **#6** sur 6")
    async def test_top_three_ties_id_ascending(self):
        self.seed([(1,1,DAY,500),(1,2,DAY,500),(1,12,DAY,500)])
        r,_=await self.run_rank()
        self.assertEqual(r,"1. **Member 1** — 500\n2. **Member 2** — 500\n3. **Member 10** — 500")
    async def test_first_member(self):
        r,_=await self.run_rank();self.assertIn("Premier",r)
    async def test_day_and_guild_isolation(self):
        self.seed([(2,1,DAY,9999),(1,2,"2026-12-28",9999),(1,1,DAY,300)])
        r,_=await self.run_rank()
        self.assertEqual(r,"1. **Member 10** — 500\n2. **Member 1** — 300")
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM fun_aura_daily").fetchone()[0],4)
    async def test_transport_max_four_rows(self):
        self.seed([(1,i,DAY,800) for i in range(11,2011)])
        r,_=await self.run_rank()
        self.assertIn("#2001** sur 2001",r)
        self.assertEqual(self.db.rows,4)
    async def test_transport_top_target_only_three(self):
        self.seed([(1,i,DAY,100) for i in range(11,100)])
        r,_=await self.run_rank();self.assertEqual(self.db.rows,3)
        self.assertNotIn("… Target",r)
    async def test_target_deleted_before_read(self):
        self.seed([(1,1,DAY,111),(1,2,DAY,222)])
        self.db.drop_target=True
        r,_=await self.run_rank();self.assertIsNone(r)
    async def test_empty_after_target_deleted(self):
        self.db.drop_target=True;r,_=await self.run_rank();self.assertIsNone(r)
    async def test_stale_score_when_write_not_confirmed(self):
        self.seed([(1,10,DAY,10),(1,1,DAY,300)])
        self.db.ignore_insert=True;r,_=await self.run_rank();self.assertIsNone(r)
    async def test_fixed_score_uses_persisted_day(self):
        _,calls=await self.run_rank();self.assertEqual(calls,[DAY])
    async def test_db_error(self):
        self.db.fail=True;r,_=await self.run_rank();self.assertIsNone(r)
    async def test_many_ties_against_independent_oracle(self):
        rng=random.Random(20261229)
        scores={i:rng.choice([100,500,900]) for i in range(11,411)}
        self.seed([(1,i,DAY,v) for i,v in scores.items()])
        r,_=await self.run_rank()
        scores[10]=500; expected=sorted(scores,key=lambda i:(-scores[i],i))
        lines=[f"{j+1}. **Member {i}** — {scores[i]}" for j,i in enumerate(expected[:3])]
        rank=expected.index(10)+1
        if rank>3:lines.append(f"… Target : **#{rank}** sur {len(scores)}")
        self.assertEqual(r,"\n".join(lines))
