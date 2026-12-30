"""04/12/2026 : raid réel par un bot invité avec « Administrateur ».

1. Il passait l'anti-bot : l'immunité « accès total » couvrait aussi les bots.
2. Ses « @everyone @here discord.gg/… » ne passaient par aucun filtre.
3. Son ban échouait (rôle au-dessus de SentriX) et la restauration se relançait
   toutes les 20 s pendant qu'il continuait : salons en double.
"""
from __future__ import annotations

import asyncio
import time
import os
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock, Mock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402

from cogs.antinuke_emergency_v55 import AntiNukeEmergencyV55  # noqa: E402
from cogs.automod import AutoMod  # noqa: E402

OWNER, SENTRIX, RAIDER = 1, 2, 666


def _guild():
    guild = Mock(spec=discord.Guild)
    guild.id = 10
    guild.owner_id = OWNER
    guild.owner = None
    guild.name = "Serveur"
    # Depuis le 2e test réel (04/12/2026), la sanction lit les webhooks du serveur
    # et la restauration relit l'audit log de l'auteur : un serveur sans rien.
    guild.webhooks = AsyncMock(return_value=[])
    guild.audit_logs = lambda **_k: _aiter([])
    # 30/12/2026 : la restauration compte les salons et retire les événements du raideur.
    guild.channels, guild.scheduled_events = [], []
    return guild


async def _aiter_gen(items):
    for item in items:
        yield item


def _aiter(items):
    return _aiter_gen(items)


def _bot_admin(guild):
    bot = Mock(spec=discord.Member)
    bot.id = RAIDER
    bot.bot = True
    bot.guild = guild
    bot.roles = []
    bot.guild_permissions = SimpleNamespace(administrator=True, manage_guild=True)
    return bot


def _cog():
    bot = SimpleNamespace(user=SimpleNamespace(id=SENTRIX), db=SimpleNamespace(fetchone=AsyncMock(return_value=None)),
                          get_cog=lambda _nom: None)
    cog = AutoMod(bot)
    cog.get_automod_cached = AsyncMock(return_value={"antibot": 1, "antinuke": 1, "antiraid": 0})
    cog._bot_is_allowlisted = AsyncMock(return_value=False)
    return cog


def test_un_bot_administrateur_qui_arrive_est_expulse():
    guild = _guild()
    raider = _bot_admin(guild)
    raider.kick = AsyncMock()
    cog = _cog()
    cog._recent_raid_joins = SimpleNamespace(first_join=lambda *_a: True)
    cog.get_audit_actor = AsyncMock(return_value=None)
    cog.add_risk_signal = AsyncMock()
    cog._journal_arrivee = AsyncMock()
    asyncio.run(cog.on_member_join(raider))
    raider.kick.assert_awaited_once()


def test_message_de_raid_d_un_bot_supprime_et_sanctionne():
    guild = _guild()
    raider = _bot_admin(guild)
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    message = SimpleNamespace(
        id=5, guild=guild, author=raider, webhook_id=None, mention_everyone=True,
        content="@everyone @here https://discord.gg/A5qswUUweE", delete=AsyncMock(),
        channel=SimpleNamespace(id=3),  # salon noté pour la purge groupée (05/12/2026)
    )
    assert asyncio.run(cog._message_de_bot_raideur(message)) is True
    message.delete.assert_awaited_once()
    cog.punish_nuker.assert_awaited_once()


def test_un_bot_autorise_peut_pinguer():
    guild = _guild()
    cog = _cog()
    cog._bot_is_allowlisted = AsyncMock(return_value=True)
    cog.punish_nuker = AsyncMock()
    message = SimpleNamespace(
        id=5, guild=guild, author=_bot_admin(guild), webhook_id=None, mention_everyone=True,
        content="@everyone https://discord.gg/abc", delete=AsyncMock(),
    )
    assert asyncio.run(cog._message_de_bot_raideur(message)) is False
    message.delete.assert_not_awaited()


def test_pas_de_restauration_tant_que_l_auteur_est_present_puis_apres_son_ban():
    guild = _guild()
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog._sanctionner_nuker = AsyncMock(return_value=False)  # ban et kick refusés
    restaurateur = AntiNukeEmergencyV55(SimpleNamespace())
    restaurateur.restore_burst = AsyncMock()
    cog.bot.get_cog = lambda nom: restaurateur if nom == "AntiNukeEmergencyV55" else None
    import cogs.security_v2_runtime as sv2

    ancien, sv2._write_incident = sv2._write_incident, AsyncMock()
    try:
        asyncio.run(cog.punish_nuker(guild, RAIDER, "Création massive de salons"))
    finally:
        sv2._write_incident = ancien
    restaurateur.restore_burst.assert_not_awaited()

    # Le propriétaire bannit le bot à la main : la restauration part, une fois.
    restaurateur._context = AsyncMock(return_value=(None, None))
    asyncio.run(restaurateur.on_member_ban(guild, SimpleNamespace(id=RAIDER)))
    asyncio.run(restaurateur.on_member_ban(guild, SimpleNamespace(id=RAIDER)))  # 2e ban : rien de plus
    restaurateur.restore_burst.assert_awaited_once()


def test_everyone_en_texte_brut_sans_vraie_mention_n_est_pas_sanctionne():
    guild = _guild()
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    message = SimpleNamespace(
        id=5, guild=guild, author=_bot_admin(guild), webhook_id=None, mention_everyone=False,
        content="`@everyone` https://discord.gg/abc", delete=AsyncMock(),
    )
    assert asyncio.run(cog._message_de_bot_raideur(message)) is False
    cog.punish_nuker.assert_not_awaited()


def test_auteur_deja_parti_restauration_immediate():
    guild = _guild()
    guild.get_member = Mock(return_value=None)
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog._sanctionner_nuker = AsyncMock(return_value=False)
    restaurateur = AntiNukeEmergencyV55(SimpleNamespace())
    restaurateur.restore_burst = AsyncMock()
    cog.bot.get_cog = lambda nom: restaurateur if nom == "AntiNukeEmergencyV55" else None
    import cogs.security_v2_runtime as sv2

    ancien, sv2._write_incident = sv2._write_incident, AsyncMock()
    try:
        asyncio.run(cog.punish_nuker(guild, RAIDER, "Création massive de salons"))
    finally:
        sv2._write_incident = ancien
    restaurateur.restore_burst.assert_awaited_once()


def test_salon_cree_sans_auteur_immediat_rattrape_plus_tard():
    guild = _guild()
    restaurateur = AntiNukeEmergencyV55(SimpleNamespace())
    restaurateur._context = AsyncMock(return_value=(None, None))
    restaurateur._schedule_late_record = Mock()
    salon = SimpleNamespace(guild=guild, id=77, name="nuked", type=discord.ChannelType.text)
    asyncio.run(restaurateur.on_guild_channel_create(salon))
    restaurateur._schedule_late_record.assert_called_once()


def test_onboarding_lu_une_fois_pour_vingt_salons():
    from sentrix_verification_v96 import VerificationConfigV96

    cog = VerificationConfigV96(SimpleNamespace())
    guild = SimpleNamespace(
        id=10,
        onboarding=AsyncMock(return_value=SimpleNamespace(default_channels=[], prompts=[])),
        rules_channel=None, public_updates_channel=None,
    )

    async def scenario():
        for _ in range(20):
            await cog._onboarding_protected_ids(guild)

    asyncio.run(scenario())
    assert guild.onboarding.await_count == 1


def test_auteur_expulse_a_la_main_restauration_apres_son_depart():
    guild = _guild()
    present = {"oui": True}
    guild.get_member = lambda _id: object() if present["oui"] else None
    restaurateur = AntiNukeEmergencyV55(SimpleNamespace())
    restaurateur._ATTENTE_DEPART_S = 0.01
    restaurateur._context = AsyncMock(return_value=(None, None))
    restaurateur.restore_burst = AsyncMock()

    async def scenario():
        restaurateur.differer_restauration(guild, RAIDER)
        restaurateur.differer_restauration(guild, RAIDER)  # 2e sanction : une seule attente
        await asyncio.sleep(0.05)
        restaurateur.restore_burst.assert_not_awaited()
        present["oui"] = False  # expulsé par le propriétaire
        await asyncio.sleep(0.05)
        await restaurateur.on_member_ban(guild, SimpleNamespace(id=RAIDER))  # puis banni : rien de plus

    asyncio.run(scenario())
    restaurateur.restore_burst.assert_awaited_once()


def test_restauration_differee_reprend_les_degats_depuis_le_debut_de_l_incident():
    """Codex (PR 753) : après plus de 3 min d'attente, la fenêtre normale de
    180 s ne voyait plus les dégâts du raid."""
    import time as _time

    from cogs import antinuke_emergency_v55 as v55

    guild = _guild()
    requetes = []

    async def fetchall(sql, params):
        requetes.append(params)
        return []

    restaurateur = AntiNukeEmergencyV55(SimpleNamespace(db=SimpleNamespace(fetchall=fetchall)))
    restaurateur._context = AsyncMock(return_value=(None, None))
    restaurateur._reconcile_restored_channels = AsyncMock()
    restaurateur._restaurer_depuis_empreinte = AsyncMock(return_value={})
    restaurateur._send_summary = AsyncMock()
    restaurateur.bot.db.fetchone = AsyncMock(return_value=None)
    ancien, v55.RESTORE_DRAIN_DELAYS = v55.RESTORE_DRAIN_DELAYS, (0,)

    async def scenario():
        restaurateur._ATTENTE_DEPART_S = 3600  # le sondage ne doit pas intervenir
        restaurateur.differer_restauration(guild, RAIDER)
        cle = (guild.id, RAIDER)
        restaurateur._restaurations_differees[cle] -= 600  # l'incident date de 10 min
        attendu = restaurateur._restaurations_differees[cle]
        await restaurateur.on_member_ban(guild, SimpleNamespace(id=RAIDER))
        return attendu

    try:
        attendu = asyncio.run(scenario())
    finally:
        v55.RESTORE_DRAIN_DELAYS = ancien
    assert requetes and requetes[0][2] == attendu
    assert attendu < int(_time.time()) - v55.DAMAGE_WINDOW_SECONDS
    assert v55.PURGE_AFTER_SECONDS > v55.DEFERRAL_MAX_SECONDS


def test_raid_par_salons_remet_aussi_le_nom_et_l_icone_du_serveur():
    """Le raideur renomme le serveur et change l'icône UNE fois, puis la sanction
    part sur la création de salons : nom et icône doivent quand même revenir."""
    cog = _cog()
    cog.record_nuke_action = AsyncMock(return_value=False)
    cog.get_audit_actor = AsyncMock(return_value=SimpleNamespace(id=RAIDER))
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    ancienne_icone = SimpleNamespace(read=AsyncMock(return_value=b"png"))
    avant = SimpleNamespace(id=10, name="Serveur de tomioka", icon=ancienne_icone, banner=None,
                            splash=None, description=None)
    apres = SimpleNamespace(id=10, name="Saturn Was Here", icon=object(), banner=None,
                            splash=None, description=None, edit=AsyncMock(),
                            get_member=lambda _id: object())

    async def scenario():
        await cog._garde_identite_serveur(avant, apres)
        apres.edit.assert_not_awaited()  # un seul renommage : pas encore de sanction
        await cog._restaurer_identite_serveur(apres, RAIDER)  # étape 3 de punish_nuker

    asyncio.run(scenario())
    apres.edit.assert_awaited_once()
    assert apres.edit.await_args.kwargs["name"] == "Serveur de tomioka"
    assert apres.edit.await_args.kwargs["icon"] == b"png"


def test_renommage_arrive_apres_le_ban_remis_tout_de_suite():
    cog = _cog()
    cog.get_audit_actor = AsyncMock(return_value=SimpleNamespace(id=RAIDER))
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    avant = SimpleNamespace(id=10, name="Serveur de tomioka", icon=None, banner=None,
                            splash=None, description=None)
    apres = SimpleNamespace(id=10, name="Saturn Was Here", icon=None, banner=None,
                            splash=None, description=None, edit=AsyncMock(),
                            get_member=lambda _id: None)  # déjà banni
    cog.record_nuke_action = AsyncMock(return_value=False)
    asyncio.run(cog._garde_identite_serveur(avant, apres))
    assert apres.edit.await_args.kwargs["name"] == "Serveur de tomioka"
    cog.record_nuke_action.assert_awaited_once()  # absent du cache : compté quand même


def test_deux_bots_sanctionnes_ensemble_restaurations_l_une_apres_l_autre():
    """Deux restaurations en parallèle recréaient chaque salon manquant deux fois."""
    guild = _guild()
    restaurateur = AntiNukeEmergencyV55(SimpleNamespace(db=SimpleNamespace(
        fetchall=AsyncMock(return_value=[]), fetchone=AsyncMock(return_value=None))))
    en_cours = {"n": 0, "max": 0}

    async def filet(*_a, **_k):
        en_cours["n"] += 1
        en_cours["max"] = max(en_cours["max"], en_cours["n"])
        await asyncio.sleep(0.02)
        en_cours["n"] -= 1
        return {}

    restaurateur._restaurer_depuis_empreinte = filet
    restaurateur._reconcile_restored_channels = AsyncMock()
    restaurateur._send_summary = AsyncMock()
    from cogs import antinuke_emergency_v55 as v55

    ancien, v55.RESTORE_DRAIN_DELAYS = v55.RESTORE_DRAIN_DELAYS, (0,)

    async def scenario():
        await asyncio.gather(
            restaurateur.restore_burst(guild, 1575, "raid"),
            restaurateur.restore_burst(guild, 1565, "raid"),
        )

    try:
        asyncio.run(scenario())
    finally:
        v55.RESTORE_DRAIN_DELAYS = ancien
    assert en_cours["max"] == 1


def test_renommage_livre_apres_la_restauration_est_rattrape():
    """Test réel 04/12/2026 20:31 : bot banni et restauré en 5 s, puis Discord
    livrait encore ses renommages « nuked by saturn », jamais annulés."""
    import time as _time

    guild = _guild()
    restaurateur = AntiNukeEmergencyV55(SimpleNamespace(db=SimpleNamespace(execute=AsyncMock())))
    restaurateur._RATTRAPAGE_DELAI_S = 0.01
    restaurateur.restore_burst = AsyncMock()

    async def scenario():
        # Hors fenêtre : rien.
        await restaurateur._record(guild, 999, "channel_update", 1, {})
        restaurateur._restaures_recemment[(guild.id, RAIDER)] = _time.monotonic()
        for salon in (1, 2, 3):  # trois renommages en retard : un seul rattrapage
            await restaurateur._record(guild, RAIDER, "channel_update", salon, {})
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    restaurateur.restore_burst.assert_awaited_once()
    assert restaurateur.restore_burst.await_args.args[1] == RAIDER


def _restaurateur_vide():
    db = SimpleNamespace(fetchall=AsyncMock(return_value=[]), fetchone=AsyncMock(return_value=None))
    r = AntiNukeEmergencyV55(SimpleNamespace(db=db))
    r._reconcile_restored_channels = AsyncMock()
    r._send_summary = AsyncMock()
    return r


def test_deux_renommages_tardifs_remettent_le_nom_d_origine():
    """Codex PR 754 : « Original → Raid 1 » puis « Raid 1 → Raid 2 » après le ban."""
    cog = _cog()
    cog.get_audit_actor = AsyncMock(return_value=SimpleNamespace(id=RAIDER))
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog.record_nuke_action = AsyncMock(return_value=False)

    def serveur(nom):
        return SimpleNamespace(id=10, name=nom, icon=None, banner=None, splash=None,
                               description=None, edit=AsyncMock(), get_member=lambda _id: None)

    deuxieme = serveur("Raid 2")

    async def scenario():
        await cog._garde_identite_serveur(serveur("Serveur de tomioka"), serveur("Raid 1"))
        await cog._garde_identite_serveur(serveur("Raid 1"), deuxieme)

    asyncio.run(scenario())
    assert deuxieme.edit.await_args.kwargs["name"] == "Serveur de tomioka"


def test_rattrapage_reutilise_les_objets_deja_recrees():
    """Codex PR 754 : sans les correspondances, le filet recréait une 2e fois."""
    from cogs import antinuke_emergency_v55 as v55

    guild = _guild()
    r = _restaurateur_vide()
    cartes = []

    async def filet(_g, channel_map, *_a, **_k):
        cartes.append(channel_map)
        channel_map.setdefault(1, "salon recréé")
        return {}

    r._restaurer_depuis_empreinte = filet
    ancien, v55.RESTORE_DRAIN_DELAYS = v55.RESTORE_DRAIN_DELAYS, (0,)

    async def scenario():
        await r.restore_burst(guild, RAIDER, "raid")
        await r.restore_burst(guild, RAIDER, "rattrapage")

    try:
        asyncio.run(scenario())
    finally:
        v55.RESTORE_DRAIN_DELAYS = ancien
    assert cartes[0] is cartes[1] and cartes[1][1] == "salon recréé"


def test_fenetre_figee_avant_d_attendre_le_verrou():
    """Codex PR 754 : une restauration en file gardait une fenêtre recalculée trop tard."""
    import time as _time

    from cogs import antinuke_emergency_v55 as v55

    guild = _guild()
    r = _restaurateur_vide()
    r._restaurer_depuis_empreinte = AsyncMock(return_value={})
    vus = []

    async def rollback(*_a, depuis=None, **_k):
        vus.append(depuis)
        return {}

    r._rollback_once = rollback
    ancien, v55.RESTORE_DRAIN_DELAYS = v55.RESTORE_DRAIN_DELAYS, (0,)

    async def scenario():
        verrou = r._restore_locks[guild.id]
        await verrou.acquire()  # une autre restauration, longue, tient le serveur
        debut = int(_time.time())
        tache = asyncio.create_task(r.restore_burst(guild, RAIDER, "raid"))
        await asyncio.sleep(1.2)
        verrou.release()
        await tache
        return debut

    try:
        debut = asyncio.run(scenario())
    finally:
        v55.RESTORE_DRAIN_DELAYS = ancien
    assert vus and vus[0] <= debut - v55.DAMAGE_WINDOW_SECONDS


def test_objet_recree_puis_supprime_n_est_plus_masque_au_filet():
    from cogs import antinuke_emergency_v55 as v55

    guild = _guild()
    guild.get_channel = lambda _id: None  # le salon recréé a été supprimé depuis
    guild.get_role = lambda _id: None
    r = _restaurateur_vide()
    vus = []

    async def filet(_g, channel_map, *_a, **_k):
        vus.append(dict(channel_map))
        channel_map.setdefault(1, SimpleNamespace(id=500))
        return {}

    r._restaurer_depuis_empreinte = filet
    ancien, v55.RESTORE_DRAIN_DELAYS = v55.RESTORE_DRAIN_DELAYS, (0,)

    async def scenario():
        await r.restore_burst(guild, RAIDER, "raid")
        await r.restore_burst(guild, RAIDER, "rattrapage")

    try:
        asyncio.run(scenario())
    finally:
        v55.RESTORE_DRAIN_DELAYS = ancien
    # Depuis le 5e test, le filet passe au début ET à la fin de chaque restauration :
    # vus[2] est le premier passage de la seconde restauration.
    assert vus[2] == {}  # le filet peut recréer l'ancien salon


def test_identite_non_remise_pour_un_autre_auteur():
    cog = _cog()
    cog.get_audit_actor = AsyncMock(return_value=SimpleNamespace(id=RAIDER))
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog.record_nuke_action = AsyncMock(return_value=False)
    avant = SimpleNamespace(id=10, name="Serveur", icon=None, banner=None, splash=None, description=None)
    apres = SimpleNamespace(id=10, name="Nouveau nom", icon=None, banner=None, splash=None,
                            description=None, edit=AsyncMock(), get_member=lambda _id: object())

    async def scenario():
        await cog._garde_identite_serveur(avant, apres)
        await cog._restaurer_identite_serveur(apres, 4242)  # sanction d'un autre compte

    asyncio.run(scenario())
    apres.edit.assert_not_awaited()


def test_role_deja_recree_n_est_pas_recree_une_seconde_fois():
    guild = _guild()
    guild.get_role = lambda _id: None
    guild.create_role = AsyncMock()
    r = _restaurateur_vide()
    deja = SimpleNamespace(id=900)
    role_map = {77: deja}
    resultat = asyncio.run(r._restore_role(guild, {"id": 77, "name": "Modo"}, role_map))
    assert resultat is deja
    guild.create_role.assert_not_awaited()


def test_rattrapage_remet_l_etat_d_avant_le_raid_pas_l_intermediaire():
    """« Original → Raid 1 » traité en 1re passe, « Raid 1 → Raid 2 » en rattrapage."""
    import json as _json

    guild = _guild()
    r = _restaurateur_vide()
    lignes = {
        1: [{"id": 1, "action_type": "channel_update", "target_id": 55,
             "payload_json": _json.dumps({"id": 55, "name": "général"})}],
        2: [{"id": 2, "action_type": "channel_update", "target_id": 55,
             "payload_json": _json.dumps({"id": 55, "name": "raid-1"})}],
    }
    passe = {"n": 0}

    async def fetchall(sql, params):
        passe["n"] += 1
        return lignes.get(passe["n"], [])

    r.bot.db.fetchall = fetchall
    r.bot.db.execute = AsyncMock()
    remis = []

    async def restaurer_etat(_g, payload, *_a):
        remis.append(payload["name"])
        return True

    r._restore_channel_state = restaurer_etat
    etats = {}

    async def scenario():
        await r._rollback_once(guild, RAIDER, {}, {}, {}, etats_initiaux=etats)
        await r._rollback_once(guild, RAIDER, {}, {}, {}, etats_initiaux=etats)

    asyncio.run(scenario())
    assert remis == ["général", "général"]


def test_renommage_d_origine_enregistre_en_retard_reste_la_reference():
    """Codex PR 754 : « Original → Raid 1 » (différé) arrive en base APRÈS
    « Raid 1 → Raid 2 » ; l'original doit quand même revenir."""
    import json as _json

    guild = _guild()
    r = _restaurateur_vide()
    lignes = [
        # id 1 : enregistré tout de suite, mais événement plus récent
        {"id": 1, "action_type": "channel_update", "target_id": 55,
         "payload_json": _json.dumps({"id": 55, "name": "raid-1", "_t": 200.0})},
        # id 2 : enregistrement différé de l'événement le plus ancien
        {"id": 2, "action_type": "channel_update", "target_id": 55,
         "payload_json": _json.dumps({"id": 55, "name": "général", "_t": 100.0})},
    ]
    r.bot.db.fetchall = AsyncMock(return_value=list(reversed(lignes)))
    r.bot.db.execute = AsyncMock()
    remis = []

    async def restaurer_etat(_g, payload, *_a):
        remis.append(payload["name"])
        return True

    r._restore_channel_state = restaurer_etat
    asyncio.run(r._rollback_once(guild, RAIDER, {}, {}, {}, etats_initiaux={}))
    assert set(remis) == {"général"}


# ---------------------------------------------------------------- 2e test réel, 04/12/2026 23:50
# 20 MP au propriétaire, spam par webhooks après le ban, salons du raid
# restés (audit log en 429), icône jamais remise, second raid non restauré.


def _mp_compteur(monkeypatch):
    from cogs import automod as module

    envoyes = []

    async def faux_mp(_dest, vue):
        envoyes.append(vue)

    monkeypatch.setattr(module, "_mp_vue", faux_mp)
    monkeypatch.setattr(module, "carte_securite_mp", lambda *a, **k: object())
    return envoyes


def test_auteur_deja_banni_ni_second_ban_ni_second_mp(monkeypatch):
    envoyes = _mp_compteur(monkeypatch)
    guild = _guild()
    guild.get_member = Mock(return_value=None)
    guild.owner = object()
    guild.ban = AsyncMock()
    cog = _cog()
    cog._journal_securite = AsyncMock()

    async def scenario():
        for _ in range(5):  # événements tardifs du même raideur
            assert await cog._sanctionner_nuker(guild, RAIDER, "raid") is True

    asyncio.run(scenario())
    guild.ban.assert_awaited_once()
    assert len(envoyes) == 1


def test_meme_echec_repete_un_seul_mp(monkeypatch):
    envoyes = _mp_compteur(monkeypatch)
    guild = _guild()
    guild.get_member = Mock(return_value=None)
    guild.owner = object()
    guild.ban = AsyncMock(side_effect=discord.HTTPException(Mock(status=403), "refus"))
    cog = _cog()
    cog._journal_securite = AsyncMock()

    async def scenario():
        for _ in range(4):
            await cog._sanctionner_nuker(guild, RAIDER, "raid")

    asyncio.run(scenario())
    assert len(envoyes) == 1


def _message_webhook(guild, webhook_id=77):
    return SimpleNamespace(
        id=9, guild=guild, author=SimpleNamespace(id=webhook_id, bot=True), webhook_id=webhook_id,
        mention_everyone=True, content="@everyone https://discord.gg/A5qswUUweE", delete=AsyncMock(),
    )


def test_spam_par_webhook_d_un_bot_webhook_supprime_sans_ban():
    """Le webhook est supprimé une fois, ses messages aussi ; son créateur n'est
    pas banni pour ça (une adresse de webhook fuitée ferait bannir un bot légitime)."""
    guild = _guild()
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    webhook = SimpleNamespace(user=SimpleNamespace(id=RAIDER, bot=True), delete=AsyncMock())
    cog.bot.fetch_webhook = AsyncMock(return_value=webhook)
    messages = [_message_webhook(guild) for _ in range(3)]

    async def scenario():
        for m in messages:
            assert await cog._message_de_bot_raideur(m) is True

    asyncio.run(scenario())
    cog.bot.fetch_webhook.assert_awaited_once()
    webhook.delete.assert_awaited_once()
    assert all(m.delete.await_count == 1 for m in messages)
    cog.punish_nuker.assert_not_awaited()


def test_webhook_cree_par_un_humain_n_est_pas_sanctionne():
    guild = _guild()
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    cog.bot.fetch_webhook = AsyncMock(return_value=SimpleNamespace(user=SimpleNamespace(id=5, bot=False)))
    assert asyncio.run(cog._message_de_bot_raideur(_message_webhook(guild))) is False
    cog.punish_nuker.assert_not_awaited()


def test_webhooks_du_raideur_supprimes_et_leur_spam_purge():
    guild = _guild()
    du_raideur = SimpleNamespace(id=50, channel_id=7, user=SimpleNamespace(id=RAIDER), delete=AsyncMock())
    legitime = SimpleNamespace(id=51, channel_id=7, user=SimpleNamespace(id=5), delete=AsyncMock())
    guild.webhooks = AsyncMock(return_value=[du_raideur, legitime])
    salon = SimpleNamespace(purge=AsyncMock())
    guild.get_channel = Mock(return_value=salon)
    asyncio.run(_cog()._neutraliser_webhooks(guild, RAIDER))
    du_raideur.delete.assert_awaited_once()
    legitime.delete.assert_not_awaited()
    check = salon.purge.await_args.kwargs["check"]
    assert check(SimpleNamespace(webhook_id=50)) and not check(SimpleNamespace(webhook_id=51))


def test_bot_sanctionne_des_sa_deuxieme_action():
    guild = _guild()
    guild.get_member = Mock(return_value=SimpleNamespace(bot=True))
    cog = _cog()

    async def scenario():
        # 27/12/2026 : la règle des bots ne vise plus que les suppressions (un bot de
        # tickets qui crée deux salons en 30 s n'est pas un raid).
        return [await cog.record_nuke_action(guild, RAIDER, suppression=True) for _ in range(2)]

    assert asyncio.run(scenario()) == [False, True]


def test_icone_remise_depuis_la_copie_quand_le_cdn_refuse():
    cog = _cog()
    restaurateur = AntiNukeEmergencyV55(SimpleNamespace())
    restaurateur._images[10] = {"ancienne": b"png"}
    cog.bot.get_cog = lambda nom: restaurateur if nom == "AntiNukeEmergencyV55" else None
    ancienne = SimpleNamespace(key="ancienne", read=AsyncMock(side_effect=discord.NotFound(Mock(status=404), "")))
    cog._identite_avant_rafale = {10: {"_depuis": __import__("time").monotonic(), "_acteurs": {RAIDER},
                                       "icon": ancienne}}
    guild = SimpleNamespace(id=10, name="Serveur", edit=AsyncMock())
    asyncio.run(cog._restaurer_identite_serveur(guild, RAIDER))
    assert guild.edit.await_args.kwargs["icon"] == b"png"


def test_balayage_audit_supprime_les_salons_du_raid_et_remet_les_noms():
    """Audit log en 429 pendant la rafale : relu une fois après la sanction."""
    guild = _guild()
    cree = SimpleNamespace(id=100, delete=AsyncMock())
    renomme = SimpleNamespace(id=200, name="saturn owns you", edit=AsyncMock())
    guild.get_channel = lambda i: {100: cree, 200: renomme}.get(i)
    entrees = [
        SimpleNamespace(action=discord.AuditLogAction.channel_create, target=SimpleNamespace(id=100), before=None),
        SimpleNamespace(action=discord.AuditLogAction.channel_update, target=SimpleNamespace(id=200),
                        before=SimpleNamespace(name="général")),
        SimpleNamespace(action=discord.AuditLogAction.channel_update, target=SimpleNamespace(id=200),
                        before=SimpleNamespace(name="nuked by saturn")),
    ]
    guild.audit_logs = lambda **_k: _aiter(entrees)
    r = _restaurateur_vide()
    bilan = asyncio.run(r._balayage_audit(guild, RAIDER, 0, {}))
    cree.delete.assert_awaited_once()
    assert renomme.edit.await_args.kwargs["name"] == "général"
    assert bilan["channels_deleted"] == 1 and bilan["channels_reverted"] == 1


def test_second_raid_retrouve_les_salons_recrees_dans_l_empreinte():
    import json

    from utils import empreinte_serveur

    stock = {"pris_le": 1, "contenu_json": json.dumps({
        "roles": [{"id": 5, "name": "Membre"}],
        "salons": [{"id": 1, "name": "général", "category_id": 2,
                    "overwrites": [{"id": 5, "type": "role", "allow": 0, "deny": 0}]},
                   {"id": 2, "name": "Salons", "kind": "category"}],
    })}

    async def fetchone(*_a):
        return dict(stock)

    async def execute(_sql, params):
        stock["contenu_json"] = params[2]

    db = SimpleNamespace(fetchone=fetchone, execute=execute)
    asyncio.run(empreinte_serveur.remplacer_ids(db, 10, {1: 11, 2: 12, 5: 15}))
    salon = json.loads(stock["contenu_json"])["salons"][0]
    assert (salon["id"], salon["category_id"], salon["overwrites"][0]["id"]) == (11, 12, 15)


def test_suppression_de_webhook_ratee_est_retentee():
    """Codex PR 755 : un échec passager marquait le webhook comme traité pour toujours."""
    guild = _guild()
    cog = _cog()
    webhook = SimpleNamespace(user=SimpleNamespace(id=RAIDER, bot=True),
                              delete=AsyncMock(side_effect=[discord.HTTPException(Mock(status=500), "x"), None]))
    cog.bot.fetch_webhook = AsyncMock(return_value=webhook)

    async def scenario():
        for _ in range(2):
            await cog._message_de_bot_raideur(_message_webhook(guild))

    asyncio.run(scenario())
    assert webhook.delete.await_count == 2


def test_nom_retrouve_dans_l_audit_log_gagne_sur_le_rollback():
    """Codex PR 755 : « Original → Raid 1 » perdu (429), « Raid 1 → Raid 2 » enregistré.
    Le balayage remettait « Original », puis le rollback remettait « Raid 1 »."""
    import json

    guild = _guild()
    salon = SimpleNamespace(id=200, name="Raid 2", edit=AsyncMock())
    guild.get_channel = lambda i: salon if i == 200 else None
    guild.audit_logs = lambda **_k: _aiter([
        SimpleNamespace(action=discord.AuditLogAction.channel_update, target=SimpleNamespace(id=200),
                        before=SimpleNamespace(name="Original")),
    ])
    ligne = {"id": 1, "action_type": "channel_update", "target_id": 200,
             "payload_json": json.dumps({"id": 200, "name": "Raid 1", "_t": 5})}
    r = _restaurateur_vide()
    r.bot.db.fetchall = AsyncMock(return_value=[ligne])
    r.bot.db.execute = AsyncMock()
    vus = []

    async def restaurer_etat(_g, payload, *_a):
        vus.append(payload["name"])
        return True

    r._restore_channel_state = restaurer_etat
    noms: dict = {}

    async def scenario():
        await r._balayage_audit(guild, RAIDER, 0, {}, noms)
        await r._rollback_once(guild, RAIDER, {}, {}, {}, depuis=0, etats_initiaux={}, noms_audit=noms)

    asyncio.run(scenario())
    assert vus == ["Original"]


# ---------------------------------------------------------------- 3e test réel, 05/12/2026 10:51 UTC
# Limite globale de Discord atteinte : ~2 200 envois de cartes refusés, une
# suppression par ping, chaque message attendant la sanction (61 s).


def test_seul_le_premier_ping_agit_les_autres_sont_purges_en_groupe(monkeypatch):
    # 30/12/2026 : machine allumée depuis moins de 10 minutes, la purge groupée ne marchait pas.
    vraie, depart = time.monotonic, time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: vraie() - depart + 60)
    guild = _guild()
    raider = _bot_admin(guild)
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    messages = [
        SimpleNamespace(id=i, guild=guild, author=raider, webhook_id=None, mention_everyone=True,
                        content="@everyone https://discord.gg/A5qswUUweE", delete=AsyncMock(),
                        channel=SimpleNamespace(id=100 + i % 2))
        for i in range(6)
    ]

    cog._purger_messages_raideur = AsyncMock()

    async def scenario():
        assert await cog._message_de_bot_raideur(messages[0]) is True
        # Sanction en cours (revue de sécurité : hors sanction, chaque ping est supprimé).
        async with cog.__dict__.setdefault("_verrous_nuke", {}).setdefault((guild.id, RAIDER), asyncio.Lock()):
            for m in messages[1:]:
                assert await cog._message_de_bot_raideur(m) is True

    asyncio.run(scenario())
    assert sum(m.delete.await_count for m in messages) == 1
    cog.punish_nuker.assert_awaited_once()
    del cog._purger_messages_raideur

    salons = {i: SimpleNamespace(purge=AsyncMock()) for i in (100, 101)}
    guild.get_channel_or_thread = salons.get  # fils compris (Codex, PR 756)
    asyncio.run(cog._purger_messages_raideur(guild, RAIDER))
    for salon in salons.values():
        check = salon.purge.await_args.kwargs["check"]
        assert check(SimpleNamespace(author=SimpleNamespace(id=RAIDER)))
        assert not check(SimpleNamespace(author=SimpleNamespace(id=5)))


def test_une_seule_carte_risque_par_compte_pendant_un_raid():
    guild = _guild()
    cog = _cog()
    cog.get_automod_cached = AsyncMock(return_value={"risk_engine": 1})
    cog.bot.db.log_automod_action = AsyncMock()
    cog.log_action = AsyncMock()

    async def scenario():
        for _ in range(20):  # vingt salons modifiés
            await cog.add_risk_signal(guild, RAIDER, "channel_permission_update", 45, reason="raid")

    asyncio.run(scenario())
    # Une carte « élevé », une « critique » : pas vingt.
    assert cog.log_action.await_count == 2


def test_permissions_de_salon_remises_depuis_l_audit_log():
    """Audit log en 429 pendant la rafale : 3 salons gardaient les permissions du raid."""
    guild = _guild()
    role = SimpleNamespace(id=9)
    salon = SimpleNamespace(id=300, name="général", set_permissions=AsyncMock())
    guild.get_channel = lambda i: salon if i == 300 else None
    guild.get_role = lambda i: role if i == 9 else None
    guild.get_member = lambda i: None
    avant = discord.Permissions(view_channel=True)
    guild.audit_logs = lambda **_k: _aiter([
        SimpleNamespace(action=discord.AuditLogAction.overwrite_update, target=SimpleNamespace(id=300),
                        extra=role, before=SimpleNamespace(allow=avant, deny=discord.Permissions.none())),
        SimpleNamespace(action=discord.AuditLogAction.overwrite_update, target=SimpleNamespace(id=300),
                        extra=role, before=SimpleNamespace(allow=discord.Permissions.none(),
                                                           deny=discord.Permissions(view_channel=True))),
    ])
    r = _restaurateur_vide()
    plan: dict = {}

    async def scenario():
        await r._balayage_audit(guild, RAIDER, 0, {}, {}, plan)
        return await r._appliquer_ecrasements(guild, plan)

    bilan = asyncio.run(scenario())
    assert bilan["channels_reverted"] == 1
    ecrasement = salon.set_permissions.await_args.kwargs["overwrite"]
    assert ecrasement.view_channel is True


def test_ping_arrive_apres_la_sanction_est_supprime():
    """Revue de sécurité : ban refusé ou ping retardataire, il ne doit pas rester."""
    guild = _guild()
    raider = _bot_admin(guild)
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    cog._purger_messages_raideur = AsyncMock()

    def ping(i):
        return SimpleNamespace(id=i, guild=guild, author=raider, webhook_id=None, mention_everyone=True,
                               content="@everyone https://discord.gg/A5qswUUweE", delete=AsyncMock(),
                               channel=SimpleNamespace(id=100))

    async def scenario():
        premier, pendant, apres = ping(1), ping(2), ping(3)
        await cog._message_de_bot_raideur(premier)
        verrou = cog.__dict__.setdefault("_verrous_nuke", {}).setdefault((guild.id, RAIDER), asyncio.Lock())
        async with verrou:  # sanction en cours
            await cog._message_de_bot_raideur(pendant)
        await cog._message_de_bot_raideur(apres)  # sanction terminée, auteur encore là
        await asyncio.sleep(0)
        return premier, pendant, apres

    premier, pendant, apres = asyncio.run(scenario())
    assert premier.delete.await_count == 1 and pendant.delete.await_count == 0 and apres.delete.await_count == 1
    # Auteur toujours présent après la sanction : elle est retentée (Codex, PR 756).
    assert cog.punish_nuker.await_count == 2
    assert cog._purger_messages_raideur.await_args.kwargs["attente"] == 5.0


# ---------------------------------------------------------------- Codex, PR 756


def _entree_ecrasement(action, salon_id, cible, quand, **avant):
    from datetime import datetime, timezone

    return SimpleNamespace(action=action, target=SimpleNamespace(id=salon_id), extra=cible,
                           created_at=datetime.fromtimestamp(quand, tz=timezone.utc),
                           before=SimpleNamespace(**avant))


def test_champ_de_permission_non_modifie_garde_sa_valeur():
    """Seul « allow » a changé : le « deny » (view_channel refusé) ne doit pas être vidé."""
    guild = _guild()
    role = SimpleNamespace(id=9)
    refus = discord.Permissions(view_channel=True)
    salon = SimpleNamespace(id=300, name="privé", set_permissions=AsyncMock(),
                            overwrites_for=lambda _c: discord.PermissionOverwrite.from_pair(
                                discord.Permissions(send_messages=True), refus))
    guild.get_channel = lambda i: salon if i == 300 else None
    guild.get_role = lambda i: role if i == 9 else None
    guild.audit_logs = lambda **_k: _aiter([
        _entree_ecrasement(discord.AuditLogAction.overwrite_update, 300, role, 10,
                           allow=discord.Permissions.none()),
    ])
    r = _restaurateur_vide()
    plan: dict = {}

    async def scenario():
        await r._balayage_audit(guild, RAIDER, 0, {}, {}, plan)
        await r._appliquer_ecrasements(guild, plan)

    asyncio.run(scenario())
    ecrasement = salon.set_permissions.await_args.kwargs["overwrite"]
    assert ecrasement.view_channel is False and ecrasement.send_messages is None


def test_deux_raideurs_sur_la_meme_permission_l_etat_d_origine_gagne():
    """Deux restaurations (A puis B) dans le même incident : B lisait un « avant »
    qui contenait déjà les dégâts de A et le remettait en dernier."""
    from cogs import antinuke_emergency_v55 as v55

    guild = _guild()
    role = SimpleNamespace(id=9)
    salon = SimpleNamespace(id=300, name="g", set_permissions=AsyncMock())
    guild.get_channel = lambda i: salon if i == 300 else None
    guild.get_role = lambda i: role if i == 9 else None
    propre = discord.Permissions(view_channel=True)
    abime = discord.Permissions.none()
    par_auteur = {
        1: [_entree_ecrasement(discord.AuditLogAction.overwrite_update, 300, role, 10, allow=propre, deny=abime)],
        2: [_entree_ecrasement(discord.AuditLogAction.overwrite_update, 300, role, 20, allow=abime, deny=abime)],
    }
    guild.audit_logs = lambda **k: _aiter(par_auteur[k["user"].id])
    r = _restaurateur_vide()
    r._rollback_once = AsyncMock(return_value={})
    r._restaurer_depuis_empreinte = AsyncMock(return_value={})
    ancien, v55.RESTORE_DRAIN_DELAYS = v55.RESTORE_DRAIN_DELAYS, (0,)

    async def scenario():
        await r.restore_burst(guild, 1, "raid")
        await r.restore_burst(guild, 2, "raid")

    try:
        asyncio.run(scenario())
    finally:
        v55.RESTORE_DRAIN_DELAYS = ancien
    assert salon.set_permissions.await_args.kwargs["overwrite"].view_channel is True


def test_purge_remonte_jusqu_au_premier_ping_et_couvre_les_fils():
    from datetime import datetime, timezone

    guild = _guild()
    raider = _bot_admin(guild)
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    fil = SimpleNamespace(purge=AsyncMock())
    guild.get_channel_or_thread = lambda i: fil if i == 555 else None
    guild.get_member = Mock(return_value=None)
    quand = datetime(2026, 12, 5, 10, 51, tzinfo=timezone.utc)
    message = SimpleNamespace(id=1, guild=guild, author=raider, webhook_id=None, mention_everyone=True,
                              content="@everyone https://discord.gg/x", delete=AsyncMock(),
                              channel=SimpleNamespace(id=555), created_at=quand)

    async def scenario():
        await cog._message_de_bot_raideur(message)
        await cog._purger_messages_raideur(guild, RAIDER)
        for tache in list(cog.__dict__.get("_taches_purge", ())):
            tache.cancel()

    asyncio.run(scenario())
    kwargs = fil.purge.await_args.kwargs
    assert kwargs["limit"] is None and kwargs["after"] < quand


def test_sanction_ratee_retentee_au_ping_suivant():
    guild = _guild()
    raider = _bot_admin(guild)
    guild.get_member = Mock(return_value=raider)  # toujours là : ban refusé
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    cog._purger_messages_raideur = AsyncMock()

    def ping(i):
        return SimpleNamespace(id=i, guild=guild, author=raider, webhook_id=None, mention_everyone=True,
                               content="@everyone https://discord.gg/x", delete=AsyncMock(),
                               channel=SimpleNamespace(id=100))

    async def scenario():
        await cog._message_de_bot_raideur(ping(1))
        await cog._message_de_bot_raideur(ping(2))
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert cog.punish_nuker.await_count == 2


# ---------------------------------------------------------------- 4e test réel, 05/12/2026 12:33 UTC
# 815 refus « PATCH /guilds/…/channels » à 7 s d'attente : restauration interminable.
# Cartes « Anti-nuke » écrites pour chaque ping pendant 3 min.


def test_salon_deja_dans_le_bon_etat_aucune_requete():
    guild = _guild()
    categorie = SimpleNamespace(id=50)
    salon = Mock(spec=discord.TextChannel)
    salon.id, salon.name, salon.category_id, salon.position = 7, "général", 50, 5
    salon.overwrites, salon.topic, salon.nsfw, salon.slowmode_delay = {}, None, False, 0
    salon.edit = AsyncMock()
    guild.get_channel = lambda i: {7: salon, 50: categorie}.get(i)
    r = _restaurateur_vide()
    r._restore_overwrites = lambda *_a: {}
    snapshot = {"id": 7, "name": "général", "position": 5, "category_id": 50, "topic": None}
    with __import__("unittest.mock").mock.patch.object(discord, "CategoryChannel", SimpleNamespace):
        assert asyncio.run(r._restore_channel_state(guild, snapshot, {}, {})) is True
    salon.edit.assert_not_awaited()


def test_renommage_seul_sans_deplacement():
    guild = _guild()
    categorie = SimpleNamespace(id=50)
    salon = Mock(spec=discord.TextChannel)
    salon.id, salon.name, salon.category_id, salon.position = 7, "saturn owns you", 50, 5
    salon.overwrites, salon.topic, salon.nsfw, salon.slowmode_delay = {}, None, False, 0
    salon.edit = AsyncMock()
    guild.get_channel = lambda i: {7: salon, 50: categorie}.get(i)
    r = _restaurateur_vide()
    r._restore_overwrites = lambda *_a: {}
    snapshot = {"id": 7, "name": "général", "position": 5, "category_id": 50}
    with __import__("unittest.mock").mock.patch.object(discord, "CategoryChannel", SimpleNamespace):
        asyncio.run(r._restore_channel_state(guild, snapshot, {}, {}))
    kwargs = salon.edit.await_args.kwargs
    assert kwargs["name"] == "général" and "position" not in kwargs and "category" not in kwargs


def test_sanction_ecartee_par_le_delai_n_ecrit_pas_de_carte():
    import cogs.security_v2_runtime as sv2

    guild = _guild()
    guild.get_member = Mock(return_value=None)
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog._sanctionner_nuker = AsyncMock(return_value=True)
    cog._restaurer_identite_serveur = AsyncMock()
    journal = AsyncMock()
    ancien, sv2._write_incident = sv2._write_incident, journal

    async def scenario():
        for _ in range(5):  # cinq pings du même raid
            await cog.punish_nuker(guild, RAIDER, "raid")

    try:
        asyncio.run(scenario())
    finally:
        sv2._write_incident = ancien
    assert journal.await_count == 1


def test_bot_admin_entre_librement_si_anti_bot_coupe():
    # 05/12/2026 : l'expulsion à l'arrivée sans autorisation a été retirée à la
    # demande du propriétaire ; seul l'anti-nuke sanctionne, à la première attaque.
    cog = _cog()
    cog.get_automod_cached = AsyncMock(return_value={"antibot": 0, "antinuke": 1, "antiraid": 0})
    cog._bot_is_allowlisted = AsyncMock(return_value=False)
    membre = SimpleNamespace(
        id=RAIDER, bot=True, guild=_guild(), kick=AsyncMock(),
        guild_permissions=SimpleNamespace(administrator=True),
        created_at=__import__("discord").utils.utcnow(), avatar=None, default_avatar=None,
    )
    try:
        asyncio.run(cog.on_member_join(membre))
    except Exception:
        pass  # la suite de on_member_join n'est pas simulée ici
    membre.kick.assert_not_awaited()


def test_position_differente_restauree_sans_categorie():
    # Codex PR 757 : un raideur qui réordonne sans changer de catégorie doit être annulé.
    guild = _guild()
    categorie = SimpleNamespace(id=50)
    salon = Mock(spec=discord.TextChannel)
    salon.id, salon.name, salon.category_id, salon.position = 7, "général", 50, 9
    salon.overwrites, salon.topic, salon.nsfw, salon.slowmode_delay = {}, None, False, 0
    salon.edit = AsyncMock()
    guild.get_channel = lambda i: {7: salon, 50: categorie}.get(i)
    r = _restaurateur_vide()
    r._restore_overwrites = lambda *_a: {}
    snapshot = {"id": 7, "name": "général", "position": 5, "category_id": 50}
    with __import__("unittest.mock").mock.patch.object(discord, "CategoryChannel", SimpleNamespace):
        asyncio.run(r._restore_channel_state(guild, snapshot, {}, {}))
    kwargs = salon.edit.await_args.kwargs
    assert kwargs["position"] == 5 and "category" not in kwargs and "name" not in kwargs


# ---------------------------------------------------------------- 5e test réel, 05/12/2026 16:04 UTC
# Banni à 16:04:17, le raideur restait l'auteur des restaurations de SentriX dans
# l'audit log : nouvelle passe complète et nouvelle carte toutes les 20 s.


def test_raideur_deja_banni_aucune_nouvelle_passe_ni_carte():
    import cogs.security_v2_runtime as sv2

    guild = _guild()
    guild.get_member = Mock(return_value=None)
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog._nukers_bannis = {(guild.id, RAIDER): __import__("time").monotonic()}
    cog._sanctionner_nuker = AsyncMock(return_value=True)
    journal = AsyncMock()
    ancien, sv2._write_incident = sv2._write_incident, journal
    try:
        asyncio.run(cog.punish_nuker(guild, RAIDER, "Modification massive des permissions de salons"))
    finally:
        sv2._write_incident = ancien
    cog._sanctionner_nuker.assert_not_awaited()
    journal.assert_not_awaited()


def test_role_integre_du_bot_pas_retire_avant_le_ban():
    guild = _guild()
    raider = _bot_admin(guild)
    integre = SimpleNamespace(managed=True, permissions=SimpleNamespace(administrator=True))
    raider.roles = [integre]
    raider.remove_roles = AsyncMock()
    guild.get_member = Mock(return_value=raider)
    guild.default_role = object()
    guild.ban = AsyncMock()
    cog = _cog()
    cog._journal_securite = AsyncMock()
    try:
        asyncio.run(cog._sanctionner_nuker(guild, RAIDER, "raid"))
    except Exception:
        pass  # le MP de fin n'est pas simulé ici
    raider.remove_roles.assert_not_awaited()
    guild.ban.assert_awaited()


def _inviteur(guild, *, ident=77, roles=None):
    membre = SimpleNamespace(id=ident, bot=False, remove_roles=AsyncMock(),
                             roles=roles if roles is not None else [
                                 SimpleNamespace(managed=False, permissions=SimpleNamespace(administrator=True))
                             ])
    guild.get_member = Mock(side_effect=lambda i: membre if i == ident else None)
    guild.default_role = object()
    return membre


def test_inviteur_du_bot_de_raid_derank():
    guild = _guild()
    membre = _inviteur(guild)
    # Bot ajouté bien avant l'attaque : une autre entrée bot_add, plus récente, passe d'abord (Codex, PR 759).
    guild.audit_logs = lambda **_k: _aiter([
        SimpleNamespace(target=SimpleNamespace(id=12345), user=SimpleNamespace(id=OWNER)),
        SimpleNamespace(target=SimpleNamespace(id=RAIDER), user=SimpleNamespace(id=77)),
    ])
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog._journal_securite = AsyncMock()
    asyncio.run(cog._deranker_inviteur(guild, RAIDER, "raid"))
    membre.remove_roles.assert_awaited_once()


def test_proprietaire_ou_exempte_jamais_derank():
    guild = _guild()
    proprio = _inviteur(guild, ident=OWNER)
    guild.audit_logs = lambda **_k: _aiter([SimpleNamespace(target=SimpleNamespace(id=RAIDER), user=SimpleNamespace(id=OWNER))])
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog._journal_securite = AsyncMock()
    asyncio.run(cog._deranker_inviteur(guild, RAIDER, "raid"))
    proprio.remove_roles.assert_not_awaited()
    guild2 = _guild()
    exempte = _inviteur(guild2)
    guild2.audit_logs = lambda **_k: _aiter([SimpleNamespace(target=SimpleNamespace(id=RAIDER), user=SimpleNamespace(id=77))])
    cog.is_antinuke_exempt = AsyncMock(return_value=True)
    asyncio.run(cog._deranker_inviteur(guild2, RAIDER, "raid"))
    exempte.remove_roles.assert_not_awaited()


def test_webhook_supprime_ses_messages_purges():
    # 5e test : 7 à 9 pings de webhook restaient par salon après sa suppression.
    cog = _cog()
    salon = SimpleNamespace(id=5, purge=AsyncMock(return_value=[1, 2, 3]))
    asyncio.run(cog._purger_webhook(salon, 99, attente=0))
    check = salon.purge.await_args.kwargs["check"]
    assert check(SimpleNamespace(webhook_id=99)) and not check(SimpleNamespace(webhook_id=98))


def test_salons_recrees_avant_les_passes_de_permissions():
    # 5e test : audit log en 429, les 2 salons supprimés ne revenaient qu'à la fin.
    guild = _guild()
    guild.get_channel = Mock(return_value=None)
    guild.get_role = Mock(return_value=None)
    r = _restaurateur_vide()
    ordre = []

    async def filet(*_a, **_k):
        ordre.append("filet")
        return {}

    async def passe(*_a, **_k):
        ordre.append("passe")
        return {}

    r._restaurer_depuis_empreinte = filet
    r._rollback_once = passe
    r._balayage_audit = AsyncMock(return_value={})
    r._reconcile_restored_channels = AsyncMock()
    r._appliquer_ecrasements = AsyncMock(return_value={})
    r._send_summary = AsyncMock()
    r.bot.db = SimpleNamespace(fetchone=AsyncMock(return_value=None))
    import cogs.antinuke_emergency_v55 as v55
    ancien_delais, v55.RESTORE_DRAIN_DELAYS = v55.RESTORE_DRAIN_DELAYS, (0,)
    try:
        asyncio.run(r.restore_burst(guild, RAIDER, "raid"))
    finally:
        v55.RESTORE_DRAIN_DELAYS = ancien_delais
    assert ordre[0] == "filet"


def test_webhooks_non_supprimes_retentes_apres_le_ban_sans_carte():
    # Codex PR 759 : le ban ne coupe pas les webhooks ; un nettoyage raté doit se retenter.
    import cogs.security_v2_runtime as sv2

    guild = _guild()
    guild.get_member = Mock(return_value=None)
    cog = _cog()
    cog._nukers_bannis = {(guild.id, RAIDER): __import__("time").monotonic()}
    cog._neutraliser_webhooks = AsyncMock()
    cog._sanctionner_nuker = AsyncMock()
    journal = AsyncMock()
    ancien, sv2._write_incident = sv2._write_incident, journal
    try:
        asyncio.run(cog.punish_nuker(guild, RAIDER, "raid"))
        cog._webhooks_neutralises = {(guild.id, RAIDER)}
        cog._derniere_sanction_nuke = {}
        asyncio.run(cog.punish_nuker(guild, RAIDER, "raid"))
    finally:
        sv2._write_incident = ancien
    cog._neutraliser_webhooks.assert_awaited_once()
    cog._sanctionner_nuker.assert_not_awaited()
    journal.assert_not_awaited()


def test_filet_du_debut_ne_recree_pas_les_roles():
    # Codex PR 759 : un rôle recréé depuis l'empreinte masquerait son instantané de suppression.
    import utils.empreinte_serveur as es

    guild = _guild()
    r = _restaurateur_vide()
    r._restore_role = AsyncMock()
    lire, disparus = es.lire, es.disparus
    es.lire = AsyncMock(return_value={"x": 1})
    es.disparus = lambda *_a: {"roles": [{"id": 9}], "categories": [], "salons": []}
    try:
        asyncio.run(r._restaurer_depuis_empreinte(guild, {}, {}, {}, roles_aussi=False))
    finally:
        es.lire, es.disparus = lire, disparus
    r._restore_role.assert_not_awaited()


def test_succes_ancien_efface_si_le_nouveau_nettoyage_echoue():
    # Codex PR 759 : un succès d'avant ne doit pas masquer un échec plus récent.
    guild = _guild()
    guild.webhooks = AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=503, reason="x"), "x"))
    cog = _cog()
    cog._RETENTES_WEBHOOKS_S = ()  # depuis le 13/12/2026 les refus sont retentés : sans attente ici
    cog._webhooks_neutralises = {(guild.id, RAIDER)}
    asyncio.run(cog._neutraliser_webhooks(guild, RAIDER))
    assert (guild.id, RAIDER) not in cog._webhooks_neutralises


# ---------------------------------------------------------------- 6e test réel, 05/12/2026 22:12 UTC
# 944 PATCH /guilds refusés (attente 1 479 s) : la remise d'identité bloquait tout.


def _cog_identite(guild):
    cog = _cog()
    cog._identite_avant_rafale = {guild.id: {"_depuis": __import__("time").monotonic(), "_acteurs": {RAIDER},
                                             "name": "Serveur"}}
    return cog


def test_identite_une_seule_remise_a_la_fois():
    guild = SimpleNamespace(id=10, name="Saturn Was Here", icon=None, banner=None)
    attente = asyncio.Event()

    async def edit(**k):
        await attente.wait()
        guild.name = k.get("name", guild.name)  # Discord applique le nom remis

    guild.edit = AsyncMock(side_effect=edit)
    cog = _cog_identite(guild)

    async def scenario():
        premiere = asyncio.create_task(cog._restaurer_identite_serveur(guild, RAIDER))
        await asyncio.sleep(0)
        try:  # guild_update causé par SentriX lui-même
            await asyncio.wait_for(cog._restaurer_identite_serveur(guild, RAIDER), timeout=1)
        except asyncio.TimeoutError:
            pass
        attente.set()
        await premiere

    asyncio.run(scenario())
    assert guild.edit.await_count == 1


def test_identite_refusee_pause_au_lieu_de_reessayer():
    guild = SimpleNamespace(id=10, name="Saturn Was Here", icon=None, banner=None)
    guild.edit = AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=429, reason="x"), "x"))
    cog = _cog_identite(guild)
    asyncio.run(cog._restaurer_identite_serveur(guild, RAIDER))
    asyncio.run(cog._restaurer_identite_serveur(guild, RAIDER))
    assert guild.edit.await_count == 1


def test_icone_deja_remise_pas_renvoyee():
    icone = object()
    guild = SimpleNamespace(id=10, name="Serveur", icon=icone, banner=None, edit=AsyncMock())
    cog = _cog_identite(guild)
    cog._identite_avant_rafale[guild.id]["icon"] = icone
    asyncio.run(cog._restaurer_identite_serveur(guild, RAIDER))
    guild.edit.assert_not_awaited()


def test_identite_ne_bloque_pas_la_restauration_des_salons():
    import cogs.security_v2_runtime as sv2

    guild = _guild()
    guild.get_member = Mock(return_value=None)
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog._sanctionner_nuker = AsyncMock(return_value=True)
    cog._neutraliser_webhooks = AsyncMock()
    cog._purger_messages_raideur = AsyncMock()
    bloque = asyncio.Event()

    async def identite(*_a):
        await bloque.wait()  # PATCH /guilds en 429 pendant 25 min

    cog._restaurer_identite_serveur = identite
    restaurateur = SimpleNamespace(restore_burst=AsyncMock(), differer_restauration=Mock())
    cog.bot.get_cog = lambda nom: restaurateur if nom == "AntiNukeEmergencyV55" else None
    ancien, sv2._write_incident = sv2._write_incident, AsyncMock()

    async def scenario():
        await asyncio.wait_for(cog.punish_nuker(guild, RAIDER, "raid"), timeout=2)
        bloque.set()

    try:
        asyncio.run(scenario())
    finally:
        sv2._write_incident = ancien
    restaurateur.restore_burst.assert_awaited_once()


def test_incident_sans_carte_en_double():
    import cogs.security_v2_runtime as sv2

    automod = SimpleNamespace(log_action=AsyncMock())
    db = SimpleNamespace(fetchone=AsyncMock(return_value=None), execute=AsyncMock(return_value=SimpleNamespace(lastrowid=3)))
    bot = SimpleNamespace(db=db, get_cog=lambda nom: automod if nom == "Automod" else None)
    guild = SimpleNamespace(id=10, get_member=lambda _i: None)
    assert asyncio.run(sv2._write_incident(bot, guild, RAIDER, "raid")) == 3
    automod.log_action.assert_not_awaited()


def test_identite_refusee_reessayee_plus_tard():
    # Codex PR 760 : une fois l'auteur banni, rien ne relançait la remise refusée.
    import cogs.automod as am

    guild = SimpleNamespace(id=10, name="Saturn Was Here", icon=None, banner=None)
    appels = []

    async def edit(**_k):
        appels.append(1)
        if len(appels) == 1:
            raise discord.HTTPException(SimpleNamespace(status=429, reason="x"), "x")

    guild.edit = edit
    cog = _cog_identite(guild)
    vrai_sleep = asyncio.sleep

    async def sleep_rapide(_s):
        await vrai_sleep(0)

    async def scenario():
        am.asyncio.sleep = sleep_rapide
        try:
            await cog._restaurer_identite_serveur(guild, RAIDER)
            await cog._identite_reessais[guild.id]
        finally:
            am.asyncio.sleep = vrai_sleep

    asyncio.run(scenario())
    assert len(appels) == 2


def test_changement_par_le_proprietaire_annule_la_remise_en_attente():
    # Revue de sécurité : une remise retentée ne doit jamais écraser un choix du propriétaire.
    cog = _cog()
    cog.get_automod_cached = AsyncMock(return_value={"antinuke": 1})
    cog.get_audit_actor = AsyncMock(return_value=SimpleNamespace(id=OWNER))
    cog.is_antinuke_exempt = AsyncMock(return_value=True)
    cog._noter_action_destructrice_admin = AsyncMock()
    avant = SimpleNamespace(id=10, name="Ancien", icon=None, banner=None, splash=None, description=None)
    apres = SimpleNamespace(id=10, name="Nouveau choisi", icon=None, banner=None, splash=None, description=None)
    cog._identite_avant_rafale = {10: {"_depuis": 0, "_acteurs": {RAIDER}, "name": "Ancien"}}

    async def scenario():
        reessai = asyncio.create_task(asyncio.sleep(3600))
        cog._identite_reessais = {10: reessai}
        await cog._garde_identite_serveur(avant, apres)
        await asyncio.sleep(0)
        return reessai.cancelled()

    assert asyncio.run(scenario())
    assert 10 not in cog._identite_avant_rafale


def test_remise_par_sentrix_ou_auteur_inconnu_n_annule_rien():
    # Revue de sécurité : SentriX remet le nom lui-même ; un auteur inconnu est exempté par prudence.
    for auteur in (SimpleNamespace(id=SENTRIX), None):
        cog = _cog()
        cog.get_automod_cached = AsyncMock(return_value={"antinuke": 1})
        cog.get_audit_actor = AsyncMock(return_value=auteur)
        cog.is_antinuke_exempt = AsyncMock(return_value=True)
        cog._noter_action_destructrice_admin = AsyncMock()
        avant = SimpleNamespace(id=10, name="Saturn", icon=None, banner=None, splash=None, description=None)
        apres = SimpleNamespace(id=10, name="Ancien", icon=None, banner=None, splash=None, description=None)
        cog._identite_avant_rafale = {10: {"_depuis": 0, "_acteurs": {RAIDER}, "name": "Ancien"}}

        async def scenario():
            reessai = asyncio.create_task(asyncio.sleep(3600))
            cog._identite_reessais = {10: reessai}
            await cog._garde_identite_serveur(avant, apres)
            await asyncio.sleep(0)
            annule = reessai.cancelled()
            reessai.cancel()
            return annule

        assert not asyncio.run(scenario())
        assert 10 in cog._identite_avant_rafale


def test_changement_pendant_la_remise_rejoue_apres():
    # Codex PR 760 : une icône changée pendant le PATCH du nom restait en place.
    icone_avant, icone_raid = object(), object()
    guild = SimpleNamespace(id=10, name="Saturn Was Here", icon=icone_raid, banner=None)
    cog = _cog_identite(guild)
    attente = asyncio.Event()
    envois = []

    async def edit(**k):
        envois.append(sorted(k.keys() - {"reason"}))
        if len(envois) == 1:
            await attente.wait()
        guild.name = k.get("name", guild.name)
        guild.icon = k.get("icon", guild.icon)

    guild.edit = edit

    async def scenario():
        premiere = asyncio.create_task(cog._restaurer_identite_serveur(guild, RAIDER))
        await asyncio.sleep(0)
        cog._identite_avant_rafale[guild.id]["icon"] = icone_avant  # icône du raideur arrivée en retard
        cog.bot.get_cog = lambda _n: SimpleNamespace(image_gardee=lambda *_a: b"png")
        await cog._restaurer_identite_serveur(guild, RAIDER)
        attente.set()
        await premiere

    asyncio.run(scenario())
    assert envois == [["name"], ["icon"]]


def test_reessai_d_un_ancien_raid_remplace():
    # Codex PR 760 : la tentative d'un raid précédent bloquait celle du nouveau.
    guild = SimpleNamespace(id=10, name="X", icon=None, banner=None)
    cog = _cog()

    async def scenario():
        ancien = asyncio.create_task(asyncio.sleep(3600))
        ancien._sentrix_reference = {"ancien": True}
        cog._identite_reessais = {10: ancien}
        nouvelle = {"_depuis": 0, "_acteurs": set()}
        cog._planifier_reessai_identite(guild, nouvelle)
        await asyncio.sleep(0)
        remplacant = cog._identite_reessais[10]
        resultat = (ancien.cancelled(), remplacant is not ancien, remplacant._sentrix_reference is nouvelle)
        remplacant.cancel()
        return resultat

    assert asyncio.run(scenario()) == (True, True, True)


def test_choix_du_proprietaire_pendant_la_remise_jamais_rejoue():
    # Revue de sécurité PR 760 : une demande notée pendant le PATCH rejouait l'ancienne
    # identité même après que le propriétaire en avait choisi une nouvelle.
    icone_raid = object()
    guild = SimpleNamespace(id=10, name="Saturn Was Here", icon=icone_raid, banner=None)
    cog = _cog_identite(guild)
    attente = asyncio.Event()
    envois = []

    async def edit(**k):
        envois.append(sorted(k.keys() - {"reason"}))
        if len(envois) == 1:
            await attente.wait()

    guild.edit = edit

    async def scenario():
        premiere = asyncio.create_task(cog._restaurer_identite_serveur(guild, RAIDER))
        await asyncio.sleep(0)
        await cog._restaurer_identite_serveur(guild, RAIDER)  # demande notée pendant le PATCH
        cog._identite_avant_rafale.pop(guild.id)  # le propriétaire choisit une nouvelle identité
        attente.set()
        await asyncio.wait_for(premiere, 5)

    asyncio.run(scenario())
    assert envois == [["name"]]


def test_reglages_suivent_les_salons_recrees(tmp_path):
    # 06/12/2026 : après un raid, panels et logs pointaient encore vers les salons supprimés.
    from cogs.antinuke_emergency_v55 import remapper_salons_config
    from database.db import Database

    async def scenario():
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        await db.execute("CREATE TABLE cfg_test(guild_id INTEGER, log_channel_id INTEGER, category_id INTEGER)")
        await db.execute("CREATE TABLE cfg_texte(guild_id TEXT, salon_channel_id TEXT)")
        await db.execute("CREATE TABLE sans_guild(channel_id INTEGER)")
        await db.execute("INSERT INTO cfg_test VALUES (10, 111, 222)")
        await db.execute("INSERT INTO cfg_test VALUES (99, 111, 222)")  # autre serveur
        await db.execute("INSERT INTO cfg_texte VALUES ('10', '111')")
        await db.execute("INSERT INTO sans_guild VALUES (111)")
        await remapper_salons_config(db, 10, {111: 555, 222: 666, 333: 333})
        lignes = [tuple(r) for r in await db.fetchall("SELECT * FROM cfg_test ORDER BY guild_id")]
        texte = tuple(await db.fetchone("SELECT * FROM cfg_texte"))
        libre = tuple(await db.fetchone("SELECT * FROM sans_guild"))
        await db.close()
        return lignes, texte, libre

    lignes, texte, libre = asyncio.run(scenario())
    assert lignes == [(10, 555, 666), (99, 111, 222)]
    assert texte == ("10", "555")
    assert libre == (111,)


def test_panels_republies_une_seule_fois_apres_le_raid():
    # Deux bots sanctionnés ensemble : chaque panel ne doit être republié qu'une fois à la fois.
    import cogs.antinuke_emergency_v55 as v55

    r = _restaurateur_vide()
    actifs, max_actifs, verif = [0], [0], []

    async def refresh_guild(_guild, *, published_only):
        assert published_only
        actifs[0] += 1
        max_actifs[0] = max(max_actifs[0], actifs[0])
        await asyncio.sleep(0.01)
        actifs[0] -= 1

    cogs = {
        "PanelsRefresh": SimpleNamespace(refresh_guild=refresh_guild),
        "HoneypotVerification": SimpleNamespace(refresh_existing_panels=AsyncMock(side_effect=lambda g: verif.append(g))),
    }
    r.bot.get_cog = cogs.get
    ancien, v55.remapper_salons_config = v55.remapper_salons_config, AsyncMock(return_value=1)
    try:
        guild = _guild()

        async def scenario():
            await asyncio.gather(
                r._reconfigurer_apres_raid(guild, {1: 2}), r._reconfigurer_apres_raid(guild, {3: 4})
            )

        asyncio.run(scenario())
    finally:
        v55.remapper_salons_config = ancien
    assert max_actifs[0] == 1 and len(verif) == 2


def test_restauration_lance_la_reconfiguration_des_salons_recrees():
    guild = _guild()
    guild.get_channel = Mock(return_value=None)
    guild.get_role = Mock(return_value=None)
    r = _restaurateur_vide()

    async def filet(_g, channel_map, *_a, **_k):
        channel_map[111] = SimpleNamespace(id=555)
        channel_map[222] = SimpleNamespace(id=222)  # salon jamais supprimé
        return {}

    r._restaurer_depuis_empreinte = filet
    r._rollback_once = AsyncMock(return_value={})
    r._balayage_audit = AsyncMock(return_value={})
    r._reconcile_restored_channels = AsyncMock()
    r._appliquer_ecrasements = AsyncMock(return_value={})
    r._send_summary = AsyncMock()
    r._reconfigurer_apres_raid = AsyncMock()
    r.bot.db = SimpleNamespace(fetchone=AsyncMock(return_value=None))
    import cogs.antinuke_emergency_v55 as v55

    async def scenario():
        await r.restore_burst(guild, RAIDER, "raid")
        await asyncio.sleep(0)

    ancien_delais, v55.RESTORE_DRAIN_DELAYS = v55.RESTORE_DRAIN_DELAYS, (0,)
    try:
        asyncio.run(scenario())
    finally:
        v55.RESTORE_DRAIN_DELAYS = ancien_delais
    # 30/12/2026 : l'appel transmet aussi les rôles recréés, le début du raid et son auteur
    # (messages repostés) ; seuls les salons vraiment recréés comptent, comme avant.
    r._reconfigurer_apres_raid.assert_awaited_once()
    appel = r._reconfigurer_apres_raid.await_args
    assert appel.args == (guild, {111: 555})
    assert appel.kwargs["roles_recrees"] == {} and appel.kwargs["auteur"] == RAIDER


def test_anciens_reglages_et_chaines_de_recreation_suivis(tmp_path):
    # Codex PR 761 : welcome_channel (sans _id) ignoré, et A → B → C laissait B (supprimé).
    from cogs.antinuke_emergency_v55 import remapper_salons_config
    from database.db import Database

    async def scenario():
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        await db.execute("CREATE TABLE cfg_ancien(guild_id INTEGER, welcome_channel INTEGER, panel_channel_id INTEGER)")
        await db.execute("INSERT INTO cfg_ancien VALUES (10, 111, 111)")
        await remapper_salons_config(db, 10, {111: 555, 555: 777})
        ligne = tuple(await db.fetchone("SELECT * FROM cfg_ancien"))
        await db.close()
        return ligne

    assert asyncio.run(scenario()) == (10, 777, 777)


def _ping(guild, auteur, **k):
    base = dict(id=5, guild=guild, author=auteur, webhook_id=None, mention_everyone=False,
                mentions=[SimpleNamespace(id=123)], role_mentions=[], content="<@123>", delete=AsyncMock(),
                channel=SimpleNamespace(id=3))
    base.update(k)
    return SimpleNamespace(**base)


def test_bot_qui_pingue_en_rafale_sans_invitation_est_sanctionne():
    # 07/12/2026 : 2 000 pings en 10 s sans lien discord.gg ne déclenchaient rien.
    guild = _guild()
    raider = _bot_admin(guild)
    cog = _cog()
    cog.punish_nuker = AsyncMock()

    async def scenario():
        return [await cog._message_de_bot_raideur(_ping(guild, raider)) for _ in range(5)]

    assert asyncio.run(scenario()) == [False] * 4 + [True]
    cog.punish_nuker.assert_awaited_once()
    assert cog.punish_nuker.await_args.args[2] == "Bot qui pingue en rafale"


def test_bot_d_annonces_qui_pingue_une_fois_n_est_pas_touche():
    guild = _guild()
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    message = _ping(guild, _bot_admin(guild), mention_everyone=True, mentions=[], content="@everyone nouvelle vidéo")
    assert asyncio.run(cog._message_de_bot_raideur(message)) is False
    cog.punish_nuker.assert_not_awaited()


def test_un_humain_qui_pingue_vite_n_est_pas_traite_en_raideur():
    guild = _guild()
    humain = _bot_admin(guild)
    humain.bot = False
    cog = _cog()
    cog.punish_nuker = AsyncMock()

    async def scenario():
        return [await cog._message_de_bot_raideur(_ping(guild, humain)) for _ in range(6)]

    assert asyncio.run(scenario()) == [False] * 6
    cog.punish_nuker.assert_not_awaited()


def test_webhook_d_un_bot_qui_pingue_en_rafale_est_supprime():
    guild = _guild()
    cog = _cog()
    cog.get_automod_cached = AsyncMock(return_value={"antinuke": 1})
    webhook = SimpleNamespace(user=SimpleNamespace(id=RAIDER, bot=True), delete=AsyncMock())
    cog.bot.fetch_webhook = AsyncMock(return_value=webhook)

    async def scenario():
        rep = [await cog._message_de_bot_raideur(_ping(guild, SimpleNamespace(id=9), webhook_id=77, mentions=[],
                                                       role_mentions=[SimpleNamespace(id=5)])) for _ in range(5)]
        for tache in list(cog.__dict__.get("_taches_purge", ())):
            tache.cancel()
        return rep

    assert asyncio.run(scenario()) == [False] * 4 + [True]
    webhook.delete.assert_awaited_once()


def test_mention_neutralisee_ne_compte_pas_comme_ping():
    # Codex PR 763 : un bot de logs qui recopie « <@123> » sans pinguer (AllowedMentions.none)
    # n'a ni mentions résolues ni rôle : il ne doit pas être banni.
    guild = _guild()
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    bot_logs = _bot_admin(guild)

    async def scenario():
        return [await cog._message_de_bot_raideur(_ping(guild, bot_logs, mentions=[], raw_mentions=[123]))
                for _ in range(8)]

    assert asyncio.run(scenario()) == [False] * 8
    cog.punish_nuker.assert_not_awaited()


def test_salons_des_premiers_pings_gardes_pour_la_purge():
    # Codex PR 763 : sans ban (expulsion de repli), les 4 pings d'avant le seuil restaient.
    guild = _guild()
    raider = _bot_admin(guild)
    cog = _cog()
    cog.punish_nuker = AsyncMock()

    async def scenario():
        for salon in range(1, 6):
            await cog._message_de_bot_raideur(_ping(guild, raider, channel=SimpleNamespace(id=salon)))
        for tache in list(cog.__dict__.get("_taches_purge", ())):
            tache.cancel()

    asyncio.run(scenario())
    _debut, salons, _depuis = cog._salons_raid[(guild.id, raider.id)]
    assert salons == {1, 2, 3, 4, 5}


def test_auteurs_inactifs_oublies_par_le_compteur_de_pings():
    # Codex PR 763 : chaque webhook qui pinguait laissait une entrée pour toujours.
    cog = _cog()
    guild = _guild()
    horloge = [1000.0]
    with patch("cogs.automod.time.monotonic", lambda: horloge[0]):
        for i in range(400):
            cog._rafale_de_pings(_ping(guild, None), ("webhook", i))
        horloge[0] += 60
        for i in range(400, 600):
            cog._rafale_de_pings(_ping(guild, None), ("webhook", i))
    assert len(cog._rafales_pings._evenements) <= 200


def test_creation_de_salons_en_rafale_sanctionne_une_seule_fois():
    # 07/12/2026 : 300 salons en 10 s étaient notés pour la restauration, jamais sanctionnés.
    guild = _guild()
    r = _restaurateur_vide()
    r.bot.db.execute = AsyncMock()
    automod = SimpleNamespace(punish_nuker=AsyncMock(), _bot_is_allowlisted=AsyncMock(return_value=False))
    r.bot.get_cog = lambda nom: automod if nom == "Automod" else None

    async def scenario():
        for i in range(3):
            await r._record(guild, RAIDER, "channel_create", 100 + i, {})
        await asyncio.sleep(0)
        avant = automod.punish_nuker.await_count
        for i in range(3, 300):
            await r._record(guild, RAIDER, "channel_create", 100 + i, {})
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return avant

    assert asyncio.run(scenario()) == 0
    automod.punish_nuker.assert_awaited_once_with(guild, RAIDER, "Création de salons en rafale")


def test_bot_de_sauvegarde_autorise_peut_creer_des_salons_en_rafale():
    guild = _guild()
    r = _restaurateur_vide()
    r.bot.db.execute = AsyncMock()
    automod = SimpleNamespace(punish_nuker=AsyncMock(), _bot_is_allowlisted=AsyncMock(return_value=True))
    r.bot.get_cog = lambda nom: automod if nom == "Automod" else None

    async def scenario():
        for i in range(10):
            await r._record(guild, RAIDER, "channel_create", 100 + i, {})
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(scenario())
    automod.punish_nuker.assert_not_awaited()


def test_salons_du_raid_supprimes_en_parallele():
    import json as _json

    guild = _guild()
    r = _restaurateur_vide()
    lignes = [
        {"id": i, "action_type": "channel_create", "target_id": 1000 + i, "payload_json": _json.dumps({"id": 1000 + i}),
         "created_at": 0}
        for i in range(20)
    ]
    r.bot.db.fetchall = AsyncMock(return_value=lignes)
    r.bot.db.execute = AsyncMock()
    en_cours, pic = [0], [0]

    async def supprimer(**_k):
        en_cours[0] += 1
        pic[0] = max(pic[0], en_cours[0])
        await asyncio.sleep(0.01)
        en_cours[0] -= 1

    guild.get_channel = Mock(side_effect=lambda i: SimpleNamespace(id=i, delete=supprimer) if i >= 1000 else None)
    guild.get_role = Mock(return_value=None)
    resultat = asyncio.run(r._rollback_once(guild, RAIDER, {}, {}, {}, depuis=0))
    assert resultat["channels_deleted"] == 20
    assert 1 < pic[0] <= 8


# ---------------------------------------------------------------- test réel, 13/12/2026 16:23 UTC
# Deux détections (créations puis suppressions) arrivées pendant la même rafale : la
# seconde attendait le verrou pendant la restauration de la première (48 s), puis,
# le délai de 20 s passé, relançait sanction, restauration et carte d'incident.


def test_detection_en_file_pendant_la_restauration_ne_relance_rien(monkeypatch):
    import cogs.automod as automod_mod
    import cogs.security_v2_runtime as sv2

    monkeypatch.setattr(automod_mod, "NUKE_PUNISH_COOLDOWN_SECONDS", 0.0)  # restauration > délai
    guild = _guild()
    present = {"oui": True}
    raider = _bot_admin(guild)
    guild.get_member = Mock(side_effect=lambda _i: raider if present["oui"] else None)
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)

    async def bannir(*_a):
        await asyncio.sleep(0.01)  # la seconde détection arrive pendant la sanction
        cog.__dict__.setdefault("_nukers_bannis", {})[(guild.id, RAIDER)] = __import__("time").monotonic()
        present["oui"] = False
        return True

    cog._sanctionner_nuker = AsyncMock(side_effect=bannir)
    cog._deranker_inviteur = AsyncMock()
    cog._neutraliser_webhooks = AsyncMock()
    cog._purger_messages_raideur = AsyncMock()
    cog._restaurer_identite_serveur = AsyncMock()
    cog.nuke_tracker = SimpleNamespace(reinitialiser=lambda _c: None)

    async def restaurer(*_a, **_k):
        await asyncio.sleep(0.05)

    restaurateur = SimpleNamespace(restore_burst=AsyncMock(side_effect=restaurer))
    cog.bot.get_cog = lambda nom: restaurateur if nom == "AntiNukeEmergencyV55" else None
    journal = AsyncMock()
    monkeypatch.setattr(sv2, "_write_incident", journal)

    async def deux_detections():
        await asyncio.gather(
            cog.punish_nuker(guild, RAIDER, "Création de salons en rafale"),
            cog.punish_nuker(guild, RAIDER, "Suppression massive de salons"),
        )

    asyncio.run(deux_detections())
    assert cog._sanctionner_nuker.await_count == 1
    assert restaurateur.restore_burst.await_count == 1
    assert journal.await_count == 1
    # Webhooks pas marqués neutralisés : la détection en file retente leur nettoyage.
    assert cog._neutraliser_webhooks.await_count == 2


# ---------------------------------------------------------------- test réel, 13/12/2026 22:05 UTC
# Saturn banni 3 s après le début du raid, mais 206 pings : la suppression de son
# webhook a pris un 429 et n'a jamais été retentée. La restauration attendait aussi
# webhooks et purge : 77 s entre le ban et les salons.


def test_webhook_refuse_en_429_est_retente():
    guild = _guild()
    refus = discord.HTTPException(SimpleNamespace(status=429, reason="x"), "x")
    webhook = SimpleNamespace(id=50, channel_id=7, user=SimpleNamespace(id=RAIDER),
                              delete=AsyncMock(side_effect=[refus, None]))
    guild.webhooks = AsyncMock(side_effect=[[webhook], [webhook]])
    guild.get_channel = Mock(return_value=None)
    cog = _cog()
    cog._RETENTES_WEBHOOKS_S = (0.0,)
    asyncio.run(cog._neutraliser_webhooks(guild, RAIDER))
    assert webhook.delete.await_count == 2
    assert (guild.id, RAIDER) in cog._webhooks_neutralises


def test_la_restauration_n_attend_pas_le_nettoyage_des_webhooks():
    import cogs.security_v2_runtime as sv2

    guild = _guild()
    guild.get_member = Mock(return_value=None)
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog._sanctionner_nuker = AsyncMock(return_value=True)
    cog._restaurer_identite_serveur = AsyncMock()
    cog._purger_messages_raideur = AsyncMock()
    bloque = asyncio.Event()

    async def webhooks_en_429(*_a):
        await bloque.wait()

    cog._neutraliser_webhooks = webhooks_en_429
    restaurateur = SimpleNamespace(restore_burst=AsyncMock(), differer_restauration=Mock())
    cog.bot.get_cog = lambda nom: restaurateur if nom == "AntiNukeEmergencyV55" else None
    ancien, sv2._write_incident = sv2._write_incident, AsyncMock()

    async def scenario():
        await asyncio.wait_for(cog.punish_nuker(guild, RAIDER, "raid"), timeout=2)
        bloque.set()

    try:
        asyncio.run(scenario())
    finally:
        sv2._write_incident = ancien
    restaurateur.restore_burst.assert_awaited_once()


def test_un_seul_rapport_tant_qu_une_restauration_tourne(monkeypatch):
    import cogs.automod as automod_mod

    monkeypatch.setattr(automod_mod, "RAPPORT_RAID_CALME_S", 0.01)
    guild = _guild()
    cog = _cog()
    verrou = asyncio.Lock()
    restaurateur = SimpleNamespace(_restore_locks={guild.id: verrou})
    cog.bot.get_cog = lambda nom: restaurateur if nom == "AntiNukeEmergencyV55" else None
    cog.log_action = AsyncMock()

    async def scenario():
        await verrou.acquire()  # restauration du premier bot en cours
        cog.noter_rapport_raid(guild, "Restauration terminée (bot 1)", compte=1)
        await asyncio.sleep(0.05)
        cog.noter_rapport_raid(guild, "Restauration terminée (bot 2)", compte=2)
        verrou.release()
        await asyncio.sleep(1.2)

    asyncio.run(scenario())
    assert cog.log_action.await_count == 1
    champs = {f.name: f.value for f in cog.log_action.await_args.args[1].fields}
    assert "bot 1" in str(champs) and "bot 2" in str(champs)
