"""Banc autonome : exécute le corps exact de _process_xp sans importer Discord."""
import ast
import logging
from pathlib import Path
import random
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock


def charger():
    path = Path(__file__).resolve().parents[1] / "cogs/levels.py"
    source = ast.parse(path.read_text())
    cls = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "Levels")
    method = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_process_xp")
    method.args.args[1].annotation = method.args.args[2].annotation = None
    env = dict(random=random, XP_MIN_FALLBACK=10, XP_MAX_FALLBACK=10,
               temporary_boosts=NS(apply_xp_boost=AsyncMock(return_value=(10, None))),
               logger=logging.getLogger("test.niveaux"))
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), env)
    return env["_process_xp"]


class NiveauTests(unittest.IsolatedAsyncioTestCase):
    async def test_annonce_et_role(self):
        methode = charger()
        for mode in ["transport", "ok", "disabled", "no-opt-in", "no-level"]:
            with self.subTest(mode=mode):
                envoi = AsyncMock(side_effect=OSError("transport fictif") if mode == "transport" else None)
                attribuer = AsyncMock()
                cog = NS(bot=NS(db=object()), _send_level_announcement=envoi,
                         _assign_level_role=attribuer,
                         _apply_xp_delta=AsyncMock(return_value=(510, 2, mode != "no-level")))
                msg = NS(guild=NS(id=4), author=NS(id=5), channel=NS())
                settings = {"level_announce_enabled": mode != "disabled",
                            "level_announce_opt_in": mode != "no-opt-in"}
                await methode(cog, msg, settings, None)
                self.assertEqual(envoi.await_count, int(mode in {"transport", "ok"}))
                self.assertEqual(attribuer.await_count, int(mode != "no-level"))
                if mode != "no-level":
                    attribuer.assert_awaited_once_with(msg.guild, msg.author, 2, settings)
                cog._apply_xp_delta.assert_awaited_once_with(4, 5, 10)
