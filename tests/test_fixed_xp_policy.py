"""Le gain d'XP automatique reste borné par SentriX.

23/12/2026 : l'utilisateur a demandé de pouvoir régler le gain et le délai depuis le dashboard.
Avant, tout réglage était refusé. Ce qui reste garanti : les anciennes valeurs sans borne encore
en base sont ignorées, et seules des valeurs bornées passent (test_niveaux_remise_a_zero.py)."""
import ast
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs.levels import Levels, XP_MIN_FALLBACK, XP_MAX_FALLBACK


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.asyncio
async def test_old_server_xp_rate_is_ignored():
    cog = Levels.__new__(Levels)
    cog.bot = SimpleNamespace(db=SimpleNamespace())
    cog._apply_xp_delta = AsyncMock(return_value=(100, 1, False))
    message = SimpleNamespace(
        guild=SimpleNamespace(id=55),
        author=SimpleNamespace(id=77),
    )
    # Old per-guild values must not allow huge rewards or zero cooldown.
    old_settings = {"xp_min": 5000, "xp_max": 5000, "xp_cooldown": 0}
    old_config = {"xp_multiplier": 5}
    with (
        patch("cogs.levels.random.randint", return_value=XP_MIN_FALLBACK) as randint,
        patch("cogs.levels.temporary_boosts.apply_xp_boost", new_callable=AsyncMock, return_value=(XP_MIN_FALLBACK, None)),
    ):
        await cog._process_xp(message, old_settings, old_config)
    randint.assert_called_once_with(XP_MIN_FALLBACK, XP_MAX_FALLBACK)
    cog._apply_xp_delta.assert_awaited_once_with(55, 77, XP_MIN_FALLBACK)


def test_no_amount_selector_in_stats_config():
    source = (ROOT / "cogs/levels.py").read_text(encoding="utf-8")
    ast.parse(source)
    assert "class StatsXPModal" not in source
    assert 'custom_id="cfg:edit_xp"' not in source
    # 23/12/2026 : montants et délai passent par bareme(), qui borne le réglage du serveur.
    assert "gained = random.randint(*levels_service.bareme(settings)[:2])" in source
    assert "cooldown = levels_service.bareme(settings)[2]" in source


def test_dashboard_only_accepts_bounded_rates():
    source = (ROOT / "web/dashboard_api_community.py").read_text(encoding="utf-8")
    ast.parse(source)
    # 23/12/2026 : le réglage est accepté, mais borné ; le multiplicateur n'existe toujours pas.
    assert '_int(payload.get("xp_max"), 1, levels_service.XP_GAIN_MAX' in source
    assert "levels_service.XP_DELAI_MIN, levels_service.XP_DELAI_MAX" in source
    assert "xp_multiplier" not in source


def test_dashboard_has_no_free_multiplier():
    source = (ROOT / "web/dashboard_ui/js/35_community.js").read_text(encoding="utf-8")
    # 23/12/2026 : minimum, maximum et délai sont de retour, bornés dès la saisie.
    assert 'id="lvXpMax" type="number" min="1" max="100"' in source
    assert 'id="lvXpDelay" type="number" min="10" max="3600"' in source
    assert "field('Multiplicateur XP'" not in source
