"""Regression: retained shop help must not advertise deleted commands.
Runs without Discord or live data; source snippets are exact ASTs.
"""
import ast
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from utils import slash_catalog, unused_commands

ROOT = Path(__file__).resolve().parents[1]
def tree(file):
    return ast.parse((ROOT / file).read_text())

def method(file, name):
    return next(n for n in ast.walk(tree(file))
                if isinstance(n, ast.AsyncFunctionDef) and n.name == name)

class ShopGuideTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sent = []
        async def send(ctx, panel):
            self.sent.append((ctx, panel))
        ns = dict(commands=SimpleNamespace(Context=object), sx_panels=SimpleNamespace(envoyer=send, depuis_embed=lambda v:v),
                  embeds=SimpleNamespace(info=lambda v:v))
        exec(compile(ast.Module(body=[method("cogs/economy.py","_send_shop_setup")],
                                type_ignores=[]), "<guide>", "exec"), ns)
        self.ctx = object()
        await ns["_send_shop_setup"](object(), self.ctx)
        self.guide = self.sent[0][1]

    async def test_sent_once_to_same_context(self):
        self.assertEqual(len(self.sent), 1)
        self.assertIs(self.sent[0][0], self.ctx)

    async def test_no_removed_commands(self):
        for name in unused_commands.SUPPRIMEES_2026_12_23:
            with self.subTest(command=name):
                self.assertNotRegex(self.guide, r"`[+/]" + re.escape(name) + r"(?:[ `])")

    async def test_current_setup_route(self):
        self.assertIn("/setup", self.guide)
        self.assertIn("Économie", self.guide)
        self.assertIn("Boutique", self.guide)

    async def test_actual_available_actions_documented(self):
        for label in ("Ajouter un rôle", "Changer le prix", "Retirer le rôle",
                      "Voir la boutique", "Publier la boutique"):
            with self.subTest(label=label):
                self.assertIn(label, self.guide)

    async def test_published_shop_path_valid(self):
        self.assertIn("aucune commande à taper", self.guide)
        self.assertIn("salon", self.guide)

    def test_removed_commands_not_published(self):
        removed = unused_commands.SUPPRIMEES_2026_12_23
        self.assertEqual(len(removed), 19)
        self.assertFalse(removed.intersection(e.source for e in slash_catalog.CATALOG))

    def test_replacements_still_present(self):
        paths = {e.path for e in slash_catalog.CATALOG}
        for path in ("setup", "leaderboard", "shop panel", "shop view", "level rank"):
            self.assertIn(path, paths)

    def test_actual_setup_controls_and_callbacks(self):
        setup = tree("cogs/setup_experience_v74.py")
        self.assertTrue(any(isinstance(n, ast.Name) and n.id == "EconomySetupView"
                            for n in ast.walk(setup)))
        view = next(n for n in tree("cogs/economy_setup.py").body
                    if isinstance(n, ast.ClassDef) and n.name == "ShopSetupView")
        labels = {n.args[0].value for n in ast.walk(view)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                  and n.func.id == "button" and n.args and isinstance(n.args[0], ast.Constant)}
        self.assertTrue({"Ajouter un rôle","Changer le prix","Retirer le rôle",
                         "Voir la boutique","Publier la boutique"} <= labels)
        callbacks = {n.attr for n in ast.walk(view) if isinstance(n, ast.Attribute)}
        self.assertTrue({"shoprole_remove","shoprole_list"} <= callbacks)

if __name__=="__main__":
    unittest.main()
