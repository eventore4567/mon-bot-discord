"""26/12/2026 (Jayden) : « arrête de mettre des textes moches partout »."""
from __future__ import annotations

import os

import discord
import pytest

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")


def _pied(texte):
    from utils import sentrix_panels as panels

    embed = discord.Embed(title="Titre", description="Contenu")
    embed.set_footer(text=texte)
    rendu = panels.texte_complet(panels.depuis_embed(embed))
    return [ligne for ligne in rendu.splitlines() if ligne.startswith("-# ")]


@pytest.mark.parametrize("decor", [
    "SentriX • Économie · demandé par Jayden",
    "SentriX • Configuration",
    "SentriX Setup • Les changements sensibles restent protégés",
])
def test_un_pied_decoratif_ne_s_affiche_plus(decor):
    assert _pied(decor) == []


def test_un_pied_utile_ne_garde_que_sa_donnee():
    assert _pied("SentriX • Protection active • Expire dans 5 minutes") == ["-# Expire dans 5 minutes"]
    assert _pied("SentriX Core · Page 2/5") == ["-# Page 2/5"]
    # Le pied écrit par un serveur dans son propre embed n'est pas à nous : intact.
    assert _pied("Mon serveur • Bonne année") == ["-# Mon serveur • Bonne année"]


def test_un_journal_n_ajoute_plus_la_marque():
    from utils import wide_logs

    assert wide_logs._trace_footer("message_delete", "SentriX") == ""
    assert wide_logs._trace_footer("message_delete", "SentriX • 09:40") == "09:40"
