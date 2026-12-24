"""24/12/2026 (Jayden) : « les emojis ne s'affichent pas » à côté des types de tickets."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from cogs import community_v32, tickets
from utils import command_style_v2, embeds, sentrix_panels
from web import dashboard_v62_dense

RACINE = Path(__file__).resolve().parents[1]
PERSO = "<:diam:111111111111111111>"
BOT = SimpleNamespace(
    get_emoji=lambda i: SimpleNamespace(available=True) if i == 111111111111111111 else None)


def _type(emoji, nom="Index"):
    return {"id": 1, "name": nom, "description": "", "emoji": emoji, "button_label": nom, "button_style": "bleu"}


def _nettoyer(vue):
    """Tous les nettoyages visuels appliqués à un message avant son envoi."""
    command_style_v2.style_view(vue)
    embeds.clean_view(vue)
    for item in vue.children:
        community_v32._clean_component(item)
    return vue


def _emoji(style, *args):
    vue = _nettoyer(tickets.TicketPanelView({"id": 1, "style": style}, *args))
    item = vue.children[0]
    return str(item.emoji if style == "button" else item.options[0].emoji)


@pytest.mark.parametrize("style", ["select", "button"])
@pytest.mark.parametrize("emoji", ["💎", "⚖️", "👩‍💻", "🇫🇷", "1️⃣", PERSO])
def test_l_emoji_choisi_reste_affiche(style, emoji):
    assert _emoji(style, [_type(emoji)], "fr", BOT) == emoji


@pytest.mark.parametrize("style", ["select", "button"])
@pytest.mark.parametrize("emoji", ["<:x:222222222222222222>", "💎 ok", "→", "texte", "", None])
def test_un_emoji_refuse_par_discord_est_remplace(style, emoji):
    # Un seul emoji invalide ferait refuser tout le panneau par Discord.
    assert _emoji(style, [_type(emoji, "Achat")], "fr", BOT) == "🛒"


def test_les_boutons_staff_gardent_l_emoji_choisi():
    reglages = tickets.default_button_settings()
    reglages["claim"]["emoji"] = "🔥"
    reglages["add"].update(emoji=PERSO, enabled=True)
    vue = _nettoyer(tickets.TicketControlView(reglages, BOT))
    assert str(vue.children[0].emoji) == "🔥"
    menu = next(i for i in vue.children if isinstance(i, discord.ui.Select))
    assert str(next(o.emoji for o in menu.options if o.value == "add")) == PERSO


def test_un_emoji_decoratif_est_toujours_retire():
    vue = discord.ui.View()
    vue.add_item(discord.ui.Button(label="Aide", emoji="🎉"))
    vue.add_item(discord.ui.Select(options=[discord.SelectOption(label="Aide", emoji="🎉")]))
    _nettoyer(vue)
    assert vue.children[0].emoji is None and vue.children[1].options[0].emoji is None


def test_le_dashboard_affiche_l_image_et_non_le_code_de_l_emoji():
    js = RACINE / "web" / "dashboard_ui" / "js"
    assert "renderDiscordCustomEmojis(esc(t.emoji" in (js / "30_modules.js").read_text(encoding="utf-8")
    assert "renderDiscordCustomEmojis(esc(cfg.emoji" in (js / "38_tickets.js").read_text(encoding="utf-8")
    assert "\n.d-custom-emoji," in (RACINE / "web/dashboard_ui/app.css").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_l_ancien_panneau_reste_si_discord_refuse_le_nouveau(monkeypatch):
    ancien = SimpleNamespace(delete=AsyncMock())
    salon = Mock(spec=discord.TextChannel, id=5, fetch_message=AsyncMock(return_value=ancien))
    guild = SimpleNamespace(id=1, get_channel=lambda _i: salon)
    cog = SimpleNamespace(
        get_panel=AsyncMock(return_value={"guild_id": 1, "channel_id": 5, "message_id": 9}),
        get_panel_types=AsyncMock(return_value=[_type("💎")]), build_public_panel=AsyncMock())
    bot = SimpleNamespace(get_cog=lambda _n: cog, db=SimpleNamespace(execute=AsyncMock()))
    monkeypatch.setattr(sentrix_panels, "envoyer", AsyncMock(side_effect=RuntimeError("refus")))
    with pytest.raises(RuntimeError):
        await dashboard_v62_dense._ticket_panel_send(bot, guild, 3)
    ancien.delete.assert_not_awaited()
    monkeypatch.setattr(sentrix_panels, "envoyer", AsyncMock(return_value=SimpleNamespace(id=10)))
    assert await dashboard_v62_dense._ticket_panel_send(bot, guild, 3) == (10, "mis à jour")
    ancien.delete.assert_awaited_once()
