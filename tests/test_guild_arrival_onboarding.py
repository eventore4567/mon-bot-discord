from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs import guild_arrival


EXPECTED_HOME = "https://sentrixbot.up.railway.app/home"


def _carte(dashboard="https://sentrixbot.up.railway.app/dashboard"):
    bot = SimpleNamespace(user=SimpleNamespace(display_avatar=SimpleNamespace(url="https://cdn.discordapp.com/a.png")))
    return guild_arrival.carte_arrivee(bot, SimpleNamespace(name="SAB FR 🇫🇷"), dashboard)


def _textes(vue) -> str:
    return "\n".join(i.content for i in vue.walk_children() if isinstance(i, discord.ui.TextDisplay))


def test_owner_onboarding_uses_exact_public_home_url():
    assert guild_arrival.PUBLIC_HOME_URL == EXPECTED_HOME


def test_owner_onboarding_carte_en_trois_etapes():
    # 01/12/2026 (« refais complètement l'interface du MP ») : l'ancien embed
    # chargé devient une carte Components V2. Ce test remplaçait la lecture du
    # code source (titre « Bienvenue sur SentriX », `+setup`) de l'ancien embed.
    texte = _textes(_carte())
    assert "Merci d'avoir ajouté SentriX" in texte and "SAB FR 🇫🇷" in texte
    assert "`/setup`" in texte and "`/help`" in texte and "rôle **SentriX**" in texte


def test_owner_onboarding_keeps_home_dashboard_and_support_buttons():
    liens = {b.label: b.url for b in _carte().walk_children() if isinstance(b, discord.ui.Button)}
    assert liens["Découvrir SentriX"] == EXPECTED_HOME
    assert "Ouvrir le Dashboard" in liens and "Serveur officiel" in liens
    sans_dashboard = {b.label for b in _carte(None).walk_children() if isinstance(b, discord.ui.Button)}
    assert "Ouvrir le Dashboard" not in sans_dashboard


def test_le_proprietaire_recoit_la_carte_en_mp():
    owner = SimpleNamespace(send=AsyncMock())
    bot = SimpleNamespace(db=SimpleNamespace(ensure_guild=AsyncMock()), user=None)
    cog = guild_arrival.GuildArrival.__new__(guild_arrival.GuildArrival)
    cog.bot = bot
    guild = SimpleNamespace(id=1, name="Serveur", owner=owner, owner_id=2)
    asyncio.run(guild_arrival.GuildArrival.on_guild_join.callback(cog, guild)
                if hasattr(guild_arrival.GuildArrival.on_guild_join, "callback")
                else guild_arrival.GuildArrival.on_guild_join(cog, guild))
    vue = owner.send.await_args.kwargs["view"]
    assert isinstance(vue, discord.ui.LayoutView) and "embed" not in owner.send.await_args.kwargs
