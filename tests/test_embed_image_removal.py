from types import SimpleNamespace

import discord

BANNER = "https://example.invalid/banner.png"
PHOTO = "https://example.invalid/photo.png"


def emb(url):
    return discord.Embed(title="Titre").set_image(url=url)


def test_ping_retire_l_image():
    from utils import wide_compact_v6 as compact

    bot = SimpleNamespace(latency=0.1, guilds=[], shard_count=1)
    assert compact.enrich_ping(emb(BANNER), bot).image.url is None


def test_style_retirer_la_banniere_et_garder_une_photo(monkeypatch):
    from utils import wide_compact_v6 as compact

    monkeypatch.setattr(compact, "_BANNER_URL", BANNER)
    assert compact.style_existing(emb(BANNER)).image.url is None
    assert compact.style_existing(emb(PHOTO)).image.url == PHOTO


def test_panneau_repli_retire_la_banniere_sans_muter_l_original(monkeypatch):
    from utils import unified_command_panels as panels

    monkeypatch.setattr(panels.visuals, "_semantic_embed", None, raising=False)
    monkeypatch.setattr(panels.visuals, "_is_command_banner", lambda url: url == BANNER)
    original = emb(BANNER)
    assert panels._semantic(original).image.url is None
    assert original.image.url == BANNER
    assert panels._semantic(emb(PHOTO)).image.url == PHOTO
