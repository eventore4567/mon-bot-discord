"""30/12/2026 (Jayden) : « SentriX doit vraiment restaurer tout, surtout ses trucs à lui »,
« refaire les panneaux des autres bots » et « refaire les messages des salons config »."""
from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402
import pytest  # noqa: E402

from cogs import antinuke_emergency_v55 as v55, rolepanel_notifications, setup_v2_core  # noqa: E402
from cogs.panels_refresh import PanelsRefresh  # noqa: E402
from cogs.tickets import Tickets  # noqa: E402
from database.db import Database  # noqa: E402
from utils import coffre_messages  # noqa: E402

SERVEUR, SENTRIX, AUTRE_BOT = 900000000000000001, 900000000000000002, 900000000000000003


def _id(age_s: float, n: int = 0) -> int:
    return discord.utils.time_snowflake(
        discord.utils.utcnow() - __import__("datetime").timedelta(seconds=age_s)
    ) + n


REGLEMENT, NOTIFS, NEUF, NEUF_NOTIFS = _id(9e6), _id(9e6, 1), _id(5, 1), _id(5, 2)
ROLE, ROLE_NEUF = _id(9e6, 7), _id(5, 7)


def _msg(ident, auteur=1, bot=False, **k):
    return {"id": str(ident), "type": 0, "flags": 0, "author": {"id": str(auteur), "bot": bot}, **k}


TICKETS_AUTRE_BOT = dict(
    embeds=[{"type": "rich", "title": "Besoin d'aide ?", "description": "Ouvrez un ticket", "color": 255}],
    components=[{"type": 1, "components": [
        {"type": 2, "style": 1, "label": "Achat", "custom_id": "tk:1", "emoji": {"name": "🛒"}},
        {"type": 2, "style": 1, "label": "Support", "custom_id": "tk:2", "emoji": {"name": "x", "id": "5"}},
    ]}],
)


def _salon(guild, ident, nom, *, ecrire=False):
    salon = Mock(spec=discord.TextChannel)
    salon.id, salon.name, salon.guild, salon.last_message_id = ident, nom, guild, 1
    salon.overwrites = {}
    salon.overwrites_for.return_value = discord.PermissionOverwrite(send_messages=None if ecrire else False)
    salon.permissions_for.return_value = discord.Permissions(
        view_channel=True, send_messages=ecrire, read_message_history=True
    )
    return salon


class _Http:
    def __init__(self, messages):
        self.messages, self.envois, self.add_reaction, self.n = messages, [], AsyncMock(), 0

    async def logs_from(self, salon, limite):
        return self.messages.get(salon, [])[:limite]

    async def get_message(self, salon, ident):
        return next(m for m in self.messages.get(salon, []) if int(m["id"]) == ident)

    async def request(self, route, *, json):
        self.n += 1
        self.envois.append((route.url.split("/channels/")[1].split("/")[0], json))
        return {"id": str(NEUF + 1000 + self.n)}


async def _monde(tmp_path, messages, salons=((REGLEMENT, "règlement", False),)):
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    await coffre_messages.installer(db)
    guild = SimpleNamespace(
        id=SERVEUR, me=object(), chunked=True, member_count=100, categories=[],
        default_role=SimpleNamespace(id=SERVEUR, managed=False, permissions=discord.Permissions.none(), members=[]),
    )
    guild.text_channels = [_salon(guild, i, n, ecrire=e) for i, n, e in salons]
    par_id = {c.id: c for c in guild.text_channels} | {
        NEUF: _salon(guild, NEUF, "règlement"), NEUF_NOTIFS: _salon(guild, NEUF_NOTIFS, "notifs")
    }
    guild.get_channel = par_id.get
    bot = SimpleNamespace(
        db=db, user=SimpleNamespace(id=SENTRIX), http=_Http(messages), get_cog=lambda _n: None,
        get_guild=lambda i: guild if i == SERVEUR else None, guilds=[guild], add_view=Mock(),
        wait_until_ready=AsyncMock(),
    )
    return bot, guild


@pytest.fixture(autouse=True)
def _sans_attente(monkeypatch):
    vrai = asyncio.sleep
    monkeypatch.setattr(coffre_messages.asyncio, "sleep", lambda _s: vrai(0))


def test_reglement_reposte_apres_le_raid_sans_celui_du_raideur(tmp_path):
    async def scenario():
        messages = {REGLEMENT: [
            _msg(_id(300), content="RAID"),  # trop récent pour être copié
            _msg(_id(9000), content=f"Règle 2 : lire <#{REGLEMENT}> <@&{ROLE}>"),
            _msg(_id(9500), content="Règle 1", reactions=[{"me": True, "emoji": {"name": "✅", "id": None}}]),
            _msg(_id(9600), content="x" * 3000),
        ]}
        bot, guild = await _monde(tmp_path, messages)
        etat = {}
        await coffre_messages.capturer(bot, guild, etat)
        assert (await bot.db.fetchone("SELECT COUNT(*) AS n FROM sentrix_coffre_messages"))["n"] == 3
        nouveaux = await coffre_messages.republier(
            bot, guild, {REGLEMENT: NEUF}, roles={ROLE: ROLE_NEUF}, avant=time.time() - 60
        )
        envois = [e for _c, e in bot.http.envois]
        # Dans l'ordre, liens vers le salon recréé, sans mention.
        assert [e.get("content") for e in envois] == [None, "Règle 1", f"Règle 2 : lire <#{NEUF}> <@&{ROLE_NEUF}>"]
        assert len(envois[0]["components"][0]["content"]) == 3000
        assert all(e["allowed_mentions"] == {"parse": []} for e in envois)
        bot.http.add_reaction.assert_awaited_once()
        assert len(nouveaux) == 3

        # Même incident rejoué : rien en double. Salon recréé supprimé à son tour : tout revient.
        assert await coffre_messages.republier(bot, guild, {REGLEMENT: NEUF}, avant=time.time() - 60) == {}
        assert len(await coffre_messages.republier(bot, guild, {NEUF: NEUF_NOTIFS}, avant=time.time() - 60)) == 3
        # Codex (PR 833) : le coffre gardait les identifiants du premier raid, et ces liens étaient morts.
        assert bot.http.envois[-1][1]["content"] == f"Règle 2 : lire <#{NEUF_NOTIFS}> <@&{ROLE_NEUF}>"
        await bot.db.close()

    asyncio.run(scenario())


def test_discussions_et_logs_ne_sont_jamais_copies(tmp_path):
    async def scenario():
        salons = ((REGLEMENT, "général", True), (NOTIFS, "mod-logs", False))
        bot, guild = await _monde(tmp_path, {
            REGLEMENT: [_msg(_id(9000), content="salut")], NOTIFS: [_msg(_id(9000), content="log")],
        }, salons)
        assert await coffre_messages.capturer(bot, guild, {}) == 0
        await bot.db.close()

    asyncio.run(scenario())


def test_panneau_de_roles_sentrix_reposte_et_rebranche(tmp_path):
    """Le panneau vit dans un salon où tout le monde écrit : il est gardé quand même."""
    async def scenario():
        ancien = _id(9000)
        panneau = _msg(ancien, SENTRIX, True, embeds=[{"type": "rich", "title": "Notifications"}], components=[
            {"type": 1, "id": 1, "components": [{"type": 2, "id": 2, "style": 2, "label": "A", "custom_id": "notif:a"}]}
        ])
        bot, guild = await _monde(tmp_path, {NOTIFS: [panneau]}, ((NOTIFS, "général", True),))
        await bot.db.execute(rolepanel_notifications._SCHEMA)
        await bot.db.execute(
            "INSERT INTO notification_role_panels VALUES (?,?,?,?,1,1)", (ancien, SERVEUR, NOTIFS, f"[{ROLE}]")
        )
        assert await coffre_messages.capturer(bot, guild, {}) == 1
        restaurateur = v55.AntiNukeEmergencyV55(bot)
        restaurateur._republier_messages, vrai = AsyncMock(), restaurateur._republier_messages
        await restaurateur._reconfigurer_apres_raid(
            guild, {NOTIFS: NEUF_NOTIFS}, roles_recrees={ROLE: ROLE_NEUF}, avant=time.time() - 60
        )
        # Rebranchement au démarrage neutralisé : il demande un vrai serveur Discord.
        rolepanel_notifications._restore_saved_views, garde = AsyncMock(), rolepanel_notifications._restore_saved_views
        try:
            await vrai(guild, {NOTIFS: NEUF_NOTIFS}, {ROLE: ROLE_NEUF}, time.time() - 60, 0)
            rolepanel_notifications._restore_saved_views.assert_awaited_once_with(bot, SERVEUR)
        finally:
            rolepanel_notifications._restore_saved_views = garde
        ligne = await bot.db.fetchone("SELECT * FROM notification_role_panels")
        salon, envoi = bot.http.envois[0]
        assert salon == str(NEUF_NOTIFS)
        assert envoi["components"][0]["components"][0]["custom_id"] == "notif:a"
        assert (ligne["message_id"], ligne["channel_id"], ligne["role_ids_json"]) == (
            NEUF + 1001, NEUF_NOTIFS, f"[{ROLE_NEUF}]"
        )
        # Codex (PR 833) : retiré par le staff juste après, il revenait au raid suivant.
        await restaurateur.on_raw_message_delete(SimpleNamespace(channel_id=NEUF_NOTIFS, message_id=NEUF + 1001))
        assert (await bot.db.fetchone("SELECT supprime_le FROM sentrix_coffre_messages"))["supprime_le"] > 0
        await bot.db.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("tickets_coupes", [False, True])
def test_panneau_de_tickets_d_un_autre_bot_refait_par_sentrix(tmp_path, tickets_coupes):
    async def scenario():
        bot, guild = await _monde(tmp_path, {REGLEMENT: [_msg(_id(9000), AUTRE_BOT, True, **TICKETS_AUTRE_BOT)]})
        guild.categories = [SimpleNamespace(id=42, name="🎫 Tickets")]
        await setup_v2_core.ensure_schema(bot)
        setup_v2_core._MODULE_ROW_CACHE.clear()
        if tickets_coupes:
            await bot.db.execute(
                "INSERT INTO module_settings (guild_id,module,enabled,updated_by,updated_at) VALUES (?,'tickets',0,1,1)",
                (SERVEUR,),
            )
        cog = Tickets.__new__(Tickets)
        cog.bot = bot
        rafraichir = PanelsRefresh.__new__(PanelsRefresh)
        rafraichir.bot = bot
        rafraichir.refresh_one = AsyncMock(return_value=("recreated", SimpleNamespace(id=77)))
        bot.get_cog = {"Tickets": cog, "PanelsRefresh": rafraichir}.get
        await coffre_messages.capturer(bot, guild, {})
        # Le bot attaquant n'est jamais refait.
        assert await coffre_messages.republier(bot, guild, {REGLEMENT: NEUF}, avant=time.time(), auteurs={AUTRE_BOT}) == {}
        nouveaux = await coffre_messages.republier(bot, guild, {REGLEMENT: NEUF}, avant=time.time())
        panneaux = await bot.db.fetchall("SELECT * FROM ticket_panels_v2")
        types = await bot.db.fetchall("SELECT * FROM ticket_types ORDER BY position")
        if tickets_coupes:
            # Choix du propriétaire respecté. 30/12/2026 (Jayden) : « s'il ne peut pas refaire
            # les autres bots, enlève » ; plus de texte reposté sans ses boutons.
            assert not panneaux and not types and not bot.http.envois
        else:
            assert list(nouveaux.values()) == [77] and not bot.http.envois
            assert [(p["title"], p["channel_id"]) for p in panneaux] == [("Besoin d'aide ?", NEUF)]
            assert [(t["name"], t["emoji"], t["category_id"]) for t in types] == [("Achat", "🛒", 42), ("Support", "🎫", 42)]
            assert await setup_v2_core.module_enabled(bot, SERVEUR, "tickets")
        await bot.db.close()

    asyncio.run(scenario())


def test_panneau_de_tickets_sentrix_laisse_a_son_module(tmp_path):
    """PanelsRefresh le republie déjà : le reposter aussi ferait un doublon."""
    async def scenario():
        ident = _id(9000)
        bot, guild = await _monde(tmp_path, {REGLEMENT: [_msg(ident, SENTRIX, True, content="Tickets")]})
        await bot.db.execute(
            "INSERT INTO ticket_panels_v2 (guild_id,channel_id,message_id) VALUES (?,?,?)", (SERVEUR, REGLEMENT, ident)
        )
        await coffre_messages.capturer(bot, guild, {})
        assert await coffre_messages.republier(bot, guild, {REGLEMENT: NEUF}, avant=time.time()) == {}
        assert not bot.http.envois
        await bot.db.close()

    asyncio.run(scenario())


def test_ce_que_le_raid_ou_le_staff_a_touche_ne_revient_pas(tmp_path):
    """Revue de sécurité du 30/12/2026."""
    async def scenario():
        vieux, efface, vide, admin, raideur, webhook = (_id(9e5 - n * 1000) for n in range(6))
        recent, recent_wh = _id(7000), _id(7001)
        maintenant = discord.utils.utcnow().isoformat()
        messages = {REGLEMENT: [
            _msg(vieux, content="v1"), _msg(efface, content="retiré par le staff"), _msg(vide, content="vidé par le raideur"),
            _msg(admin, 50, content="règlement d'un admin piraté"), _msg(recent, 50, content="piège du raideur"),
            _msg(recent_wh, 60, content="piège par webhook", webhook_id="60"),
        ]}
        bot, guild = await _monde(tmp_path, messages)
        await coffre_messages.capturer(bot, guild, {})
        # Vieux message modifié à l'instant : la copie d'avant reste.
        messages[REGLEMENT][0] = _msg(vieux, content="RAID", edited_timestamp=maintenant)
        # Modifié une heure avant le raid par le futur sanctionné : traité comme récent.
        modifie = (discord.utils.utcnow() - __import__("datetime").timedelta(hours=1)).isoformat()
        messages[REGLEMENT].append(_msg(_id(8e5), 50, content="ancien"))
        await coffre_messages.capturer(bot, guild, {})
        messages[REGLEMENT][-1] = _msg(messages[REGLEMENT][-1]["id"], 50, content="lien piégé", edited_timestamp=modifie)
        await coffre_messages.capturer(bot, guild, {})
        await bot.db.execute("UPDATE sentrix_coffre_messages SET supprime_le=? WHERE message_id=?", (int(time.time()) - 5000, efface))
        await coffre_messages.marquer_supprimes(bot.db, [efface, vide])
        await coffre_messages.republier(bot, guild, {REGLEMENT: NEUF}, avant=time.time() - 180, auteurs={50})
        assert [e["content"] for _c, e in bot.http.envois] == ["v1", "vidé par le raideur", "règlement d'un admin piraté"]
        await bot.db.close()

    asyncio.run(scenario())


def test_quinze_messages_de_raid_ne_vident_pas_le_coffre(tmp_path):
    async def scenario():
        messages = {REGLEMENT: [_msg(_id(9000), content="Règle 1")]}
        bot, guild = await _monde(tmp_path, messages)
        await coffre_messages.capturer(bot, guild, {})
        messages[REGLEMENT] = [_msg(_id(60, n), content="RAID") for n in range(15)]
        await coffre_messages.capturer(bot, guild, {})
        ligne = await bot.db.fetchone("SELECT supprime_le FROM sentrix_coffre_messages")
        assert ligne["supprime_le"] == 0
        # Page relue sans lui alors qu'il devrait y être : il a été supprimé.
        messages[REGLEMENT] = [_msg(_id(99000), content="plus ancien")]
        await coffre_messages.capturer(bot, guild, {})
        assert (await bot.db.fetchone("SELECT COUNT(*) AS n FROM sentrix_coffre_messages WHERE supprime_le>0"))["n"] == 1
        await bot.db.close()

    asyncio.run(scenario())


def _role(nom, membres, *, voir, ecrire, staff=False):
    role = Mock(spec=discord.Role)
    role.name, role.managed, role.members = nom, False, [None] * membres
    role.permissions = discord.Permissions(manage_messages=staff)
    role.droits = discord.Permissions(view_channel=voir, send_messages=ecrire)
    return role


@pytest.mark.parametrize("roles, attendu", [
    # Règlement réservé aux vérifiés, publié par une petite équipe.
    ([("Vérifié", 80, True, False, False), ("Rédacteur", 3, True, True, False)], True),
    # Discussion des vérifiés.
    ([("Vérifié", 80, True, True, False)], False),
    # Salon du staff, avec ou sans droits de modération.
    ([("Staff", 5, True, True, True)], False),
    ([("Équipe", 5, True, True, False)], False),
    # Un gros rôle écrit, un autre lit : c'est une discussion.
    ([("Vérifié", 80, True, True, False), ("Muet", 2, True, False, False)], False),
])
def test_seuls_les_salons_vitrine_sont_copies(roles, attendu):
    everyone = _role("@everyone", 100, voir=False, ecrire=False)
    crees = [_role(n, m, voir=v, ecrire=e, staff=s) for n, m, v, e, s in roles]
    salon = Mock(spec=discord.TextChannel)
    salon.guild = SimpleNamespace(default_role=everyone, chunked=True, member_count=100)
    salon.overwrites = {r: None for r in crees}
    salon.overwrites_for.return_value = discord.PermissionOverwrite(view_channel=False)
    salon.permissions_for.side_effect = lambda r: r.droits
    assert coffre_messages.est_vitrine(salon) is attendu


async def _panneau_dans_un_salon_ouvert(tmp_path, ident):
    message = _msg(ident, SENTRIX, True, content=f"Rôle <@&{ROLE}>", components=[{"type": 1, "components": [
        {"type": 3, "custom_id": "menu", "options": [{"label": "Notifs", "value": str(ROLE)}]}]}])
    bot, guild = await _monde(tmp_path, {NOTIFS: [message]}, salons=((NOTIFS, "général", True),))
    await bot.db.execute("CREATE TABLE IF NOT EXISTS sentrix_role_panels (message_id INTEGER, guild_id INTEGER, channel_id INTEGER)")
    await bot.db.execute("INSERT INTO sentrix_role_panels VALUES(?,?,?)", (ident, SERVEUR, NOTIFS))
    return bot, guild


def test_panneau_reste_en_place_suit_les_roles_recrees(tmp_path):
    """Codex (PR 833) : salon intact, rôle recréé ; le menu envoyait encore l'ancien rôle."""
    async def scenario():
        panneau = _id(9000)
        bot, guild = await _panneau_dans_un_salon_ouvert(tmp_path, panneau)
        assert await coffre_messages.suivre_panneaux(bot, guild, {ROLE: ROLE_NEUF}, {panneau}) == 0
        assert await coffre_messages.suivre_panneaux(bot, guild, {5: 6}) == 0 and not bot.http.envois
        assert await coffre_messages.suivre_panneaux(bot, guild, {ROLE: ROLE_NEUF}) == 1
        [(salon, envoi)] = bot.http.envois
        assert salon == str(NOTIFS) and envoi["content"] == f"Rôle <@&{ROLE_NEUF}>" and "embeds" not in envoi
        assert envoi["components"][0]["components"][0]["options"][0]["value"] == str(ROLE_NEUF)
        await bot.db.close()

    asyncio.run(scenario())


def test_panneau_tout_neuf_copie_au_tour_suivant_et_suppression_groupee_suivie(tmp_path, monkeypatch):
    """Codex (PR 833) : il attendait 24 h, et /clear sur ce panneau n'était pas vu."""
    async def scenario():
        panneau = _id(300)
        bot, guild = await _panneau_dans_un_salon_ouvert(tmp_path, panneau)
        etat = {}
        assert await coffre_messages.capturer(bot, guild, etat) == 0
        dans_dix_minutes = time.time() + 600
        monkeypatch.setattr(coffre_messages, "time", SimpleNamespace(time=lambda: dans_dix_minutes))
        assert await coffre_messages.capturer(bot, guild, etat) == 1

        cog = SimpleNamespace(bot=bot, _etat_coffre=etat)
        await v55.AntiNukeEmergencyV55.on_raw_bulk_message_delete(
            cog, SimpleNamespace(channel_id=NOTIFS, message_ids={panneau, 12})
        )
        ligne = await bot.db.fetchone("SELECT supprime_le FROM sentrix_coffre_messages WHERE message_id=?", (panneau,))
        assert ligne["supprime_le"] > 0
        await bot.db.close()

    asyncio.run(scenario())


def test_panneau_enregistre_garde_malgre_quinze_messages_plus_recents(tmp_path):
    """Codex (PR 833) : hors de la page d'un salon vitrine, il n'était pas copié, et sa copie était effacée."""
    async def scenario():
        panneau = _id(90000)
        bot, guild = await _panneau_dans_un_salon_ouvert(tmp_path, panneau)
        guild.text_channels[0].overwrites_for.return_value = discord.PermissionOverwrite(send_messages=False)
        guild.text_channels[0].permissions_for.return_value = discord.Permissions(view_channel=True, read_message_history=True)
        messages = bot.http.messages[NOTIFS]
        messages[:0] = [_msg(_id(9000 + n), content=f"Annonce {n}") for n in range(15)]

        async def copies():
            return {int(r["message_id"]) for r in await bot.db.fetchall("SELECT message_id FROM sentrix_coffre_messages")}

        etat = {}
        await coffre_messages.capturer(bot, guild, etat)
        assert panneau in await copies() and len(await copies()) == 16
        guild.text_channels[0].last_message_id = 2  # le salon a bougé : page relue, ménage refait
        await coffre_messages.capturer(bot, guild, etat)
        assert panneau in await copies()
        await bot.db.close()

    asyncio.run(scenario())


def test_salon_recree_deux_fois_recoit_quand_meme_ses_messages(tmp_path):
    """Codex (PR 833) : A → B → C pendant la restauration laissait C vide, B n'existant plus."""
    async def scenario():
        bot, guild = await _monde(tmp_path, {REGLEMENT: [_msg(_id(9000), content=f"Lire <#{REGLEMENT}>")]})
        await coffre_messages.capturer(bot, guild, {})
        disparu = _id(6, 3)
        nouveaux = await coffre_messages.republier(bot, guild, {REGLEMENT: disparu, disparu: NEUF}, avant=time.time() - 60)
        assert len(nouveaux) == 1
        assert bot.http.envois[0][0] == str(NEUF) and bot.http.envois[0][1]["content"] == f"Lire <#{NEUF}>"
        await bot.db.close()

    asyncio.run(scenario())


def test_annonce_arrivee_pendant_la_lecture_est_copiee_au_tour_suivant(tmp_path):
    """Codex (PR 833) : notée comme déjà lue, elle attendait 24 h."""
    async def scenario():
        bot, guild = await _monde(tmp_path, {REGLEMENT: [_msg(_id(9000), content="Règle 1")]})
        salon, lire = guild.text_channels[0], bot.http.logs_from

        async def lire_puis_annonce(*args):
            page = await lire(*args)
            salon.last_message_id = 2
            return page

        bot.http.logs_from = lire_puis_annonce
        etat = {}
        await coffre_messages.capturer(bot, guild, etat)
        bot.http.messages[REGLEMENT].insert(0, _msg(_id(8000), content="Annonce"))
        assert await coffre_messages.capturer(bot, guild, etat) == 2
        await bot.db.close()

    asyncio.run(scenario())


def test_les_listes_de_roles_et_de_salons_suivent_aussi(tmp_path):
    """Codex (PR 833) : un giveaway réservé à un rôle recréé refusait tout le monde."""
    async def scenario():
        bot, _guild = await _monde(tmp_path, {})
        db = bot.db
        await db.execute("CREATE TABLE liste_test (guild_id INTEGER, required_roles_json TEXT, bonus_roles_json TEXT, "
                         "access_role_ids_json TEXT, allowed_channel_ids TEXT)")
        for serveur in (SERVEUR, 5):
            await db.execute("INSERT INTO liste_test VALUES (?,?,?,?,?)", (
                serveur, f"[{ROLE}, 7]", f'{{"{ROLE}": 2}}', f'["{ROLE}"]', f"[{REGLEMENT}]"))
        await v55.remapper_roles_config(db, SERVEUR, {ROLE: ROLE_NEUF})
        await v55.remapper_salons_config(db, SERVEUR, {REGLEMENT: NEUF})
        ici, ailleurs = [tuple(r) for r in await db.fetchall("SELECT * FROM liste_test ORDER BY guild_id DESC")]
        assert ici == (SERVEUR, f"[{ROLE_NEUF}, 7]", f'{{"{ROLE_NEUF}": 2}}', f'["{ROLE_NEUF}"]', f"[{NEUF}]")
        assert ailleurs[1] == f"[{ROLE}, 7]"
        await db.close()

    asyncio.run(scenario())


def test_panneau_d_un_autre_bot_sans_equivalent_n_est_pas_reposte(tmp_path):
    """30/12/2026 (Jayden) : un texte sans ses boutons ne sert à rien. Le règlement d'un bot, si."""
    async def scenario():
        bouton = [{"type": 1, "components": [{"type": 2, "style": 1, "label": "Jouer", "custom_id": "x:1"}]}]
        lien = [{"type": 1, "components": [{"type": 2, "style": 5, "label": "Site", "url": "https://exemple.fr"}]}]
        bot, guild = await _monde(tmp_path, {REGLEMENT: [
            _msg(_id(8000), AUTRE_BOT, True, content="Règlement", components=lien),
            _msg(_id(9000), AUTRE_BOT, True, content="Menu", components=bouton),
        ]})
        # Une copie faite par l'ancienne version disparaît aussi.
        await bot.db.execute(
            f"INSERT INTO {coffre_messages.TABLE}(message_id,guild_id,channel_id,contenu_json,ecrit_le,vu_le) "
            "VALUES(?,?,?,?,1,1)", (int(bot.http.messages[REGLEMENT][1]["id"]), SERVEUR, REGLEMENT, '{"envoi":{"content":"Menu"}}'),
        )
        await coffre_messages.capturer(bot, guild, {})
        await coffre_messages.republier(bot, guild, {REGLEMENT: NEUF}, avant=time.time())
        assert [e[1]["content"] for e in bot.http.envois] == ["Règlement"]
        await bot.db.close()

    asyncio.run(scenario())
