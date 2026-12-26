"""Listes de sécurité dans /setup : sites, bots, liste noire et confiance totale.

Aucun nouveau moteur : chaque choix lance la commande existante, avec ses contrôles.
"""

from __future__ import annotations

import re

import discord
from discord.ext import commands

from cogs.complete_setup_common import CompleteView, button, heading, with_actor
from utils import sentrix_emojis as icons
from utils.component_context import ComponentContext

# clé : (nom, commande d'ajout, commande de retrait, entrées, libellé de l'ajout)
LISTES = {
    "sites": ("Sites autorisés", "whitelist-domain", "unwhitelist-domain",
              "SELECT domain FROM whitelist_domains WHERE guild_id=? ORDER BY domain", "Ajouter un site"),
    "bots": ("Bots autorisés", "antibot-allow", "antibot-deny",
             "SELECT bot_id FROM automod_bot_allowlist WHERE guild_id=? ORDER BY created_at DESC", "Ajouter un bot"),
    "noire": ("Liste noire (messages supprimés)", "blacklist-user", "unblacklist-user",
              "SELECT user_id FROM blacklist_users WHERE guild_id=? ORDER BY user_id", "Membre à ajouter"),
    "confiance": ("Accès total aux commandes staff", "whitelist", "unwhitelist",
                  "SELECT user_id FROM global_command_whitelist WHERE guild_id=? ORDER BY added_at DESC",
                  "Membre à ajouter (propriétaire du serveur)"),
}


async def lancer(bot, i: discord.Interaction, commande: str, valeur) -> None:
    """Lance la commande au nom de celui qui clique, avec la même règle d'accès qu'en +."""
    from utils import access_matrix

    decision = await access_matrix.evaluate(bot, command_name=commande, author=i.user, guild=i.guild)
    if not decision.allowed:
        return await i.followup.send(decision.message or "Vous n'avez pas accès à cette action.", ephemeral=True)
    command = bot.get_command(commande)
    if command is None:
        return await i.followup.send("Cette action est indisponible.", ephemeral=True)
    ctx = ComponentContext(bot, i)
    # callback() saute les verrous posés sur la commande (ex. sites : propriétaire du serveur seul).
    try:
        permis = all([await discord.utils.maybe_coroutine(check, ctx) for check in command.checks])
        refus = "Vous n'avez pas accès à cette action."
    except commands.CheckFailure as erreur:
        permis, refus = False, str(erreur) or "Vous n'avez pas accès à cette action."
    if not permis:
        return await i.followup.send(refus, ephemeral=True)
    await command.callback(*((command.cog,) if command.cog else ()), ctx, valeur)


class AjoutModal(discord.ui.Modal):
    def __init__(self, owner, cle):
        super().__init__(title=LISTES[cle][4])
        self.owner, self.cle = owner, cle
        self.valeur = discord.ui.TextInput(
            label="Nom du site" if cle == "sites" else "Identifiant du bot",
            placeholder="youtube.com" if cle == "sites" else "123456789012345678", max_length=253,
        )
        self.add_item(self.valeur)

    @with_actor
    async def on_submit(self, i):
        if not await self.owner.interaction_check(i):
            return
        await i.response.defer()
        valeur = self.valeur.value.strip()
        if self.cle == "bots":
            # Un bot bloqué n'est pas sur le serveur : on l'accepte par son identifiant.
            trouve = re.fullmatch(r"<@!?(\d{15,22})>|(\d{15,22})", valeur)
            try:
                valeur = await self.owner.bot.fetch_user(int(trouve[1] or trouve[2])) if trouve else None
            except discord.HTTPException:
                valeur = None
            if valeur is None:
                return await i.followup.send("Aucun bot trouvé avec cet identifiant.", ephemeral=True)
        await lancer(self.owner.bot, i, LISTES[self.cle][1], valeur)
        await self.owner.refresh(i)


class ListesView(CompleteView):
    kind = "listes"

    async def build(self):
        self.clear_items()
        box = heading(icons.titre("security", "Listes de sécurité"), "")
        for cle in LISTES:
            await self._liste(box, cle)
        return self.finish(box)

    async def _liste(self, box, cle) -> None:
        nom, ajout, retrait, requete, libelle = LISTES[cle]
        entrees = [str(r[0]) for r in await self.bot.db.fetchall(requete, (self.guild.id,))]
        noms = [f"`{v}`" if cle == "sites" else f"<@{v}>" for v in entrees[:10]]
        reste = f" et {len(entrees) - 10} de plus" if len(entrees) > 10 else ""
        texte = f"**{nom}**\n{', '.join(noms) + reste if noms else 'Aucun'}"

        if cle in {"sites", "bots"}:
            async def ouvrir(i):
                await i.response.send_modal(AjoutModal(self, cle))

            box.add_item(discord.ui.Section(discord.ui.TextDisplay(texte), accessory=button(libelle, ouvrir)))
        else:
            box.add_item(discord.ui.TextDisplay(texte))
            membres = discord.ui.UserSelect(placeholder=libelle)

            async def ajouter(i):
                await i.response.defer()
                membre = membres.values[0]
                if isinstance(membre, discord.Member):
                    await lancer(self.bot, i, ajout, membre)
                else:
                    await i.followup.send("Cette personne n'est pas sur le serveur.", ephemeral=True)
                await self.refresh(i)

            membres.callback = ajouter
            box.add_item(discord.ui.ActionRow(membres))
        if not entrees:
            return

        # La position sert de valeur : Discord limite une option à 100 caractères, un site peut en faire 253.
        def option(position, valeur):
            if cle == "sites":
                return discord.SelectOption(label=valeur[:100], value=str(position))
            compte = self.guild.get_member(int(valeur)) or self.bot.get_user(int(valeur))
            return discord.SelectOption(label=(compte.display_name if compte else valeur)[:100], value=str(position))

        # shortcut: 25 entrées retirables à la fois, les suivantes apparaissent après un retrait.
        retirer = discord.ui.Select(placeholder="Retirer", options=[option(p, v) for p, v in enumerate(entrees[:25])])

        async def enlever(i):
            await i.response.defer()
            valeur = entrees[int(retirer.values[0])]
            if cle != "sites":
                valeur = self.guild.get_member(int(valeur)) or await self.bot.fetch_user(int(valeur))
            await lancer(self.bot, i, retrait, valeur)
            await self.refresh(i)

        retirer.callback = enlever
        box.add_item(discord.ui.ActionRow(retirer))
