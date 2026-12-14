"""Refonte des cartes de log (14/12/2026) : une fiche, une info par ligne.

Demande : « les cartes sont dégueulasses, trop de trucs, pas d'emojis
personnalisés », « style Raid Protect », « les rôles quand il arrive ».
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402

from utils import embeds, sentrix_emojis, wide_logs  # noqa: E402


def _texte(vue) -> str:
    parts = []

    def walk(item):
        for c in getattr(item, "children", []) or []:
            if isinstance(c, discord.ui.TextDisplay):
                parts.append(c.content)
            else:
                walk(c)

    walk(vue)
    return "\n".join(parts)


def test_carte_ban_est_une_fiche_sans_bruit(monkeypatch):
    monkeypatch.setattr(sentrix_emojis, "_RESOLUS", {"sentrix_admin": "<:sentrix_admin:9>", "sentrix_note": "<:sentrix_note:8>"})
    e = embeds.log_entry("Membre banni", 0, extra={
        "Statut": "Action réussie", "Protection": "Modération", "Date": "<t:1:F>",
        "Membre": "<@4> `4`", "Modérateur": "<@3>", "Raison": "Pub en MP",
    })
    vue = wide_logs.WideLogView(e, "", log_type="member_ban", identity_id=4, identity_name="Pseudo")
    texte = _texte(vue)
    assert "<:sentrix_admin:9> **Modérateur :** <@3>" in texte
    assert "<:sentrix_note:8> **Raison :** Pub en MP" in texte
    for bruit in ("Action réussie", "Protection", "Date"):
        assert bruit not in texte
    assert vue.children[0].accent_colour.value == 0xE24B4A


def test_echec_reste_visible():
    e = embeds.log_entry("Sanction impossible", 0, extra={"Statut": "Échec — ban refusé", "Compte": "<@1>"})
    assert "Échec — ban refusé" in _texte(wide_logs.WideLogView(e, "", log_type="automod", identity_id=1))


def test_contenu_de_message_cite_tel_quel(monkeypatch):
    monkeypatch.setattr(sentrix_emojis, "_RESOLUS", {"sentrix_success": "<:sentrix_success:7>"})
    e = embeds.log_entry("Message supprimé", 0, extra={"Auteur": "<@4>", "Contenu": "bravo ✅"})
    texte = _texte(wide_logs.WideLogView(e, "", log_type="message_delete", identity_id=4))
    assert "bravo ✅" in texte  # le contenu rapporté n'est jamais traduit en icônes


def test_arrivee_montre_les_roles_donnes(monkeypatch):
    from cogs import logs as logs_mod

    monkeypatch.setattr(logs_mod, "ROLES_ARRIVEE_DELAI_S", 0)
    cog = logs_mod.Logs.__new__(logs_mod.Logs)
    cog.bot = SimpleNamespace()
    cog._send = AsyncMock()
    vus = {}
    cog._embed = lambda titre, identity=None, fields=(): vus.setdefault("fields", fields) or MagicMock()
    defaut = SimpleNamespace(id=1, mention="@everyone")
    membre_role = SimpleNamespace(id=20, mention="<@&20>")
    guild = SimpleNamespace(id=1, default_role=defaut)
    membre = SimpleNamespace(
        id=6, bot=True, guild=guild, roles=[defaut, membre_role],
        created_at=discord.utils.utcnow(), joined_at=discord.utils.utcnow(),
    )
    guild.get_member = lambda _i: membre
    asyncio.run(cog.on_member_join(membre))
    assert ("Rôles donnés", "<@&20>", False) in vus["fields"]


def test_contenu_qui_cite_le_membre_reste():
    # Revue Codex : un message qui contient la mention de son auteur ne doit pas disparaître.
    e = embeds.log_entry("Message supprimé", 0, extra={"Auteur": "<@4>", "Contenu": "<@4> salut"})
    assert "salut" in _texte(wide_logs.WideLogView(e, "", log_type="message_delete", identity_id=4))


def test_phrase_du_producteur_gardee_avec_des_champs():
    # Revue Codex : la vérification met score et seuil seulement dans la description.
    e = discord.Embed(title="Vérification", description="<@4> (`4`) — **12.00/20** • seuil **14/20** • **9 signaux**")
    for nom, val in (("Décision", "Refusé"), ("Signal", "Compte récent"), ("Autre", "x")):
        e.add_field(name=nom, value=val)
    texte = _texte(wide_logs.WideLogView(e, "", log_type="verification", identity_id=4))
    assert "12.00/20" in texte and "14/20" in texte
