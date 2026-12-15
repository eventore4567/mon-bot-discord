from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cogs.setup_experience_v74 import SentriXSetupV74


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pages", "expected", "reads"),
    [
        (("embeds", "custom_commands", "snippets", "recurring_messages", "automation", "prefixes"),
         ("", "2 commande(s) créée(s)", "2 message(s) enregistré(s)",
          "2 message(s) programmé(s)", "2 règle(s)", "préfixe : `!`"), 1),
        (("levels", "tickets", "economy", "music"),
         ("annonces : salon du message · 2 rôle(s) de récompense",
          "2 panneau(x) · 2 type(s) de ticket", "monnaie : $ crédits", "aucun vocal choisi"), 1),
    ],
)
async def test_resume_charge_la_config_uniquement_si_necessaire(pages, expected, reads):
    async def fetchone(query, params):
        assert params == (42,)
        return ("crédits", "$") if "economy_settings" in query else (2,)

    db = SimpleNamespace(
        get_guild_config=AsyncMock(return_value={"prefix": "!", "level_channel": None}),
        fetchone=AsyncMock(side_effect=fetchone),
    )
    view = SimpleNamespace(guild=SimpleNamespace(id=42), bot=SimpleNamespace(db=db, get_cog=lambda _: None))
    observed = tuple([await SentriXSetupV74._resume_page(view, page, False) for page in pages])
    assert observed == expected
    assert db.get_guild_config.await_count == reads


@pytest.mark.asyncio
async def test_resume_independant_fonctionne_si_la_config_est_indisponible():
    db = SimpleNamespace(get_guild_config=AsyncMock(side_effect=RuntimeError), fetchone=AsyncMock(return_value=(3,)))
    view = SimpleNamespace(guild=SimpleNamespace(id=42), bot=SimpleNamespace(db=db))
    assert await SentriXSetupV74._resume_page(view, "automation", True) == "3 rule(s)"
    assert await SentriXSetupV74._resume_page(view, "prefixes", True) == ""
