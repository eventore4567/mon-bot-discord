"""21/12/2026 (Jayden) : carte de bienvenue centrée, avec un fond choisi par le serveur."""
from __future__ import annotations

import asyncio
import io
import os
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
        app={"bot": bot}, payload=lecteur,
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
        assert await appel(_image((0, 255, 0)), kind="level") == 404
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
