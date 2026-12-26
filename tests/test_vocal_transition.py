import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock


def load(clock):
    path = Path(__file__).resolve().parents[1] / "cogs/engagement_suite.py"
    fn = next(n for n in ast.walk(ast.parse(path.read_text()))
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "on_voice_state_update")
    fn.decorator_list = []
    for arg in fn.args.args:
        arg.annotation = None
    env = {"time": NS(monotonic=lambda: clock[0])}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), "exec"), env)
    return env[fn.name]


class VoiceTransition(unittest.IsolatedAsyncioTestCase):
    async def test_depart_pendant_ecriture_du_changement(self):
        clock = [40]
        handle = load(clock)
        blocked, release = asyncio.Event(), asyncio.Event()
        async def advance(*args, **kwargs):
            if args[3] == 40:
                blocked.set()
                await release.wait()
        service = NS(_voice_started={(1, 2): 0}, advance_stat=AsyncMock(side_effect=advance))
        member = NS(guild=NS(id=1), id=2, bot=False)
        a, b, outside = NS(channel=10), NS(channel=11), NS(channel=None)
        switch = asyncio.create_task(handle(service, member, a, b))
        try:
            await asyncio.wait_for(blocked.wait(), timeout=1)
            clock[0] = 75
            await handle(service, member, b, outside)
        finally:
            release.set()
            await switch
        self.assertEqual([c.args[3] for c in service.advance_stat.await_args_list], [40, 35])
        self.assertNotIn((1, 2), service._voice_started)

    async def test_le_stockage_ne_decale_pas_le_debut(self):
        clock = [40]
        handle = load(clock)
        async def advance(*args, **kwargs):
            clock[0] = 52
        service = NS(_voice_started={(1, 2): 0}, advance_stat=AsyncMock(side_effect=advance))
        member = NS(guild=NS(id=1), id=2, bot=False)
        await handle(service, member, NS(channel=10), NS(channel=11))
        self.assertEqual(service._voice_started[(1, 2)], 40)
        service.advance_stat.assert_awaited_once_with(1, 2, "voice_seconds", 40, points=1)

    async def test_segment_court_non_compte(self):
        clock = [10]
        handle = load(clock)
        service = NS(_voice_started={(1, 2): 0}, advance_stat=AsyncMock())
        member = NS(guild=NS(id=1), id=2, bot=False)
        await handle(service, member, NS(channel=10), NS(channel=11))
        self.assertEqual(service._voice_started[(1, 2)], 10)
        service.advance_stat.assert_not_awaited()

    async def test_deux_transitions_avant_reponse_du_stockage(self):
        clock = [40]
        handle = load(clock)
        entered, release = asyncio.Event(), asyncio.Event()
        async def advance(*args, **kwargs):
            if args[3] == 40:
                entered.set()
                await release.wait()
        service = NS(_voice_started={(1, 2): 0}, advance_stat=AsyncMock(side_effect=advance))
        member = NS(guild=NS(id=1), id=2, bot=False)
        a, b, c = (NS(channel=i) for i in (10, 11, 12))
        first = asyncio.create_task(handle(service, member, a, b))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            clock[0] = 75
            await handle(service, member, b, c)
            clock[0] = 90
        finally:
            release.set()
            await first
        self.assertEqual([call.args[3] for call in service.advance_stat.await_args_list], [40, 35])
        self.assertEqual(service._voice_started[(1, 2)], 75)

    async def test_nouveau_segment_conserve_en_cas_dechec(self):
        clock = [40]
        handle = load(clock)
        advance = AsyncMock(side_effect=[RuntimeError("stockage fictif indisponible"), None])
        service = NS(_voice_started={(1, 2): 0}, advance_stat=advance)
        member = NS(guild=NS(id=1), id=2, bot=False)
        a, b, outside = NS(channel=10), NS(channel=11), NS(channel=None)
        with self.assertRaisesRegex(RuntimeError, "stockage fictif"):
            await handle(service, member, a, b)
        clock[0] = 75
        await handle(service, member, b, outside)
        self.assertEqual([call.args[3] for call in advance.await_args_list], [40, 35])
        self.assertNotIn((1, 2), service._voice_started)
