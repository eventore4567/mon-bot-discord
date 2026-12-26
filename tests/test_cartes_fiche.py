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
    # 20/12/2026 (« trop de trucs collés ») : plus d'icône devant chaque ligne.
    assert "\n**Modérateur :** <@3>" in texte and "<:sentrix_admin:9>" not in texte
    assert "\n**Raison :** Pub en MP" in texte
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


# 20/12/2026, trois captures : « trop de trucs collés, trop moche, trop de trucs inutiles ».
SALON, CATEGORIE, MEMBRE = 222222222222222222, 333333333333333333, 1427641693947166761


def _libelles(vue) -> list[str]:
    return [getattr(getattr(b, "item", b), "label", None) for rangee in vue.walk_children()
            if isinstance(rangee, discord.ui.ActionRow) for b in rangee.children]


def test_salon_modifie_ne_repete_pas_le_salon():
    from utils import log_service

    boutons = log_service.log_actions(
        ids=[("Copier l'ID du salon", SALON), ("Copier l'ID du responsable", MEMBRE)],
        links=[("Accéder au salon", "https://discord.com/channels/1/2")],
    )
    e = embeds.canonical_log_embed("Salon modifié", fields=[
        ("Salon", f"<#{SALON}>", True), ("Emplacement", f"textuel <#{SALON}> dans <#{CATEGORIE}>", False),
        ("Nom", "`a` → `b`", False), ("Responsable", f"<@{MEMBRE}>", True)])
    vue = wide_logs.WideLogView(e, "", boutons, log_type="channel_update", identity_id=SALON)
    texte = _texte(vue)
    assert texte.count(f"<#{SALON}>") == 1 and f"**Catégorie :** <#{CATEGORIE}>" in texte
    assert "`a` → `b`" in texte and f"**Responsable :** <@{MEMBRE}>" in texte
    assert _libelles(vue) == ["Accéder au salon"]


def test_salon_supprime_garde_son_nom_et_son_id():
    from utils import log_service

    boutons = log_service.log_actions(ids=[("Copier l'ID du salon", SALON)])
    e = embeds.canonical_log_embed("Salon supprimé", fields=[
        ("Salon", "`général`", True), ("Emplacement", f"textuel **général** dans <#{CATEGORIE}>", False)])
    vue = wide_logs.WideLogView(e, "", boutons, log_type="channel_delete", identity_id=SALON)
    assert "**Salon :** **général**" in _texte(vue)
    assert _libelles(vue) == ["Copier l'ID du salon"]


def test_carte_automod_dit_chaque_chose_une_fois():
    from utils import automod_incident_card

    champs, _ = automod_incident_card.champs(
        filter_name="antilink", reason="Lien interdit : mode anti-liens strict actif.", guild_id=1,
        channel_id=SALON, message_id=5, created_at=1790000000, contenu="https://evil.example/a.gif",
        deleted=1, deleted_ok=True, action=None, duree_s=None, infractions=1, spam_stage=0,
        memoire="3e incident AutoMod en 30 j · 3 sanctions en 30 j · sur le serveur depuis 5 j", ref="SX-T")
    e = embeds.canonical_log_embed("Lien bloqué", fields=[(k, v, False) for k, v in champs.items()])
    texte = _texte(wide_logs.WideLogView(e, "", log_type="automod", identity_id=MEMBRE))
    for utile in ("Message supprimé", "mode anti-liens strict", "evil[.]example/a.gif", "3 sanctions en 30 j"):
        assert utile in texte
    for bruit in ("Règle", "Élément détecté", "Infractions", "ouvrir", "sur le serveur depuis"):
        assert bruit not in texte


def test_element_detecte_reste_quand_rien_d_autre_ne_le_dit():
    # Blocage par Discord : pas de motif, la règle et le mot détecté sont la seule raison.
    e = embeds.canonical_log_embed("Message bloqué", fields=[
        ("Statut", "Message bloqué par Discord", False), ("Règle", "Insultes", False),
        ("Élément détecté", "`mot`", False), ("Contenu", "> un mot", False)])
    texte = _texte(wide_logs.WideLogView(e, "", log_type="automod", identity_id=MEMBRE))
    assert "**Règle :** Insultes" in texte and "**Élément détecté :** `mot`" in texte


def test_ticket_ouvert_tient_en_quelques_lignes():
    e = discord.Embed(title="📬 Ticket ouvert")
    for nom, valeur in (("🎟️ Ticket", "#103"), ("Ouvert par", f"<@{MEMBRE}>\n`{MEMBRE}`"),
                        ("📌 Salon", f"#candidature · <#{SALON}>"), ("Type", "Recrutement"),
                        ("🕒 Ouvert", "<t:1790000000:F>"), ("🔖 Référence", "`TK-0103-84`")):
        e.add_field(name=nom, value=valeur)
    vue = wide_logs.WideLogView(e, "", log_type="ticket_open", identity_id=MEMBRE, identity_name="uhqlol")
    assert _texte(vue).splitlines() == [
        "### Ticket ouvert · #103", f"<@{MEMBRE}> a ouvert un ticket.",
        f"**Salon :** <#{SALON}>", "**Type :** Recrutement", "-# TK-0103-84",  # 26/12/2026 : sans la marque
    ]


def test_seul_le_sujet_ecrit_par_sentrix_est_ignore():
    """Revue de sécurité : un sujet de ticket imité par le staff doit rester journalisé."""
    from cogs import community_v31, logs

    BOT, sujet = 99, community_v31.ticket_topic(103, None)

    def salon(texte):
        return SimpleNamespace(id=SALON, name="t", type=discord.ChannelType.text, topic=texte, category_id=None,
                               slowmode_delay=0, overwrites={}, guild=SimpleNamespace(id=1))

    def cartes(auteur_id, sujet_audit=sujet):
        cog = logs.Logs.__new__(logs.Logs)
        cog.bot, cog._send = SimpleNamespace(user=SimpleNamespace(id=BOT)), AsyncMock()

        async def audit(_guild, _action, _cible, extra_match=None):
            entree = SimpleNamespace(id=1, changes=SimpleNamespace(after=SimpleNamespace(topic=sujet_audit)))
            if auteur_id is None or (extra_match and not extra_match(entree)):
                return None, None
            return SimpleNamespace(id=auteur_id), entree

        cog._audit_actor = audit
        asyncio.run(cog.on_guild_channel_update(salon(None), salon(sujet)))
        return cog._send.await_count

    assert cartes(BOT) == 0
    assert cartes(5) == 1  # un modérateur imite le sujet
    assert cartes(None) == 1  # journal d'audit illisible
    assert cartes(BOT, "autre sujet") == 1  # SentriX a écrit autre chose juste avant


def test_salon_cree_sans_id_d_identite_garde_sa_mention():
    """Revue Codex PR 791 : « Salon » n'a que le nom brut, la mention est dans « Emplacement »."""
    e = embeds.canonical_log_embed("Salon créé", fields=[
        ("Salon", "`vocal`", True), ("Type", "voice", True),
        ("Emplacement", f"vocal <#{SALON}> dans <#{CATEGORIE}>", False), ("Responsable", f"<@{MEMBRE}>", True)])
    texte = _texte(wide_logs.WideLogView(e, "", log_type="channel_create"))
    assert texte.count(f"<#{SALON}>") == 1 and f"**Catégorie :** <#{CATEGORIE}>" in texte


def test_deux_boutons_du_meme_id_ne_font_pas_refuser_la_carte():
    """21/12/2026, production : « Component custom id cannot be duplicated », log perdu."""
    from utils import log_service

    boutons = log_service.log_actions(ids=[
        ("Copier l'ID du membre", MEMBRE), ("Copier l'ID de l'auteur", MEMBRE), ("Copier l'ID du salon", SALON)])
    e = embeds.canonical_log_embed("Membre déconnecté", fields=[("Membre", f"<@{MEMBRE}>", True)])
    vue = wide_logs.WideLogView(e, "", boutons, log_type="voice_state", identity_id=MEMBRE)
    ids = [c["custom_id"] for ligne in vue.to_components()[0]["components"] if ligne["type"] == 1
           for c in ligne["components"] if c.get("custom_id")]
    assert ids == [f"sxid:{MEMBRE}", f"sxid:{SALON}"]
