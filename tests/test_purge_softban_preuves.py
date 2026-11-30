"""30/11/2026 (revue de sécurité) : un membre installé ne doit pas pouvoir
effacer ses propres preuves en écrivant exprès dans le salon piège."""
from datetime import timedelta
from types import SimpleNamespace

import discord

from utils.security_member_bypass import secondes_purge_softban


def test_compte_arrive_a_l_instant_est_purge():
    assert secondes_purge_softban(SimpleNamespace(joined_at=discord.utils.utcnow())) == 86400


def test_membre_installe_garde_ses_messages():
    ancien = discord.utils.utcnow() - timedelta(days=30)
    assert secondes_purge_softban(SimpleNamespace(joined_at=ancien)) == 0


def test_date_d_arrivee_inconnue_ne_purge_rien():
    assert secondes_purge_softban(SimpleNamespace(joined_at=None)) == 0
