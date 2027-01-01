"""11/12/2026 : la modération IA sanctionnait les membres configurés en bypass.

Jayden : « quand on configure le bypass (admins sans sanction), l'IA ne le prend
pas en compte ». Elle doit suivre la même règle que l'anti-insultes.
"""

import asyncio
from collections import defaultdict, deque
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from cogs.sentrix_ultimate import SentriXUltimate
from utils import ai_service


class _Db:
    def __init__(self, ligne={"enabled": 1, "action": "timeout", "confidence": 0.5}):
        self.ligne = ligne

    async def fetchone(self, sql, params=()):
        return None if "ultimate_modules" in sql else self.ligne


def _cog(automod, db=None):
    bot = SimpleNamespace(db=db or _Db(), get_cog=lambda nom: automod if nom == "Automod" else None)
    cog = SentriXUltimate.__new__(SentriXUltimate)
    cog.bot, cog.ai_busy, cog.ai_appels, cog._module_cache = bot, set(), defaultdict(deque), {}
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


def _analyser(ligne, fois=1, auteurs=1):
    automod = SimpleNamespace(security_filter_applies_to=AsyncMock(return_value=True))
    cog, message = _cog(automod, _Db(ligne)), _message()
    message.author = MagicMock(spec=discord.Member, id=7, mention="<@7>", timeout=AsyncMock())
    reponse = SimpleNamespace(ok=True, text='{"unsafe": true, "confidence": 0.99, "reason": "insulte"}')

    async def jouer():
        for tour in range(fois):
            message.author.id = 100 + tour % auteurs
            await cog._ai_moderate(message)

    with patch.object(ai_service, "generate", AsyncMock(return_value=reponse)) as generate:
        asyncio.run(jouer())
    return message, generate


@pytest.mark.parametrize("ligne", [None, {"enabled": 0, "action": "alert", "confidence": 0.88}])
def test_l_ia_est_toujours_active_sans_reglage(ligne):
    """01/01/2027 Jayden : « activée en permanence », même là où elle avait été coupée."""
    message, _ = _analyser(ligne)
    message.delete.assert_awaited_once()
    message.author.timeout.assert_awaited_once()
    reste = message.author.timeout.await_args.args[0] - discord.utils.utcnow()
    assert timedelta(minutes=9) < reste <= timedelta(minutes=10)


def test_une_action_choisie_est_conservee():
    message, _ = _analyser({"enabled": 1, "action": "alert", "confidence": 0.88})
    message.delete.assert_not_awaited()
    message.author.timeout.assert_not_awaited()


def test_un_compte_n_epuise_pas_les_analyses_du_serveur():
    _, generate = _analyser(None, fois=50)
    assert generate.await_count == 5


def test_un_raid_ne_vide_pas_le_quota_d_ia():
    _, generate = _analyser(None, fois=50, auteurs=50)
    assert generate.await_count == 20
