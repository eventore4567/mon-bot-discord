"""Giveaway V6 : panneau complet, barre native, conditions XP et publication."""
from __future__ import annotations

import datetime
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord
import pytest

from cogs import giveaway_v2
from database.db import Database
from utils import sentrix_panels as panels


def _builder():
    guild = SimpleNamespace(id=42, get_channel=lambda n: SimpleNamespace(mention=f"<#{n}>") if n else None)
    ctx = SimpleNamespace(guild=guild, author=SimpleNamespace(id=123, mention="<@123>"))
    cog = giveaway_v2.GiveawayV2.__new__(giveaway_v2.GiveawayV2)
    cog.bot = SimpleNamespace()
    builder = giveaway_v2.GiveawayBuilderView(cog, ctx)
    builder.state.prize = "Nitro Classic"
    builder.state.duration_text = "2h"
    builder.state.duration_seconds = 7200
    builder.state.channel_id = 456
    builder.state.min_level = 5
    builder.state.min_invites = 2
    builder.state.required_roles = [66]
    builder.state.bonus_roles = [88]
    builder.state.bonus_multipliers[88] = 3
    return builder


def _texte(builder):
    return panels.texte_complet(builder.setup_panel())


def test_panneau_ne_montre_que_les_options_choisies():
    """23/12/2026 (Jayden : « un grand panneau moche et nul »). Remplace le test des quatre
    rubriques toujours affichées, avec « Aucun » et « 0 » partout."""
    builder = _builder()
    texte = _texte(builder)
    for attendu in ("Nitro Classic", "1 gagnant", "<#456>", "niveau 5", "2 invitations",
                    "Réservé à <@&66>", "<@&88> x3", "Prêt à publier"):
        assert attendu in texte
    vide = giveaway_v2.GiveawayBuilderView(builder.cog, builder.ctx)
    texte = _texte(vide)
    assert "Aucun" not in texte and " 0 " not in texte
    assert len(texte.splitlines()) <= 7


def test_le_salon_se_choisit_dans_le_panneau_en_trois_rangees():
    builder = _builder()
    panel = builder.setup_panel()
    rangees = [r for r in panel.walk_children() if isinstance(r, discord.ui.ActionRow)]
    assert len(rangees) == 3
    assert isinstance(rangees[0].children[0], discord.ui.ChannelSelect)
    assert [v.id for v in rangees[0].children[0].default_values] == [456]
    assert [o.value for o in rangees[1].children[0].options] == ["roles", "conditions", "media"]
    assert [b.label for b in rangees[2].children] == ["Lot et durée", "Aperçu", "Publier", "Annuler"]
    # Un second rendu (après un réglage) garde la même disposition.
    assert len([r for r in builder.setup_panel().walk_children() if isinstance(r, discord.ui.ActionRow)]) == 3


def test_panneau_avertit_des_parametres_manquants():
    builder = _builder()
    assert not (builder.setup_panel() and builder.publish.disabled)
    builder.state.prize = None
    builder.state.channel_id = None
    texte = _texte(builder)
    assert "Il manque : le lot, le salon." in texte
    assert builder.publish.disabled and builder.preview.disabled


def test_un_salon_supprime_bloque_la_publication():
    builder = _builder()
    builder.ctx.guild.get_channel = lambda _n: None
    assert "n'existe plus" in _texte(builder)
    assert builder.publish.disabled


@pytest.mark.asyncio
async def test_le_salon_regle_dans_setup_est_propose():
    builder = _builder()
    cog = builder.cog
    # 24/12/2026 : ouvrir le panneau lit aussi le dernier giveaway (« Comme le dernier »).
    cog._schema_ready = True
    cog.bot.db = SimpleNamespace(get_guild_config=AsyncMock(return_value={"giveaway_channel": 456}),
                                 fetchone=AsyncMock(return_value=None))
    with patch.object(panels, "envoyer", AsyncMock()) as envoi:
        await cog.open_builder(builder.ctx)
    assert "<#456>" in panels.texte_complet(envoi.await_args.args[1])


def test_published_giveaway_displays_link_on_same_panel():
    builder = _builder()
    builder._published_url = "https://discord.com/channels/42/456/789"
    text = panels.texte_complet(builder.setup_panel())
    assert "Giveaway publié" in text
    assert "https://discord.com/channels/42/456/789" in text


def test_conditions_modal_contains_level_without_exceeding_discord_limit():
    modal = giveaway_v2.ConditionsModal(_builder())
    assert len(modal.children) <= 5
    assert "Niveau XP minimum" in [item.label for item in modal.children]


@pytest.mark.asyncio
async def test_migration_adds_min_level_and_new_records_persist_it():
    with tempfile.TemporaryDirectory() as temp:
        db = Database(os.path.join(temp, "giveaway-v6.db"))
        await db.connect()
        try:
            # Simule une base installée avant l'arrivée du champ min_level.
            legacy = giveaway_v2.SCHEMA[0].replace(
                "        min_level INTEGER NOT NULL DEFAULT 0,\n", ""
            )
            await db.execute(legacy)
            await db.execute(giveaway_v2.SCHEMA[1])
            cog = giveaway_v2.GiveawayV2.__new__(giveaway_v2.GiveawayV2)
            cog.bot = SimpleNamespace(db=db)
            cog._schema_ready = False
            await cog.ensure_schema()
            cols = await db.fetchall("PRAGMA table_info(giveaways_v2)")
            assert "min_level" in {x["name"] for x in cols}
            assert "result_message_id" in {x["name"] for x in cols}

            channel = SimpleNamespace(id=567, send=AsyncMock())
            guild = SimpleNamespace(id=42, get_channel=lambda n: channel)
            state = giveaway_v2.BuilderState(
                author_id=123, guild_id=42, prize="Nitro", duration_text="1h",
                duration_seconds=3600, winners=1, channel_id=567, min_level=12,
            )
            message = SimpleNamespace(id=777888, attachments=[], jump_url="https://discord.com/channels/42/567/777888")
            with patch.object(giveaway_v2.panels, "envoyer", new_callable=AsyncMock, return_value=message):
                published = await cog.publish(guild, state, SimpleNamespace(id=123, mention="<@123>"))
            assert published.id == 777888
            saved = await db.fetchone("SELECT min_level FROM giveaways_v2 WHERE message_id=?", (777888,))
            assert saved and saved["min_level"] == 12
        finally:
            await db.close()


@pytest.mark.asyncio
async def test_min_level_is_verified_on_entry_and_draw():
    db = SimpleNamespace(
        fetchone=AsyncMock(return_value=None),
        get_level=AsyncMock(return_value={"level": 4}),
    )
    cog = giveaway_v2.GiveawayV2.__new__(giveaway_v2.GiveawayV2)
    cog.bot = SimpleNamespace(db=db)
    member = SimpleNamespace(
        id=123, roles=[], guild=SimpleNamespace(id=42),
        created_at=discord.utils.utcnow() - datetime.timedelta(days=100),
        joined_at=discord.utils.utcnow() - datetime.timedelta(days=100),
    )
    row = {
        "required_roles_json": "[]", "excluded_roles_json": "[]",
        "bonus_roles_json": "{}", "min_level": 10,
        "min_invites": 0, "min_account_age_days": 0, "min_server_age_days": 0,
    }
    allowed, reason, weight = await cog._eligibility(row, member)
    assert not allowed and "10" in reason and weight == 1
    db.get_level.return_value = {"level": 10}
    allowed, reason, weight = await cog._eligibility(row, member)
    assert allowed and reason is None and weight == 1


@pytest.mark.asyncio
async def test_publication_error_removes_orphan_and_never_pings_role():
    db = SimpleNamespace(execute=AsyncMock(side_effect=RuntimeError("database unavailable")))
    cog = giveaway_v2.GiveawayV2.__new__(giveaway_v2.GiveawayV2)
    cog.bot = SimpleNamespace(db=db)
    cog.ensure_schema = AsyncMock()
    channel = SimpleNamespace(id=567, send=AsyncMock())
    guild = SimpleNamespace(id=42, get_channel=lambda n: channel)
    state = giveaway_v2.BuilderState(
        author_id=123, guild_id=42, prize="Nitro", duration_seconds=3600,
        winners=1, channel_id=567, ping_role_id=66,
    )
    message = SimpleNamespace(id=999, attachments=[], delete=AsyncMock())
    with patch.object(giveaway_v2.panels, "envoyer", new_callable=AsyncMock, return_value=message):
        with pytest.raises(RuntimeError, match="database unavailable"):
            await cog.publish(guild, state, SimpleNamespace(id=123, mention="<@123>"))
    message.delete.assert_awaited_once()
    channel.send.assert_not_awaited()


def test_les_durees_longues_ne_sont_plus_lues_en_secondes():
    """24/12/2026 : « 2 semaines » valait 2 secondes, le giveaway finissait aussitôt."""
    from utils import helpers
    for texte, attendu in (("2 semaines", 1209600), ("1 semaine", 604800), ("2sem", 1209600), ("1 mois", 2592000),
                           ("30 secondes", 30), ("30m", 1800), ("5 minutes", 300), ("1h30m", 5400), ("3 jours", 259200)):
        assert helpers.parse_duration(texte) == attendu, texte


@pytest.mark.asyncio
async def test_participer_repond_avant_de_modifier_le_panneau():
    """Sinon, sous l'affluence, Discord affiche « Échec de l'interaction »."""
    ordre = []
    cog = giveaway_v2.GiveawayV2.__new__(giveaway_v2.GiveawayV2)
    cog._schema_ready = True
    row = {"id": 1, "end_at": 9999999999, "custom_condition": None}
    cog.bot = SimpleNamespace(db=SimpleNamespace(fetchone=AsyncMock(side_effect=[row, None, {"n": 1}]), execute=AsyncMock()))
    cog._eligibility = AsyncMock(return_value=(True, None, 1))
    cog.public_panel_from_row = AsyncMock()
    membre = discord.Object(id=5)
    inter = SimpleNamespace(
        message=SimpleNamespace(id=9, embeds=[]), guild=None, user=membre,
        response=SimpleNamespace())
    # 24/12/2026 : la réponse passe par la carte courte SentriX (texte_court).
    with patch.object(discord, "Member", discord.Object), \
            patch.object(panels, "texte_court", AsyncMock(side_effect=lambda *a, **k: ordre.append("réponse"))), \
            patch.object(panels, "editer", AsyncMock(side_effect=lambda *a, **k: ordre.append("panneau"))):
        await cog.toggle_entry(inter)
    assert ordre == ["réponse", "panneau"]


@pytest.mark.asyncio
async def test_comme_le_dernier_reprend_tout_sauf_les_roles_supprimes():
    builder = _builder()
    cog, ctx = builder.cog, builder.ctx
    ctx.guild.get_role = lambda n: SimpleNamespace(id=n) if n != 66 else None
    dernier = dict(created_by=1, guild_id=42, prize="Nitro", created_at=0, end_at=1209600, winners_count=2, channel_id=456,
                   required_roles_json="[66, 67]", excluded_roles_json="[]", bonus_roles_json='{"88": 3}', ping_role_id=66,
                   min_invites=0, min_account_age_days=0, min_server_age_days=0, min_level=0, custom_condition=None,
                   image_url="https://x/y.png", description=None)
    cog._schema_ready = True
    cog.bot.db = SimpleNamespace(get_guild_config=AsyncMock(return_value=None), fetchone=AsyncMock(return_value=dernier))
    with patch.object(panels, "envoyer", AsyncMock()), \
            patch.object(giveaway_v2.GiveawayBuilderView, "refresh", AsyncMock()):
        vue = await _ouvrir(cog, ctx)
        assert vue.reprendre in vue.children
        await vue.reprendre.callback(SimpleNamespace())
    etat = vue.state
    assert (etat.prize, etat.winners, etat.author_id, etat.duration_text) == ("Nitro", 2, 123, "14 jours")
    assert etat.required_roles == [67] and etat.ping_role_id is None and etat.image_url is None
    assert etat.bonus_multipliers == {88: 3}
    vue.setup_panel()
    assert vue.reprendre not in vue.children and not vue.publish.disabled


async def _ouvrir(cog, ctx):
    vues = []
    origine = giveaway_v2.GiveawayBuilderView.__init__

    def init(self, *a):
        origine(self, *a)
        vues.append(self)

    with patch.object(giveaway_v2.GiveawayBuilderView, "__init__", init):
        await cog.open_builder(ctx)
    return vues[0]


@pytest.mark.asyncio
async def test_pas_de_felicitations_sans_gagnant():
    row = {"id": 1, "guild_id": 42, "channel_id": 456, "message_id": 9, "prize": "VIP", "created_by": 1}
    texte = lambda gagnants: panels.texte_complet(giveaway_v2.GiveawayResultView(None, row, gagnants))  # noqa: E731
    assert "Félicitations" not in texte([]) and "Tirage terminé" in texte([])
    assert "Félicitations" in texte([5])
