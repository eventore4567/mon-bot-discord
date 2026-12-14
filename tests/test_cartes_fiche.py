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


def test_pas_de_bloc_pseudo_id_en_bas_et_noms_intacts(monkeypatch):
    """Captures du 14/12/2026 : « **Pseudo** / ID : … » répété en bas de chaque carte,
    et le 💬 du nom de salon changé en `<a:sentrix_c_message:…>` brut dans la puce."""
    monkeypatch.setattr(sentrix_emojis, "_RESOLUS", {"sentrix_c_message": "<a:sentrix_c_message:1>", "sentrix_user": "<:sentrix_user:2>"})
    uid = 1355855757991481475
    e = embeds.canonical_log_embed(
        "Message supprimé",
        fields=[("Salon", "<#123456789012345678> · `#💬・général`", False), ("Contenu", "o", False)],
        description=f"**Co/tomioka**\nID : `{uid}`",
    )
    vue = wide_logs.WideLogView(e, "", log_type="message_delete", identity_id=uid, identity_name="Co/tomioka")
    texte = _texte(vue)
    assert "`#💬・général`" in texte
    assert "`#<a:" not in texte
    assert "\n**Co/tomioka**" not in texte and "ID : `" not in texte


def test_depart_roles_sans_nom_en_double():
    import inspect
    from cogs import logs
    src = inspect.getsource(logs.Logs.on_member_remove)
    assert "({role.name})" not in src


def test_boutons_copier_l_id_presents_et_supprime_par_en_mention():
    """14/12/2026 : « mets juste en bas copier l'ID du message, de la personne, accéder
    au salon ; supprimé par même si c'est la même personne, mets son @ »."""
    from utils import log_service
    from cogs import logs
    vue_old = log_service.log_actions(
        ids=[("Copier l'ID de l'auteur", 1355855757991481475), ("Copier l'ID du message", 1355855757991481476)],
        links=[("Accéder au salon", "https://discord.com/channels/1/2")],
    )
    e = embeds.canonical_log_embed("Message supprimé", fields=[("Contenu", "W", False)])
    vue = wide_logs.WideLogView(e, "", old_view=vue_old, log_type="message_delete")
    libelles = []

    def labels(noeud):
        if isinstance(noeud, dict):
            libelles.append(noeud.get("label"))
            for v in noeud.values():
                labels(v)
        elif isinstance(noeud, list):
            for v in noeud:
                labels(v)

    labels(vue.to_components())
    assert "Copier l'ID de l'auteur" in libelles and "Copier l'ID du message" in libelles
    assert logs.Logs._delete_actor_text(None, auteur_id=5) == "<@5>"
    assert "ID" not in logs.Logs._delete_actor_text(SimpleNamespace(id=6, mention="<@6>", display_name="x"))


def test_supprime_par_l_auteur_reste_sur_la_carte():
    """Revue Codex (PR 777) : « Supprimé par <@auteur> » était effacé comme doublon d'identité."""
    uid = 1355855757991481475
    e = embeds.canonical_log_embed("Message supprimé", fields=[
        ("Auteur", f"<@{uid}>", True), ("Supprimé par", f"<@{uid}>", True), ("Contenu", "W", False)])
    texte = _texte(wide_logs.WideLogView(e, "", log_type="message_delete", identity_id=uid, identity_name="Co"))
    assert f"**Supprimé par :** <@{uid}>" in texte


def test_arrivee_sans_phrase_qui_redit_le_titre():
    """14/12/2026 : « Toxic a rejoint le serveur. » répétait « Membre arrivé »."""
    e = embeds.canonical_log_embed("Membre arrivé", fields=[("Membre", "<@111111111111111111>", True)],
                                   description="**Toxic**\nID : `111111111111111111`\n\nToxic a rejoint le serveur.")
    texte = _texte(wide_logs.WideLogView(e, "", log_type="member_join", identity_id=111111111111111111, identity_name="Toxic"))
    assert "a rejoint le serveur" not in texte
