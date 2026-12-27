"""Check V2 publication receipts, with fictional records and fake Discord.
Expected repaired behavior, no real lottery, user data, payout or network.
"""
import ast, json, logging, sqlite3, time, unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
ROOT=Path(__file__).parents[1]
src=ast.parse((ROOT/"cogs/giveaway_v2.py").read_text())
cls=next(n for n in src.body if isinstance(n,ast.ClassDef) and n.name=="GiveawayV2")
schema=next(n.value for n in src.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="SCHEMA" for t in n.targets))
class HTTP(Exception): pass
class Missing(HTTP): pass
class Forbidden(HTTP): pass

class Scene:
    def __init__(self,mode,existing=True,kind="reroll"):
        self.mode=mode
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        for q in ast.literal_eval(schema): self.db.execute(q)
        self.db.execute("INSERT INTO giveaways_v2(id,guild_id,channel_id,message_id,prize,end_at,created_by,created_at,status,winners_json,result_message_id) VALUES(1,10,99,11,'Fictif',0,1,0,?,?,?)",("termine" if kind=="reroll" else "actif","[101]" if kind=="reroll" else "[]",21 if existing else None))
        self.db.execute("INSERT INTO giveaways_v2(id,guild_id,channel_id,message_id,prize,end_at,created_by,created_at,status,winners_json,result_message_id) VALUES(2,20,99,12,'Autre',0,1,0,'termine','[303]',40)")
        self.db.commit()
        self.live={21:[101]} if existing and mode!="missing" else {}
        self.ops=[]
        self.responses=[]
        self.panel=NS(embeds=[],edit=AsyncMock())
        async def execute(q,p):
            if "SET result_message_id=" in q:
                self.ops.append("reference")
                if mode=="write_before": raise OSError("write refused")
                if mode=="rowcount_zero": return NS(rowcount=0)
                if mode=="unknown_no_write": return NS(rowcount=-1)
                cur=self.db.execute(q,p);self.db.commit()
                if mode=="write_after": raise OSError("receipt lost after commit")
                if mode=="unknown_commit": return NS(rowcount=-1)
                return cur
            self.ops.append("draw")
            if mode=="draw_before": raise OSError("write refused")
            if mode=="draw_race":
                self.db.execute("UPDATE giveaways_v2 SET winners_json='[303]' WHERE id=1")
                self.db.commit()
            c=self.db.execute(q,p);self.db.commit()
            if mode=="draw_after": raise OSError("receipt lost")
            return c
        async def fetchone(q,p): return self.db.execute(q,p).fetchone()
        async def fetchall(q,p): return self.db.execute(q,p).fetchall()
        async def fetched(i):
            self.ops.append(f"fetch:{i}")
            if i==11:
                if mode=="new_result_before_announcement":
                    self.db.execute("UPDATE giveaways_v2 SET winners_json='[303]' WHERE id=1")
                    self.db.commit()
                return self.panel
            if mode=="fetch_forbidden": raise Forbidden()
            if mode=="fetch_http": raise HTTP()
            if i not in self.live: raise Missing()
            async def edit(*,view):
                self.ops.append(f"edit:{i}")
                if mode=="edit_forbidden": raise Forbidden()
                self.live[i]=view
                if mode=="new_result_during_edit":
                    self.db.execute("UPDATE giveaways_v2 SET winners_json='[303]' WHERE id=1")
                    self.db.commit()
                if mode=="edit_lost": raise HTTP()
            return NS(id=i,edit=edit)
        async def new(*,view):
            self.ops.append("send")
            if mode=="send_before": raise HTTP()
            i=22
            self.live[i]=view
            if mode=="new_reference_during_send":
                self.db.execute("UPDATE giveaways_v2 SET result_message_id=23 WHERE id=1")
                self.db.commit()
                self.live[23]=[202]
            if mode=="send_after": raise HTTP()
            return NS(id=i)
        self.channel=NS(fetch_message=fetched,send=new)
        self.guild=NS(id=10,owner_id=1,get_channel=lambda i:None if mode=="no_channel" else self.channel)
        self.ctx=NS(guild=self.guild,send=AsyncMock(side_effect=lambda txt:self.responses.append(txt)),interaction=None)
        async def text(ctx,txt,**kw): self.responses.append(txt)
        self.panels=NS(editer=AsyncMock(),texte_court=text)
        self.cog=NS(bot=NS(db=NS(execute=execute,fetchone=fetchone,fetchall=fetchall),get_guild=lambda _:self.guild),
                    _eligible_pool=AsyncMock(return_value=[(202,1)]),public_panel_from_row=AsyncMock())
        env=dict(discord=NS(NotFound=Missing,Forbidden=Forbidden,HTTPException=HTTP,Message=object),
                 commands=NS(Context=object),json=json,logger=Mock(),panels=self.panels,time=time,
                 GiveawayResultView=lambda _s,_r,w:list(w),_ids=json.loads,
                 _weighted_unique=lambda pool,count:[uid for uid,w in pool][:count])
        nodes=[n for n in cls.body if isinstance(n,ast.AsyncFunctionDef) and n.name in {"_upsert_result_announcement","finish","handle_end","handle_reroll","check_ends"}]
        for n in nodes: n.decorator_list=[]
        self.cog._schema_ready=True
        btn_cls=next(n for n in src.body if isinstance(n,ast.ClassDef) and n.name=="GiveawayResultView")
        btn=next(n for n in btn_cls.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="reroll")
        nodes.append(btn)
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0),*nodes],type_ignores=[])),"<exact>","exec"),env)
        for n in nodes:
            if n.name!="reroll": setattr(self.cog,n.name,env[n.name].__get__(self.cog))
        self.button=NS(cog=self.cog,giveaway_id=1)
        self.button.reroll=env["reroll"].__get__(self.button)
        self.interaction=NS(guild=self.guild,user=NS(id=1,guild_permissions=NS(administrator=False)),
            response=NS(defer=AsyncMock(),send_message=AsyncMock(side_effect=lambda txt,**kw:self.responses.append(txt))),
            followup=NS(send=AsyncMock(side_effect=lambda txt,**kw:self.responses.append(txt))))

    def actual(self, error):
        row=self.db.execute("SELECT status,winners_json,result_message_id FROM giveaways_v2 WHERE id=1").fetchone()
        neighbor=self.db.execute("SELECT status,winners_json,result_message_id FROM giveaways_v2 WHERE id=2").fetchone()
        assert tuple(neighbor)==("termine","[303]",40)
        return dict(status=row[0],winners=json.loads(row[1]),reference=row[2],live=self.live,send=self.ops.count("send"),draw=self.ops.count("draw"),response=bool(self.responses),partial=any("annonce n'est pas confirmée" in r for r in self.responses),exception=error,ops=self.ops)

class Receipts(unittest.IsolatedAsyncioTestCase):
    async def test_observe_receipts(self):
        # (mode, old_result_exists, ref_after, live_after, sends, partial)
        cases=[
            ("normal",True,21,{21:[202]},0,False),
            ("missing",True,22,{22:[202]},1,False),
            ("fetch_forbidden",True,21,{21:[101]},0,True),
            ("fetch_http",True,21,{21:[101]},0,True),
            ("edit_forbidden",True,21,{21:[101]},0,True),
            ("edit_lost",True,21,{21:[202]},0,True),
            ("no_channel",True,21,{21:[101]},0,True),
            ("normal",False,22,{22:[202]},1,False),
            ("no_channel",False,None,{},0,True),
            ("send_before",False,None,{},1,True),
            ("send_after",False,None,{22:[202]},1,True),
            ("write_before",False,None,{22:[202]},1,True),
            ("write_after",False,22,{22:[202]},1,True),
            ("rowcount_zero",False,None,{22:[202]},1,True),
            ("unknown_no_write",False,None,{22:[202]},1,True),
            ("unknown_commit",False,22,{22:[202]},1,False),
        ]
        for kind in ("reroll","finish"):
            for mode,existing,ref,live,sends,partial in cases:
                # historical result belongs to finished rows, never force one into active fixture.
                if kind=="finish" and existing: continue
                with self.subTest(kind=kind,mode=mode,existing=existing):
                    s=Scene(mode,existing,kind)
                    try:
                        error=None
                        try:
                            if kind=="reroll": await s.cog.handle_reroll(s.ctx,11)
                            else: await s.cog.handle_end(s.ctx,11)
                        except (HTTP,OSError) as exc: error=type(exc).__name__
                        a=s.actual(error)
                        print(kind,mode,existing,a,flush=True)
                        self.assertEqual((a["status"],a["winners"],a["reference"],a["live"],a["send"],a["draw"],a["response"],a["partial"],a["exception"]),("termine",[202],ref,live,sends,1,True,partial,None))
                    finally: s.db.close()
    async def test_button_observations(self):
        for mode,existing,ref,live,sends,partial in (
            ("normal",True,21,{21:[202]},0,False),
            ("edit_lost",True,21,{21:[202]},0,True),
            ("send_after",False,None,{22:[202]},1,True),
            ("rowcount_zero",False,None,{22:[202]},1,True)):
            with self.subTest(mode=mode):
                s=Scene(mode,existing)
                try:
                    error=None
                    try: await s.button.reroll(s.interaction)
                    except (HTTP,OSError) as exc: error=type(exc).__name__
                    a=s.actual(error);print("button",mode,a,flush=True)
                    self.assertEqual((a["status"],a["winners"],a["reference"],a["live"],a["send"],a["draw"],a["response"],a["partial"],a["exception"]),("termine",[202],ref,live,sends,1,True,partial,None))
                    s.interaction.response.defer.assert_awaited_once()
                finally: s.db.close()
        s=Scene("normal",True)
        try:
            s.interaction.user.id=2
            await s.button.reroll(s.interaction)
            a=s.actual(None);print("button denied",a,flush=True)
            self.assertEqual((a["winners"],a["reference"],a["send"],a["draw"]),([101],21,0,0))
            s.interaction.response.defer.assert_not_awaited()
        finally: s.db.close()

    async def test_automatic_no_redraw_after_delivery_failure(self):
        for mode in ("send_before","send_after"):
            with self.subTest(mode=mode):
                s=Scene(mode,False,"finish")
                try:
                    await s.cog.check_ends()
                    await s.cog.check_ends()
                    a=s.actual(None);print("automatic",mode,a,flush=True)
                    self.assertEqual((a["status"],a["winners"],a["reference"],a["send"],a["draw"]),("termine",[202],None,1,1))
                finally: s.db.close()

    async def test_result_and_reference_changed(self):
        for mode,existing,winners,ref,live,sends in (
            ("new_result_before_announcement",True,[303],21,{21:[101]},0),
            ("new_result_during_edit",True,[303],21,{21:[202]},0),
            ("new_reference_during_send",False,[202],23,{22:[202],23:[202]},1),
        ):
            with self.subTest(mode=mode):
                s=Scene(mode,existing)
                try:
                    await s.cog.handle_reroll(s.ctx,11)
                    a=s.actual(None);print("race",mode,a,flush=True)
                    self.assertEqual((a["winners"],a["reference"],a["live"],a["send"],a["draw"],a["partial"]),(winners,ref,live,sends,1,True))
                finally: s.db.close()

    async def test_unconfirmed_draw_never_publishes(self):
        for mode,winners in (("draw_before",[101]),("draw_after",[202]),("draw_race",[303])):
            with self.subTest(mode=mode):
                s=Scene(mode,True)
                try:
                    error=None
                    try: await s.button.reroll(s.interaction)
                    except OSError as exc: error=type(exc).__name__
                    a=s.actual(error);print("draw",mode,a,flush=True)
                    self.assertEqual((a["winners"],a["reference"],a["live"],a["draw"],a["send"],a["exception"]),(winners,21,{21:[101]},1,0,None))
                    self.assertNotIn("fetch:11",a["ops"])
                    self.assertIn("Le tirage n'a pas pu être confirmé",s.responses[-1])
                finally: s.db.close()

if __name__=="__main__": unittest.main()
