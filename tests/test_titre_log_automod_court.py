"""29/11/2026 : « y a toujours … à la fin, il finit pas ses phrases ». Discord
coupe un titre trop long à côté de l'avatar ; le titre garde l'essentiel et la
sanction complète reste affichée en dessous."""
import os

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord

from cogs.automod import _style_automod_log


def _titre(protection: str, action: str) -> str:
    source = discord.Embed(title="Rôle dangereux retiré")
    source.add_field(name="Protection", value=protection)
    source.add_field(name="Action", value=action)
    source.add_field(name="Statut", value="Action réussie")
    return _style_automod_log(source, "automod").title


def test_titre_sans_parenthese_et_court():
    titre = _titre("Garde des permissions", "Rôle retiré du membre (aucune sanction contre l'auteur)")
    assert "Garde des permissions · Rôle retiré du membre" in titre
    assert "(" not in titre and len(titre) <= 60


def test_titre_automod_avertissement():
    titre = _titre("AutoMod", "Message supprimé · Avertissement (exclusion temporaire à la prochaine infraction)")
    assert "AutoMod · Message supprimé · Avertissement" in titre and "(" not in titre
