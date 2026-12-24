"""Le panel public doit respecter le texte administrateur et rester sans blocs automatiques."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest

import discord
from utils.ticket_panel_design import SlimTicketPanel


SOURCE = Path(__file__).resolve().parents[1] / "cogs" / "tickets.py"


def _renderer():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    ticket_class = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Tickets")
    render = next(n for n in ticket_class.body if isinstance(n, ast.AsyncFunctionDef)
                  and n.name == "build_public_panel")
    scope = {
        # 03/12/2026 : le rendu passe aussi l'icône du serveur (miniature par défaut).
        "SlimTicketPanel": lambda panel, icone=None: SlimTicketPanel({"color": 0x7658E8, "banner_enabled": 0, **panel}, icone),
        "language_runtime": SimpleNamespace(
            LANG_FR="fr", LANG_EN="en",
            get_language=lambda *_args: _language()
        ),
        "sx_panels": SimpleNamespace(
            Panneau=lambda **kw: kw,
            avec_composants=lambda panel, view: (panel, view),
        ),
        # 24/12/2026 : reçoit aussi le bot, pour vérifier les emojis choisis.
        "TicketPanelView": lambda panel, types, lang, _bot: (panel, types, lang),
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=[render], type_ignores=[])),
                 str(SOURCE), "exec"), scope)
    return scope["build_public_panel"]


async def _language():
    return "en"  # Simule un ancien serveur configuré en anglais.


class TicketPanelLocalized(unittest.TestCase):
    def test_no_auto_sections_even_with_multiple_categories(self):
        panel = {
            "guild_id": 123, "title": "Centre d'assistance",
            "description": "Bienvenue chez Tomioka et Selimor.",
            "thumbnail_url": None, "image_url": None, "footer_text": None,
        }
        types = [{"name": "Assistance"}, {"name": "Signalement"}]
        renderer = _renderer()
        public, view = asyncio.run(renderer(SimpleNamespace(bot=SimpleNamespace(get_guild=lambda _id: None)), panel, types))
        text = [x.content for x in public.walk_children() if isinstance(x, discord.ui.TextDisplay)]
        self.assertEqual(text, [f"## {panel['title']}\n{panel['description']}"])
        self.assertEqual(view[1], types)

    def test_empty_description_is_preserved_exactly(self):
        panel = {
            "guild_id": 123, "title": "Tickets",
            "description": "", "thumbnail_url": None, "image_url": None, "footer_text": None,
        }
        public, _view = asyncio.run(_renderer()(SimpleNamespace(bot=SimpleNamespace(get_guild=lambda _id: None)), panel, []))
        text = [x.content for x in public.walk_children() if isinstance(x, discord.ui.TextDisplay)]
        self.assertEqual(text, ["## Tickets\n"])

    def test_select_placeholder_follows_configured_language(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        select_class = next(n for n in tree.body if isinstance(n, ast.ClassDef)
                            and n.name == "TicketOpenSelect")
        init = next(n for n in select_class.body if isinstance(n, ast.FunctionDef)
                    and n.name == "__init__")
        placeholders = []
        for node in ast.walk(init):
            if isinstance(node, ast.keyword) and node.arg == "placeholder":
                placeholders.append(node.value)
        self.assertEqual(len(placeholders), 1)
        source = ast.unparse(placeholders[0])
        self.assertIn("Choose a category", source)
        self.assertIn("Choisir une catégorie", source)
        self.assertIn("LANG_EN", source)


if __name__ == "__main__":
    unittest.main()
