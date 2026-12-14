"""Bot de raid réinvité après son ban (14/12/2026).

Test Saturn : réinviter un bot banni lève son ban côté Discord (« Membre débanni »
sans modérateur ni raison), et le bot repassait à l'attaque. Demande : « il devrait
rester ban ». Un bot banni par l'anti-nuke est rebanni dès son arrivée.
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs import automod as automod_mod  # noqa: E402

SATURN, SENTRIX = 1580931108109819936, 42


def _cog(raison: str, autorise: bool = False, exempte: bool = False):
    cog = automod_mod.AutoMod.__new__(automod_mod.AutoMod)
    cog.bot = SimpleNamespace(user=SimpleNamespace(id=SENTRIX))
    cog._bot_is_allowlisted = AsyncMock(return_value=autorise)
    cog.is_antinuke_exempt = AsyncMock(return_value=exempte)
    cog._journal_arrivee = AsyncMock()
    vus = {}

    async def audit_logs(**kwargs):
        vus.update(kwargs)
        yield SimpleNamespace(target=SimpleNamespace(id=999), reason=raison, extra=None)
        yield SimpleNamespace(target=SimpleNamespace(id=SATURN), reason=raison, extra=None)

    guild = SimpleNamespace(id=1, audit_logs=audit_logs, ban=AsyncMock())
    membre = SimpleNamespace(id=SATURN, bot=True, guild=guild)
    return cog, guild, membre, vus


def test_bot_banni_par_l_anti_nuke_est_rebanni():
    cog, guild, membre, vus = _cog("AutoMod anti-nuke : Création de salons en rafale")
    assert asyncio.run(cog._bot_rebanni(membre)) is True
    guild.ban.assert_awaited_once()
    assert vus["user"].id == SENTRIX  # seuls les bans de SentriX comptent
    cog._journal_arrivee.assert_awaited_once()


def test_bot_banni_pour_autre_chose_ou_autorise_n_est_pas_rebanni():
    cog, guild, membre, _ = _cog("Ban manuel du staff")
    assert asyncio.run(cog._bot_rebanni(membre)) is False
    cog, guild2, membre, _ = _cog("AutoMod anti-nuke : rafale", autorise=True)
    assert asyncio.run(cog._bot_rebanni(membre)) is False
    guild.ban.assert_not_awaited()
    guild2.ban.assert_not_awaited()


def test_bot_remis_en_confiance_depuis_le_ban_n_est_pas_rebanni():
    """Codex PR 774 : liste blanche anti-nuke ou membre de confiance /setup ajoutés après le ban."""
    cog, guild, membre, _ = _cog("AutoMod anti-nuke : rafale", exempte=True)
    assert asyncio.run(cog._bot_rebanni(membre)) is False
    guild.ban.assert_not_awaited()
