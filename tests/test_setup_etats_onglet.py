from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from cogs import setup_control_center as setup_ui
from cogs import setup_experience_v74 as v74
from cogs import setup_v2_core as core


@pytest.mark.asyncio
@pytest.mark.parametrize(("tab", "keys"), [
    ("arrivees", ["roles", "welcome", "goodbye", "notifications"]),
    ("protection", ["security"]),
    ("moderation", ["moderation", "logs"]),
    ("fonctions", ["ai", "levels", "economy", "tickets"]),
    ("outils", []),
])
async def test_accueil_charge_uniquement_les_etats_visibles(monkeypatch, tab, keys):
    state = AsyncMock(return_value="disabled")
    monkeypatch.setattr(core, "module_state", state)
    monkeypatch.setattr(v74.language_runtime, "get_language", AsyncMock(return_value="fr"))
    monkeypatch.setattr(v74.v73, "poser_banniere", lambda _: None)
    fetch = AsyncMock(return_value=None)
    bot = SimpleNamespace(db=SimpleNamespace(fetchone=fetch), user=None)
    monkeypatch.setattr(v74.v73, "_thumbnail", lambda _: discord.ui.Thumbnail("https://example.invalid/icon.png"))
    view = SimpleNamespace(
        bot=bot, guild=SimpleNamespace(id=42, name="Test"), backend=SimpleNamespace(category=None),
        _onglet=tab, add_item=Mock(),
        _resume_protection=AsyncMock(return_value={"protegees": 1, "total": 2, "verdict": "test"}),
        _etat_accueil=AsyncMock(return_value=("état", False)),
    )
    await v74.SentriXSetupV74._build_home(view)
    view._resume_protection.assert_awaited_once_with(False)
    view.add_item.assert_called_once()
    assert [a.args[-1] for a in state.await_args_list] == keys
    fetch.assert_not_awaited()
    for a in view._etat_accueil.await_args_list:
        assert a.args[2] == dict.fromkeys(keys, "disabled")


@pytest.mark.asyncio
async def test_lecture_complete_garde_la_liste_et_le_diagnostic(monkeypatch):
    state = AsyncMock(return_value="enabled")
    protections = AsyncMock(return_value=0)
    monkeypatch.setattr(core, "module_state", state)
    monkeypatch.setattr(setup_ui, "security_protections_actives", protections)
    bot = SimpleNamespace(db=SimpleNamespace(fetchone=AsyncMock(return_value=None)))
    result = await setup_ui.module_switch_states(bot, 42)
    assert list(result) == [key for key, _ in setup_ui.MODULE_SWITCHES]
    assert result["security"] == "empty"
    assert result["antispam"] == "not_configured"
    protections.assert_awaited_once_with(bot, 42)
