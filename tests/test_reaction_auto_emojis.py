"""Réaction automatique : plusieurs emojis, même collés (28/11/2026).

« 👍👎🔥 » tapé sans espace formait UN jeton : Discord refusait la réaction et
SentriX n'en ajoutait aucune.
"""
import os

import pytest

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs.setup_v2_ui import _automation_emoji_valid, decouper_emojis  # noqa: E402


@pytest.mark.parametrize("texte,attendu", [
    ("👍👎🔥", ["👍", "👎", "🔥"]),
    ("👍 👎, 🔥", ["👍", "👎", "🔥"]),
    ("❤️👍🏽🇫🇷", ["❤️", "👍🏽", "🇫🇷"]),
    ("👨‍👩‍👧😀", ["👨‍👩‍👧", "😀"]),
    ("<:nom:123456789012345678>👍", ["<:nom:123456789012345678>", "👍"]),
    ("1️⃣2️⃣", ["1️⃣", "2️⃣"]),
])
def test_plusieurs_emojis_sont_separes(texte, attendu):
    assert decouper_emojis(texte) == attendu


def test_un_mot_n_est_pas_un_emoji():
    assert not any(_automation_emoji_valid(j) for j in decouper_emojis("abc"))
    assert all(_automation_emoji_valid(j) for j in decouper_emojis("👍👎<:nom:123456789012345678>"))
