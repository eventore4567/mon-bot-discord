"""01/01/2027 : /clear est visible de tous dans le menu slash, mais pas utilisable par tous."""
import asyncio
import os
from types import SimpleNamespace

import discord
from discord import app_commands

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs import permission_guard  # noqa: E402
from tests.test_access_matrix import FakeBackend, Guild  # noqa: E402
from utils import access_matrix  # noqa: E402


def _commande(nom, droits=None):
    async def rappel(interaction: discord.Interaction):
        pass

    commande = app_commands.Command(name=nom, description="x", callback=rappel)
    commande.default_permissions = droits
    return commande


def test_clear_est_visible_de_tous_et_les_autres_restent_masquees():
    # Même si une couche précédente l'avait déjà masquée.
    clear, ban = _commande("clear", discord.Permissions(manage_messages=True)), _commande("ban")
    permission_guard.apply_slash_default_permissions(
        SimpleNamespace(tree=SimpleNamespace(walk_commands=lambda: [clear, ban])))
    assert clear.default_permissions is None and ban.default_permissions is not None


def test_clear_reste_refuse_sans_gerer_les_messages(monkeypatch):
    monkeypatch.setattr(access_matrix, "backend_for", lambda _bot: FakeBackend())

    def permis(**droits):
        membre = SimpleNamespace(id=42, roles=[], guild_permissions=discord.Permissions(**droits))
        return asyncio.run(access_matrix.evaluate(None, command_name="clear", author=membre, guild=Guild())).allowed

    assert not permis() and permis(manage_messages=True)
