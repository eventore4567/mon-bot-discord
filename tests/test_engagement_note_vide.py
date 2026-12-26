import ast
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock


class Embed:
    def __init__(self):
        self.fields = []

    def clear_fields(self):
        self.fields.clear()

    def add_field(self, **field):
        self.fields.append(NS(**field))


class Channel:
    def __init__(self, message):
        self.fetch_message = AsyncMock(return_value=message)


def load():
    path = Path(__file__).resolve().parents[1] / "cogs/engagement_suite.py"
    tree = ast.parse(path.read_text())
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "review_suggestion")
    for a in fn.args.args:
        a.annotation = None
    fn.returns = None
    env = dict(now=lambda: 9, discord=NS(TextChannel=Channel, Embed=Embed,
               Color=NS(green=lambda: 1, red=lambda: 2, blurple=lambda: 3)))
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), "exec"), env)
    return env["review_suggestion"]


class NoteSuggestion(unittest.IsolatedAsyncioTestCase):
    async def test_note_et_champs_existants(self):
        review = load()
        for note in ["", "Nouvelle note"]:
            with self.subTest(note=note):
                embed = Embed()
                embed.add_field(name="Contexte", value="À conserver", inline=True)
                embed.add_field(name="Réponse du staff", value="Ancienne note", inline=False)
                message = NS(embeds=[embed], edit=AsyncMock())
                guild = NS(id=8, get_channel=lambda _: Channel(message))
                current = {"channel_id": 2, "message_id": 3, "staff_note": "Ancienne note"}
                updated = {**current, "staff_note": note}
                db = NS(fetchone=AsyncMock(side_effect=[current, updated]), execute=AsyncMock())
                result = await review(NS(bot=NS(db=db)), guild, 4, "done", note)
                assert result == updated
                assert db.execute.await_args.args[1] == ("done", note, 9, 8, 4)
                message.edit.assert_awaited_once_with(embed=embed)
                expected = [("Contexte", "À conserver", True)]
                if note:
                    expected.append(("Réponse du staff", note, False))
                self.assertEqual([(f.name, f.value, f.inline) for f in embed.fields], expected)

    async def test_panneau_sans_note_preexistante(self):
        review = load()
        fields = [("Auteur", "Membre fictif", True), ("Contexte", "À conserver", False)]
        for note in ["", "Première note"]:
            with self.subTest(note=note):
                embed = Embed()
                for name, value, inline in fields:
                    embed.add_field(name=name, value=value, inline=inline)
                message = NS(embeds=[embed], edit=AsyncMock())
                guild = NS(id=8, get_channel=lambda _: Channel(message))
                current = {"channel_id": 2, "message_id": 3, "staff_note": ""}
                updated = {**current, "staff_note": note}
                db = NS(fetchone=AsyncMock(side_effect=[current, updated]), execute=AsyncMock())
                self.assertEqual(await review(NS(bot=NS(db=db)), guild, 4, "accepted", note), updated)
                expected = fields + ([("Réponse du staff", note, False)] if note else [])
                self.assertEqual([(f.name, f.value, f.inline) for f in embed.fields], expected)
                self.assertEqual(embed.title, "Suggestion #4 — Accepted")
                message.edit.assert_awaited_once_with(embed=embed)
