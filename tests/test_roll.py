import ast
import os
import random
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

def load():
    tree = ast.parse(Path(os.getenv("ROLL_SOURCE", "cogs/utility.py")).read_text())
    node, = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "roll"]
    node.decorator_list = []
    ns = dict(commands=NS(Context=object), panels=NS(envoyer=AsyncMock(), depuis_embed=lambda x:x))
    exec(compile(ast.Module(body=[node], type_ignores=[]), "utility.py", "exec"), ns)
    return ns["roll"], ns["panels"]

class TestRoll(unittest.IsolatedAsyncioTestCase):
    async def run_roll(self, max_args, *, private=False):
        roll, panels = load()
        bot = NS(_embed=AsyncMock(side_effect=lambda guild_id, **data: dict(guild_id=guild_id, **data)))
        ctx = NS(guild=None if private else NS(id=21))
        await roll(bot, ctx, *max_args)
        panels.envoyer.assert_awaited_once()
        return panels.envoyer.await_args.args[1]

    async def test_zero(self):
        msg = await self.run_roll([0])
        self.assertEqual(msg["kind"], "danger")
        self.assertIn("1", msg["description"])

    async def test_negative_in_dm(self):
        msg = await self.run_roll([-4], private=True)
        self.assertIsNone(msg["guild_id"])
        self.assertEqual(msg["kind"], "danger")

    async def test_one(self):
        msg = await self.run_roll([1])
        self.assertEqual(msg["guild_id"], 21)
        self.assertIn("**1** (sur 1)", msg["description"])

    async def test_default(self):
        with patch.object(random, "randint", return_value=73) as draw:
            msg = await self.run_roll([], private=True)
        draw.assert_called_once_with(1, 100)
        self.assertIn("**73** (sur 100)", msg["description"])

    async def test_custom(self):
        with patch.object(random, "randint", return_value=7) as draw:
            msg = await self.run_roll([10])
        draw.assert_called_once_with(1, 10)
        self.assertIn("**7** (sur 10)", msg["description"])
