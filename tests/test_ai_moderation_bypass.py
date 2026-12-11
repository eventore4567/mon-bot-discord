"""11/12/2026 : la modération IA sanctionnait les membres configurés en bypass.

Jayden : « quand on configure le bypass (admins sans sanction), l'IA ne le prend
pas en compte ». Elle doit suivre la même règle que l'anti-insultes.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.sentrix_ultimate import SentriXUltimate
from utils import ai_service


class _Db:
    async def fetchone(self, sql, params=()):
        return {"enabled": 1, "action": "timeout", "confidence": 0.5}


def _cog(automod):
    bot = SimpleNamespace(db=_Db(), get_cog=lambda nom: automod if nom == "Automod" else None)
    cog = SentriXUltimate.__new__(SentriXUltimate)
    cog.bot, cog.ai_busy = bot, set()
    cog._event = AsyncMock()
    cog._security_alert = AsyncMock()
    return cog


def _message():
    auteur = SimpleNamespace(id=7, mention="<@7>", timeout=AsyncMock())
    return SimpleNamespace(
        id=1, content="message suspect", author=auteur, delete=AsyncMock(),
        guild=SimpleNamespace(id=10, owner_id=99), channel=SimpleNamespace(id=20),
    )


def _lancer(applique: bool):
    automod = SimpleNamespace(security_filter_applies_to=AsyncMock(return_value=applique))
    cog, message = _cog(automod), _message()
    reponse = SimpleNamespace(ok=True, text='{"unsafe": true, "confidence": 0.99, "reason": "insulte"}')
    with patch.object(ai_service, "generate", AsyncMock(return_value=reponse)) as generate:
        asyncio.run(cog._ai_moderate(message))
    automod.security_filter_applies_to.assert_awaited_once_with(message, "antiinsult")
    return cog, message, generate


def test_membre_en_bypass_n_est_ni_analyse_ni_sanctionne():
    cog, message, generate = _lancer(applique=False)
    generate.assert_not_awaited()
    message.delete.assert_not_awaited()
    cog._event.assert_not_awaited()
    cog._security_alert.assert_not_awaited()


def test_membre_normal_reste_sanctionne():
    cog, message, generate = _lancer(applique=True)
    generate.assert_awaited_once()
    message.delete.assert_awaited_once()
    cog._security_alert.assert_awaited_once()
