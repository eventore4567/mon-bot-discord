"""Logs vocaux et salons créés lisibles (12/12/2026).

« Ça montre pas qui a move ou qui a mute, il manque des infos importantes. »
Le déplacement disait « a été déplacé en vocal » même quand le membre changeait
de salon lui-même, jamais par qui ; un mute imposé par un modérateur n'était
pas journalisé ; un salon créé sortait « Le salon **Un salon** a été créé ».
"""
from __future__ import annotations

import asyncio
import os
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402

from cogs import voice_logs_v2  # noqa: E402
from cogs.logs import Logs  # noqa: E402
from utils import wide_logs  # noqa: E402

MEMBRE, MODO = 1580931108109819936, 1580732372926730385
SALON_A, SALON_B = 1554271560326578236, 1554271560326578237


def _rendu(titre, champs, type_):
    logs = Logs.__new__(Logs)
    return wide_logs.narrative_body(logs._embed(titre, fields=champs), log_type=type_)


def test_deplacement_par_un_modo_le_nomme():
    texte = _rendu("Activité vocale — Déplacement", (
        ("Membre", f"<@{MEMBRE}>", False), ("Avant", f"<#{SALON_A}>", False),
        ("Après", f"<#{SALON_B}>", False), ("Déplacé par", f"<@{MODO}>", False),
    ), "voice_move")
    assert f"a été déplacé de <#{SALON_A}> à <#{SALON_B}> par <@{MODO}>" in texte
    assert "**Avant**" not in texte


def test_changer_de_salon_soi_meme_n_est_pas_un_deplacement():
    texte = _rendu("Activité vocale — Déplacement", (
        ("Membre", f"<@{MEMBRE}>", False), ("Avant", f"<#{SALON_A}>", False), ("Après", f"<#{SALON_B}>", False),
    ), "voice_move")
    assert f"est passé de <#{SALON_A}> à <#{SALON_B}>" in texte
    assert "déplacé" not in texte


def test_mute_et_salon_cree_lisibles():
    mute = _rendu("Activité vocale — Micro/casque", (
        ("Membre", f"<@{MEMBRE}>", False), ("Salon", f"<#{SALON_A}>", False),
        ("Changement", "rendu muet", False), ("Par", f"<@{MODO}>", False),
    ), "voice_state")
    assert f"rendu muet dans <#{SALON_A}> par <@{MODO}>" in mute
    cree = _rendu("Salon créé", (("Salon", "`général`", True), ("Type", "text", True)), "channel_create")
    assert "**général**" in cree


def test_auteur_vocal_lu_dans_le_journal_d_audit():
    entree = SimpleNamespace(
        created_at=discord.utils.utcnow() - timedelta(seconds=2), user=SimpleNamespace(id=MODO),
        target=None, extra=SimpleNamespace(channel=SimpleNamespace(id=SALON_B)),
    )

    def audit_logs(**_k):
        async def gen():
            yield entree
        return gen()

    guild = SimpleNamespace(audit_logs=audit_logs)
    par = asyncio.run(voice_logs_v2._auteur_vocal(guild, discord.AuditLogAction.member_move, MEMBRE, salon_id=SALON_B))
    assert par.id == MODO
    # Autre salon de destination : ce n'est pas ce déplacement-là.
    assert asyncio.run(voice_logs_v2._auteur_vocal(guild, discord.AuditLogAction.member_move, MEMBRE, salon_id=SALON_A)) is None


def test_un_mute_impose_par_un_modo_est_journalise():
    logs = SimpleNamespace(_send=AsyncMock(), _embed=Logs.__new__(Logs)._embed)
    salon = SimpleNamespace(id=SALON_A, mention=f"<#{SALON_A}>")
    bot = SimpleNamespace(
        get_cog=lambda nom: logs if nom == "Logs" else None, guilds=[], extra_events={},
        add_listener=lambda f, nom: setattr(bot, nom, f), remove_listener=lambda *a: None,
        user=SimpleNamespace(id=1),
    )
    voice_logs_v2.install(bot)
    membre = SimpleNamespace(
        id=MEMBRE, mention=f"<@{MEMBRE}>",
        guild=SimpleNamespace(id=9, audit_logs=lambda **_k: _vide()),
    )
    avant = SimpleNamespace(channel=salon, mute=False, deaf=False)
    apres = SimpleNamespace(channel=salon, mute=True, deaf=False)
    asyncio.run(bot.on_voice_state_update(membre, avant, apres))
    logs._send.assert_awaited_once()
    assert logs._send.await_args.args[1] == "voice_state"


def _vide():
    async def gen():
        return
        yield  # pragma: no cover
    return gen()


def test_une_entree_sans_cible_ne_sert_qu_une_fois():
    """Codex PR 767 : un modo déconnecte A, B part seul juste après ; B n'est pas « déconnecté par le modo »."""
    voice_logs_v2._UNITES_CONSOMMEES.clear()
    entree = SimpleNamespace(
        id=77, created_at=discord.utils.utcnow() - timedelta(seconds=1), user=SimpleNamespace(id=MODO),
        extra=SimpleNamespace(count=1),
    )

    def audit_logs(**_k):
        async def gen():
            yield entree
        return gen()

    guild = SimpleNamespace(id=5, audit_logs=audit_logs)
    action = discord.AuditLogAction.member_disconnect
    assert asyncio.run(voice_logs_v2._auteur_vocal(guild, action, MEMBRE)).id == MODO
    assert asyncio.run(voice_logs_v2._auteur_vocal(guild, action, MEMBRE + 1)) is None
    entree.extra.count = 2  # le modo en déconnecte un deuxième
    assert asyncio.run(voice_logs_v2._auteur_vocal(guild, action, MEMBRE + 2)).id == MODO


def test_entree_dont_la_cible_leve_ne_casse_pas_le_log():
    """Codex PR 767 : ``target`` lève TypeError sur certaines entrées ; le log doit partir quand même."""
    voice_logs_v2._UNITES_CONSOMMEES.clear()

    class Entree:
        id = 78
        created_at = discord.utils.utcnow()
        user = SimpleNamespace(id=MODO)
        extra = SimpleNamespace(count=1)

        @property
        def target(self):
            raise TypeError("cible illisible")

    def audit_logs(**_k):
        async def gen():
            yield Entree()
        return gen()

    guild = SimpleNamespace(id=6, audit_logs=audit_logs)
    par = asyncio.run(voice_logs_v2._auteur_vocal(guild, discord.AuditLogAction.member_disconnect, MEMBRE))
    assert par.id == MODO


CATEGORIE = 555000000000000001


def test_salon_cree_lien_type_et_categorie():
    """« Les salons ne sont pas bien @ » : nom brut, sans lien, sans type ni catégorie."""
    from cogs import logs as logs_mod

    salon = SimpleNamespace(id=SALON_A, name="vocal", type=discord.ChannelType.voice,
                            category_id=CATEGORIE)
    emplacement = logs_mod._salon_lisible(salon)
    # 15/12/2026 : la catégorie est mentionnée (« pk il @ pas la catégorie »),
    # plus écrite en gras.
    assert emplacement == f"vocal <#{SALON_A}> dans <#{CATEGORIE}>"
    texte = _rendu("Salon créé", (
        ("Salon", "`vocal`", True), ("Type", "voice", True), ("Emplacement", emplacement, False),
        ("Responsable", f"<@{MODO}>", True),
    ), "channel_create")
    assert f"Le salon vocal <#{SALON_A}> dans <#{CATEGORIE}> a été créé par <@{MODO}>" in texte
