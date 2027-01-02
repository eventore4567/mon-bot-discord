import ast
import copy
import json
import re
import types
import unittest
from pathlib import Path

class Embed:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
    def add_field(self, **kwargs):
        pass
    def set_author(self, **kwargs):
        pass
    def set_footer(self, **kwargs):
        pass
    def set_image(self, **kwargs):
        pass
    def set_thumbnail(self, **kwargs):
        pass

class Panels:
    @staticmethod
    def depuis_embed(value):
        return value
    @staticmethod
    async def envoyer(ctx, value, **kwargs):
        ctx.messages.append(value)

class Embeds:
    @staticmethod
    def error(message):
        return ("error", message)
    @staticmethod
    def warning(title, message):
        return ("warning", title, message)

class Attachment:
    filename = "modèle.json"
    def __init__(self, data):
        self.raw = json.dumps(data).encode()
        self.size = len(self.raw)
    async def read(self):
        return self.raw

class Context:
    def __init__(self):
        self.messages = []
        self.author = types.SimpleNamespace(id=10)
        self.message = None
        self.guild = types.SimpleNamespace(id=11)
    async def send(self, *, view=None, **kwargs):
        if kwargs:
            self.messages.append(("preview", view, kwargs))
        else:
            self.messages.append(("confirmation", view))

def module():
    path = Path(__file__).resolve().parents[1]/"cogs/embed_builder.py"
    parsed = ast.parse(path.read_text())
    names = {"MAX_TITLE", "MAX_DESCRIPTION", "MAX_FIELD_NAME", "MAX_FIELD_VALUE",
             "MAX_FOOTER", "MAX_AUTHOR_NAME", "MAX_TOTAL", "MAX_FIELDS",
             "MAX_BUTTONS", "MAX_CONTENT", "MAX_URL_LEN"}
    nodes = [ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)]
    for n in parsed.body:
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in n.targets):
            nodes.append(n)
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in {"valid_url", "EmbedDraft", "parse_embed_import"}:
            nodes.append(n)
    cls = next(n for n in parsed.body if isinstance(n,ast.ClassDef) and n.name=="EmbedBuilder")
    fn = copy.deepcopy(next(n for n in cls.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="embed_import"))
    fn.decorator_list=[]
    nodes.append(fn)
    ns={"json":json,"discord":types.SimpleNamespace(Embed=Embed, AllowedMentions=types.SimpleNamespace(none=lambda: "no-mentions")),
        "panels":Panels,"embeds":Embeds,
        "EmbedImportConfirmView":lambda cog,uid,draft,name:(uid,draft,name)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),str(path),"exec"),ns)
    async def fake_charge(draft, db, guild_id):
        assert guild_id == 11 and db == "fake-db"
        return {"view": "large-preview"}
    ns["EmbedDraft"].charge = fake_charge
    return ns

class ImportTests(unittest.IsolatedAsyncioTestCase):
    async def inspect(self, data):
        ns=module()
        ctx=Context()
        await ns["embed_import"](types.SimpleNamespace(bot=types.SimpleNamespace(db="fake-db")),ctx,Attachment(data))
        return ctx.messages

    async def rejected(self, data):
        result=await self.inspect(data)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0][0],"error")

    def good(self, **extra):
        return {"_name":"annonce","title":"Bienvenue","description":"Un exemple",
                "fields":[{"name":"Information","value":"Exemple","inline":False}],
                "buttons":[{"label":"Site","emoji":None,"url":"https://example.org","style":"link"}],
                "colour":0x5865F2,"timestamp_enabled":False,**extra}

    async def test_export_roundtrip(self):
        result=await self.inspect(self.good())
        self.assertEqual(result[-1][0],"confirmation")
        self.assertEqual(result[-2], ("preview", "large-preview", {"allowed_mentions":"no-mentions"}))
        uid,d,name=result[-1][1]
        self.assertEqual((uid,name,d.title,d.fields[0]["inline"],d.buttons[0]["url"]),
                         (10,"annonce","Bienvenue",False,"https://example.org"))

    async def test_legacy_optional_fields(self):
        result=await self.inspect({"_name":"ancien","content":"Message simple","fields":None,"buttons":None})
        self.assertEqual(result[-1][0],"confirmation")
        self.assertEqual(result[-1][1][1].content,"Message simple")

    async def test_model_name_type(self):
        await self.rejected(self.good(_name=123))
    async def test_title_type(self):
        await self.rejected(self.good(title=123))
    async def test_fields_not_list(self):
        await self.rejected(self.good(fields={"name":"a","value":"b"}))
    async def test_field_missing_value(self):
        await self.rejected(self.good(fields=[{"name":"Information"}]))
    async def test_field_value_type(self):
        await self.rejected(self.good(fields=[{"name":"Info","value":42}]))
    async def test_too_many_fields(self):
        await self.rejected(self.good(fields=[{"name":"a","value":"b"}]*26))
    async def test_too_many_buttons(self):
        await self.rejected(self.good(buttons=[{"label":"Site","url":"https://example.org"}]*26))
    async def test_missing_button_url(self):
        await self.rejected(self.good(buttons=[{"label":"Site"}]))
    async def test_blank_button_url(self):
        await self.rejected(self.good(buttons=[{"label":"Site","url":"  "}]))
    async def test_button_url_type(self):
        await self.rejected(self.good(buttons=[{"label":"Site","url":123}]))
    async def test_button_label_type(self):
        await self.rejected(self.good(buttons=[{"label":100,"url":"https://example.org"}]))
    async def test_colour_type(self):
        await self.rejected(self.good(colour="bleu"))
    async def test_colour_out_of_range(self):
        await self.rejected(self.good(colour=0x1000000))
    async def test_timestamp_type(self):
        await self.rejected(self.good(timestamp_enabled="false"))
    async def test_invalid_existing_limits(self):
        await self.rejected(self.good(title="x"*257))
    async def test_exact_limits_accepted(self):
        result=await self.inspect(self.good(fields=[{"name":"a","value":"b"}]*25,
                         buttons=[{"label":"Site","url":"https://example.org"}]*25,colour=0))
        self.assertEqual(result[-1][0],"confirmation")
        self.assertEqual(len(result[-1][1][1].fields),25)

if __name__=="__main__":
    unittest.main()
