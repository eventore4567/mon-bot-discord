"""21/12/2026 (Jayden) : carte de bienvenue centrée, avec un fond choisi par le serveur."""
from __future__ import annotations

import asyncio
import io
import os
import json
import pathlib
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock

import pytest
from PIL import Image

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from aiohttp.streams import StreamReader  # noqa: E402
from aiohttp.test_utils import make_mocked_request  # noqa: E402

from cogs import setup_v2_completion as completion  # noqa: E402
from database.db import Database  # noqa: E402
from tests.test_welcome_text_mode import _guild, _member  # noqa: E402
from tests.test_welcome_single_source_of_truth import _fake_channel  # noqa: E402
from utils import event_backgrounds, member_event_cards  # noqa: E402
from web import dashboard  # noqa: E402


def _image(couleur, taille=(1600, 900), format="PNG") -> bytes:
    sortie = io.BytesIO()
    Image.new("RGB", taille, couleur).save(sortie, format)
    return sortie.getvalue()


@pytest.fixture
def bot(tmp_path):
    base = Database(str(tmp_path / "t.db"))
    asyncio.run(base.connect())
    yield SimpleNamespace(db=base)
    asyncio.run(base.close())


def test_l_image_est_verifiee_et_ramenee_au_format_de_la_carte():
    with Image.open(io.BytesIO(event_backgrounds.preparer(_image((200, 0, 0))))) as image:
        assert image.format == "JPEG" and image.size == member_event_cards._SIZE
    for mauvais in (b"", b"<svg></svg>", b"x" * (event_backgrounds.MAX_OCTETS + 1), _image((0, 0, 0))[:60]):
        with pytest.raises(ValueError):
            event_backgrounds.preparer(mauvais)


def test_une_image_aux_dimensions_enormes_est_refusee_avant_decodage(monkeypatch):
    monkeypatch.setattr(event_backgrounds, "_MAX_PIXELS", 100)
    with pytest.raises(ValueError, match="trop grande"):
        event_backgrounds.preparer(_image((0, 0, 0)))


def test_le_fond_envoye_sert_a_la_vraie_bienvenue_et_reste_propre_au_serveur(bot):
    async def scenario():
        await event_backgrounds.enregistrer(bot, 900, "welcome", _image((255, 0, 0)))
        conf = await bot.db.get_guild_config(900)
        assert conf["welcome_image_url"] == event_backgrounds.PERSONNALISE
        assert await event_backgrounds.lire(bot, 901, "welcome") is None
        assert await event_backgrounds.lire(bot, 900, "goodbye") is None
        channel = _fake_channel()
        with mock.patch.object(completion, "_welcome_destination", mock.AsyncMock(return_value=(channel, None))):
            ok, _ = await completion._send_welcome(bot, _member(_guild(channel, members=316)), test=True)
        assert ok
        return channel.send.call_args.kwargs

    kwargs = asyncio.run(scenario())
    assert kwargs["content"] == "Bienvenue <@111> sur **Le Repaire** ! Tu es notre **316ᵉ** membre 🎉"
    with Image.open(kwargs["file"].fp) as carte:
        rouge, vert, bleu = carte.convert("RGB").getpixel((5, 5))
    assert rouge > 100 and vert < 20 and bleu < 20, "le fond envoyé n'est pas celui de la carte"


@pytest.mark.parametrize("modele, attendu", [
    (None, "Bravo <@111>, vous passez au niveau **7** 🎉"),
    ("Bravo {mention}, tu viens de passer au niveau **{level}** !", "Bravo <@111>, vous passez au niveau **7** 🎉"),
    ("Niveau {niveau} pour {member}", "Niveau 7 pour <@111>"),
    ("Encore un de plus", "<@111>\nEncore un de plus"),
])
def test_la_carte_de_niveau_suit_la_bienvenue(bot, modele, attendu):
    from cogs.levels import Levels

    async def scenario():
        await event_backgrounds.enregistrer(bot, 900, "level", _image((255, 0, 0)))
        await bot.db.set_guild_config(900, "level_message", modele)
        channel = _fake_channel()
        cog = object.__new__(Levels)
        cog.bot = bot
        assert await cog._send_level_announcement(channel, _member(_guild(channel)), 7)
        return channel.send.call_args.kwargs

    kwargs = asyncio.run(scenario())
    assert kwargs["content"] == attendu and "embed" not in kwargs
    assert kwargs["allowed_mentions"].users
    with Image.open(kwargs["file"].fp) as carte:
        rouge, vert, _ = carte.convert("RGB").getpixel((5, 5))
    assert rouge > 100 and vert < 20, "le fond choisi n'est pas celui de la carte"


def test_sans_permission_de_joindre_le_message_part_et_le_test_le_dit(bot):
    channel = _fake_channel()
    channel.permissions_for.return_value = completion.discord.Permissions(send_messages=True, view_channel=True)
    with mock.patch.object(completion, "_welcome_destination", mock.AsyncMock(return_value=(channel, None))):
        ok, message = asyncio.run(completion._send_welcome(bot, _member(_guild(channel)), test=True))
    assert ok and "Joindre des fichiers" in message
    assert channel.send.call_args.kwargs["file"] is None


def _envoi(bot, corps: bytes, *, kind="welcome", csrf=None):
    lecteur = StreamReader(mock.Mock(_reading_paused=False), 2 ** 16, loop=asyncio.get_running_loop())
    lecteur.feed_data(corps)
    lecteur.feed_eof()
    requete = make_mocked_request(
        "POST", f"/api/guilds/900/welcome/background/{kind}", match_info={"guild_id": "900", "kind": kind},
        app={"bot": bot, "write_limits": {}}, payload=lecteur,
    )
    session = {"user": {"id": "42"}}
    return requete, mock.patch.multiple(
        dashboard, _manageable_guild=mock.AsyncMock(return_value=(session, SimpleNamespace(id=900), None)),
        _require_csrf=lambda request, session: csrf,
    )


def test_le_dashboard_enregistre_l_image_et_refuse_le_reste(bot):
    async def appel(corps, **options):
        requete, contexte = _envoi(bot, corps, **options)
        with contexte:
            return (await dashboard.handle_welcome_background(requete)).status

    async def scenario():
        refus = dashboard._json_error("csrf", 403)
        assert await appel(_image((0, 255, 0)), csrf=refus) == 403
        assert await appel(b"pas une image") == 400
        # 23/12/2026 : « level » est devenu une vraie carte ; l'inconnue est « autre ».
        assert await appel(_image((0, 255, 0)), kind="autre") == 404
        assert await event_backgrounds.lire(bot, 900, "welcome") is None
        assert await appel(_image((0, 255, 0))) == 200
        assert await event_backgrounds.lire(bot, 900, "welcome")

    asyncio.run(scenario())


def test_la_carte_est_centree_et_nomme_le_membre():
    membre = SimpleNamespace(guild=SimpleNamespace(name="Akira"), display_name="Kizko", name="kizko")
    with mock.patch.object(member_event_cards, "_fit_text", wraps=member_event_cards._fit_text) as textes:
        fichier = member_event_cards.build_member_event_card(
            membre, kind="welcome", background_preset="preset:dark", member_number=316)
    assert [appel.args[1] for appel in textes.call_args_list] == ["BIENVENUE", "Kizko", "Membre n°316"]
    with Image.open(fichier.fp) as carte:
        claires = carte.convert("L").point(lambda p: 255 if p > 200 else 0)
        gauche, _, droite, _ = claires.getbbox()
    assert abs((gauche + droite) / 2 - 600) < 12


def _modale(bot, contenu: bytes, taille=None):
    from cogs.complete_welcome_setup import FondPersonnaliseModal

    vue = SimpleNamespace(
        bot=bot, guild=SimpleNamespace(id=900), kind="goodbye",
        interaction_check=mock.AsyncMock(return_value=True), refresh=mock.AsyncMock(),
    )
    modale = FondPersonnaliseModal(vue)
    piece = SimpleNamespace(size=len(contenu) if taille is None else taille, read=mock.AsyncMock(return_value=contenu))
    modale.fichier = SimpleNamespace(values=[piece])
    interaction = mock.MagicMock()
    interaction.user.id = 42
    interaction.response.defer = mock.AsyncMock()
    interaction.followup.send = mock.AsyncMock()
    return vue, modale, interaction, piece


def test_la_modale_du_setup_enregistre_l_image_et_explique_un_refus(bot):
    async def scenario():
        for contenu, taille, attendu in ((b"non", None, "PNG"), (b"", event_backgrounds.MAX_OCTETS + 1, "8 Mo")):
            vue, modale, interaction, piece = _modale(bot, contenu, taille)
            await modale.on_submit(interaction)
            assert attendu in interaction.followup.send.await_args.args[0]
            vue.refresh.assert_not_awaited()
        piece.read.assert_not_awaited()  # trop lourde : jamais téléchargée
        vue, modale, interaction, _ = _modale(bot, _image((0, 0, 255)))
        await modale.on_submit(interaction)
        vue.refresh.assert_awaited_once()
        assert await event_backgrounds.lire(bot, 900, "goodbye")
        assert (await bot.db.get_guild_config(900))["goodbye_image_url"] == event_backgrounds.PERSONNALISE
        await event_backgrounds.supprimer(bot, 900, "goodbye")
        assert await event_backgrounds.lire(bot, 900, "goodbye") is None

    asyncio.run(scenario())


def test_le_stockage_est_compatible_avec_postgres():
    """La production est en PostgreSQL : identifiants sur 64 bits, image en BYTEA."""
    from database import pg_dialect

    requetes = []

    async def noter(sql, params=()):
        requetes.append(sql)

    asyncio.run(event_backgrounds.ensure_schema(SimpleNamespace(db=SimpleNamespace(execute=noter))))
    ddl = pg_dialect.translate(requetes[0]).sql
    assert "guild_id BIGINT NOT NULL" in ddl and "data BYTEA NOT NULL" in ddl and "PRIMARY KEY (guild_id, kind)" in ddl


@pytest.mark.skipif(not os.getenv("SENTRIX_TEST_PG_URL"), reason="SENTRIX_TEST_PG_URL absent (PostgreSQL réel)")
def test_sur_postgres_reel_l_image_revient_identique():
    from database.pg_backend import PgConnection

    async def scenario():
        conn = await PgConnection.connect(os.environ["SENTRIX_TEST_PG_URL"], schema="test_fonds", pool_size=2)

        async def fetchone(sql, params=()):
            return await (await conn.execute(sql, params)).fetchone()

        db = SimpleNamespace(execute=conn.execute, fetchone=fetchone, set_guild_config=mock.AsyncMock())
        faux = SimpleNamespace(db=db)
        gid = 1498738131530518680
        try:
            for couleur in ((255, 0, 0), (0, 255, 0)):
                await event_backgrounds.enregistrer(faux, gid, "welcome", _image(couleur))
                assert await event_backgrounds.lire(faux, gid, "welcome") == event_backgrounds.preparer(_image(couleur))
        finally:
            await conn.execute("DROP TABLE IF EXISTS event_backgrounds")
            await conn.close()

    asyncio.run(scenario())


def test_le_menu_du_setup_propose_votre_image_et_ouvre_l_envoi():
    """La vraie page /setup, ligne « Apparence » ouverte, reste sous 40 composants."""
    racine = pathlib.Path(__file__).resolve().parents[1]
    code = """
import asyncio, os, sys
sys.path[:0] = [".", "tools"]
import discord
import sentrix_e2e_harness as h
from unittest import mock
async def main():
    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    from cogs.complete_welcome_setup import WelcomeSetupView
    for kind in ("welcome", "goodbye"):
        view = WelcomeSetupView(bot, guild, h.ADMIN_ID, kind)
        view.options, view._edition = True, (getattr(view, "page", None), "Apparence")
        await view.build()
        menu = next(c for c in view.walk_children() if isinstance(c, discord.ui.Select)
                    and any(o.value == "preset:custom" for o in c.options))
        menu._values = ["preset:custom"]
        clic = mock.AsyncMock()
        clic.response.is_done = mock.Mock(return_value=False)
        clic.guild_id, clic.user = guild.id, guild.get_member(h.ADMIN_ID)
        await menu.callback(clic)
        modale = clic.response.send_modal.await_args.args[0]
        print("RESULTAT", kind, view._total_children <= 40, modale.to_dict()["components"][0]["component"]["type"])
async def borne():
    try:
        await asyncio.wait_for(main(), 100)
    except BaseException as exc:
        print("RESULTAT", repr(exc))
    sys.stdout.flush()
    os._exit(0)
asyncio.run(borne())
"""
    sortie = subprocess.run([sys.executable, "-c", code], cwd=racine, capture_output=True, text=True,
                            env={**os.environ, "DISCORD_TOKEN": "ci.fake.token"}, timeout=120).stdout
    # 19 = champ d'envoi de fichier de Discord.
    assert [l for l in sortie.splitlines() if l.startswith("RESULTAT")] == [
        "RESULTAT welcome True 19", "RESULTAT goodbye True 19"], sortie[-800:]


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
@pytest.mark.parametrize("change", [True, False])
def test_changer_de_serveur_pendant_l_envoi_ne_touche_pas_l_autre(change):
    """21/12/2026 (revue Codex) : la fin de l'envoi concerne le serveur de départ."""
    source = (pathlib.Path(__file__).resolve().parents[1] / "web/dashboard_ui/js/30_modules.js").read_text()
    fonction = source[source.index("function bindBackground"):source.index("/* L'aperçu est la vraie carte")]
    code = """
const input = { files: [{}], isConnected: true };
const state = { guildId: 'A', guild: { settings: {} }, dirty: { settings: { welcome_image_url: 'preset:dark' } } };
const $ = () => input, guildUrl = p => state.guildId + p, resizeBackground = async f => f, toast = () => {};
const settings = () => state.guild.settings;
let rendus = 0, url, cardStamp; const render = async () => { rendus++; };
const api = async u => { url = u; if (CHANGE) { state.guildId = 'B'; state.guild = { settings: {} }; } return { message: 'ok' }; };
""".replace("CHANGE", json.dumps(change)) + fonction + """
bindBackground('welcome');
input.onchange().then(() => console.log(JSON.stringify([url, state.guild.settings, state.dirty.settings, rendus])));
"""
    url, reglages, brouillon, rendus = json.loads(subprocess.run(
        ["node", "-e", code], capture_output=True, text=True, check=True, timeout=30).stdout)
    assert url == "A/welcome/background/welcome"
    if change:
        assert (reglages, brouillon, rendus) == ({}, {"welcome_image_url": "preset:dark"}, 0)
    else:
        assert (reglages, brouillon, rendus) == ({"welcome_image_url": "preset:custom"}, {}, 1)
