"""04/12/2026 : raid réel par un bot invité avec « Administrateur ».

1. Il passait l'anti-bot : l'immunité « accès total » couvrait aussi les bots.
2. Ses « @everyone @here discord.gg/… » ne passaient par aucun filtre.
3. Son ban échouait (rôle au-dessus de SentriX) et la restauration se relançait
   toutes les 20 s pendant qu'il continuait : salons en double.
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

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
    return guild


def _bot_admin(guild):
    bot = Mock(spec=discord.Member)
    bot.id = RAIDER
    bot.bot = True
    bot.guild = guild
    bot.roles = []
    bot.guild_permissions = SimpleNamespace(administrator=True, manage_guild=True)
    return bot


def _cog():
    bot = SimpleNamespace(user=SimpleNamespace(id=SENTRIX), db=SimpleNamespace(fetchone=AsyncMock(return_value=None)))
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

    async def filet(*_a):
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

    async def filet(_g, channel_map, *_a):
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

    async def filet(_g, channel_map, *_a):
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
    assert vus[1] == {}  # le filet peut recréer l'ancien salon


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
