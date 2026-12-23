"""utils/command_refs.py : une commande citée dans un texte doit exister là où le membre la tape.

Avant le 22/10/2026, en « / », les textes affichaient /jeuxjour, /infinit resume ou
/trivia : des commandes absentes du menu.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from utils import command_refs  # noqa: E402

SLASH = SimpleNamespace(interaction=object(), clean_prefix="/")
PREFIXE = SimpleNamespace(interaction=None, clean_prefix="+")


def test_en_slash_le_chemin_publie():
    # /games n'est plus dans le menu (02/11/2026) : le texte garde le « + » qui marche.
    assert command_refs.reference(SLASH, "dailygames", nom_prefixe="jeuxjour") == "+jeuxjour"
    assert command_refs.reference(SLASH, "trivia") == "/play trivia"
    # 23/12/2026 : /duel, qui ne contenait plus que « rps », est rangé dans /play.
    assert command_refs.reference(SLASH, "duel") == "/play duel"
    # 10/11/2026 : +fight a quitté le menu « / » faute d'usage. Le texte bascule
    # tout seul sur le « + » qui marche, au lieu de citer un chemin qui n'existe plus.
    assert command_refs.reference(SLASH, "fight") == "+fight"
    # autodrop n'avait que le « + » jusqu'au 28/10/2026.
    assert command_refs.reference(SLASH, "autodrop", "#salon") == "+autodrop #salon"
    # /counter est revenu dans le menu « / » le 06/11/2026 (configurable en /).
    assert command_refs.reference(SLASH, "infinit resume") == "/counter resume"


def test_en_slash_une_commande_non_publiee_reste_en_plus():
    assert command_refs.reference(SLASH, "alias", "add") == "+alias add"


def test_en_prefixe_le_nom_court_et_le_prefixe_du_serveur():
    assert command_refs.reference(PREFIXE, "dailygames", nom_prefixe="jeuxjour") == "+jeuxjour"
    assert command_refs.reference(SimpleNamespace(interaction=None, clean_prefix="!"), "drop", "1000") == "!drop 1000"
