"""Anti-liens : une virgule n'invente pas de lien (28/11/2026).

Une candidature « je suis actif, pro, impartial » était supprimée par
l'anti-liens : la virgule devant « pro » (une vraie extension) devenait un
point, et « actif.pro » un lien. Seules les extensions qui ne sont jamais des
mots courants déclenchent encore cette règle.
"""
import os

import pytest

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs.automod import LINK_RE, _normalize_link_text  # noqa: E402


def _liens(texte: str) -> list[str]:
    return [m.group(0) for m in LINK_RE.finditer(_normalize_link_text(texte))]


@pytest.mark.parametrize("texte", [
    "7. je suis actif, pro, impartial, respectueux",
    "oui, me voila",
    "je suis là, de rien",
    "c'est bien, ça marche",
    "un jeu fun, live ce soir",
    "merci, info reçue",
    "il est parti, to be continued",
])
def test_une_phrase_avec_des_virgules_n_est_pas_un_lien(texte):
    assert _liens(texte) == [], texte


@pytest.mark.parametrize("texte,attendu", [
    ("exemple ,com", "exemple.com"),
    ("rejoins discord ,gg/abc", "discord.gg/abc"),
    ("va sur monsite , net", "monsite.net"),
])
def test_les_liens_deguises_par_une_virgule_restent_detectes(texte, attendu):
    assert attendu in _liens(texte), texte
