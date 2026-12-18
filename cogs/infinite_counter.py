"""Compteur communautaire infini : +infinit.

Un même membre ne peut pas valider deux nombres consécutifs. Tout message invalide est
supprimé immédiatement et silencieusement : aucun avertissement, aucun ping, aucun panneau
n'est envoyé dans le salon. L'état est stocké en SQLite afin de survivre aux redémarrages.
"""
from __future__ import annotations

import asyncio
import time

import discord
from discord.ext import commands

from utils import command_refs
from utils import access_matrix, checks
from utils import sentrix_panels as panels
from utils.audit_trail import journaliser


# Le registre d'accès est chargé avant les extensions. +infinit est une commande de
# configuration serveur et doit donc être classée explicitement au lieu de tomber dans le
# fail-closed. Les sous-commandes héritent automatiquement du niveau de la racine.
access_matrix.CATEGORY_COMMANDS["configuration"] = frozenset(
    {*access_matrix.CATEGORY_COMMANDS["configuration"], "infinit"}
)
access_matrix.KNOWN_COMMANDS = frozenset({*access_matrix.KNOWN_COMMANDS, "infinit"})


SCHEMA = """
CREATE TABLE IF NOT EXISTS infinite_counter_config (
    guild_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    next_number INTEGER NOT NULL DEFAULT 1,
    last_user_id INTEGER,
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at INTEGER NOT NULL
)
"""

#: 06/11/2026 : réaction sur un bon nombre et croix sur un mauvais, réglables.
REACTION_OK_DEFAUT = "✅"
REACTION_ERREUR_DEFAUT = "❌"
DUREE_AVIS = 6


class StartNumberModal(discord.ui.Modal, title="Compteur infini — nombre de départ"):
    start = discord.ui.TextInput(label="Premier nombre attendu", placeholder="1", default="1", max_length=30)

    def __init__(self, owner: "InfiniteSetupView"):
        super().__init__()
        self.owner = owner
        self.start.default = str(owner.start_number)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            value = int(str(self.start.value).strip())
        except ValueError:
            return await interaction.response.send_message("Le nombre de départ doit être un entier.", ephemeral=True)
        if value < 1:
            return await interaction.response.send_message("Le compteur doit commencer à 1 ou plus.", ephemeral=True)
        self.owner.start_number = value
        await self.owner.refresh(interaction)


class ReactionsModal(discord.ui.Modal, title="Compteur infini — réactions"):
    ok = discord.ui.TextInput(label="Réaction sur un bon nombre", default=REACTION_OK_DEFAUT, max_length=80)
    erreur = discord.ui.TextInput(label="Réaction sur une erreur", default=REACTION_ERREUR_DEFAUT, max_length=80)

    def __init__(self, owner: "InfiniteSetupView"):
        super().__init__()
        self.owner = owner
        self.ok.default = owner.react_ok
        self.erreur.default = owner.react_bad

    async def on_submit(self, interaction: discord.Interaction):
        self.owner.react_ok = str(self.ok.value).strip() or REACTION_OK_DEFAUT
        self.owner.react_bad = str(self.erreur.value).strip() or REACTION_ERREUR_DEFAUT
        # Compteur déjà actif : les réactions changent tout de suite, sans remise à zéro.
        await self.owner.cog.set_reactions(
            self.owner.ctx.guild.id, self.owner.react_ok, self.owner.react_bad,
        )
        await self.owner.refresh(interaction)


class CounterChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, owner: "InfiniteSetupView"):
        self.owner = owner
        super().__init__(
            placeholder="Choisir le salon du compteur",
            min_values=1,
            max_values=1,
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            row=1,
        )

    async def callback(self, interaction: discord.Interaction):
        self.owner.channel_id = self.values[0].id
        await self.owner.refresh(interaction)


class InfiniteSetupView(discord.ui.View):
    def __init__(self, cog: "InfiniteCounter", ctx: commands.Context):
        super().__init__(timeout=300)
        self.cog = cog
        self.ctx = ctx
        self.author_id = ctx.author.id
        self.channel_id: int | None = None
        self.start_number = 1
        self.react_ok = REACTION_OK_DEFAUT
        self.react_bad = REACTION_ERREUR_DEFAUT
        self.message: discord.Message | None = None
        self.add_item(CounterChannelSelect(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Ce setup ne vous appartient pas.", ephemeral=True)
            return False
        return True

    def embed(self) -> discord.Embed:
        channel = self.ctx.guild.get_channel(self.channel_id) if self.channel_id else None
        e = discord.Embed(
            title="SentriX — Compteur infini",
            description=(
                "Les membres doivent écrire `1`, `2`, `3`… sans fin. Un membre ne peut jamais "
                "valider deux nombres à la suite. Une erreur ne remet pas le compteur à zéro."
            ),
            colour=discord.Colour.blurple(),
        )
        e.add_field(name="Salon", value=channel.mention if channel else "**À configurer**", inline=True)
        e.add_field(name="Premier nombre", value=str(self.start_number), inline=True)
        e.add_field(
            name="Réactions",
            value=f"Bon nombre : {self.react_ok} · Erreur : {self.react_bad}",
            inline=True,
        )
        e.add_field(
            name="Erreurs",
            value=(
                "Mauvais nombre : réaction d'erreur + le bon nombre à écrire. "
                "Texte : supprimé avec « non ». Les avis s'effacent tout seuls."
            ),
            inline=False,
        )
        e.set_footer(text="SentriX • Progression sauvegardée après chaque nombre valide")
        return e

    async def refresh(self, interaction: discord.Interaction):
        panneau = panels.avec_composants(panels.depuis_embed(self.embed()), self)
        await panels.editer(interaction.response, panneau)

    @discord.ui.button(label="Nombre de départ", style=discord.ButtonStyle.secondary, row=0)
    async def start_button(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await interaction.response.send_modal(StartNumberModal(self))

    @discord.ui.button(label="Réactions", style=discord.ButtonStyle.secondary, row=0)
    async def reactions_button(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await interaction.response.send_modal(ReactionsModal(self))

    @discord.ui.button(label="Activer", style=discord.ButtonStyle.success, row=0)
    async def activate(self, interaction: discord.Interaction, _button: discord.ui.Button):
        if not self.channel_id:
            return await interaction.response.send_message("Choisissez d’abord le salon du compteur.", ephemeral=True)
        await self.cog.configure(self.ctx.guild.id, self.channel_id, self.start_number)
        await self.cog.set_reactions(self.ctx.guild.id, self.react_ok, self.react_bad)
        for child in self.children:
            child.disabled = True
        self.stop()
        channel = self.ctx.guild.get_channel(self.channel_id)
        panneau = panels.avec_composants(
            panels.depuis_embed(
                discord.Embed(
                    title="Compteur infini activé",
                    description=f"Salon : {channel.mention if channel else self.channel_id}\nPremier nombre attendu : **{self.start_number}**",
                    colour=discord.Colour.green(),
                )
            ),
            self,
        )
        await panels.editer(interaction.response, panneau)

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.danger, row=0)
    async def cancel(self, interaction: discord.Interaction, _button: discord.ui.Button):
        for child in self.children:
            child.disabled = True
        self.stop()
        panneau = panels.avec_composants(
            panels.depuis_embed(
                discord.Embed(
                    title="Configuration annulée",
                    description="Aucun réglage n’a été modifié.",
                    colour=discord.Colour.dark_grey(),
                )
            ),
            self,
        )
        await panels.editer(interaction.response, panneau)


class InfiniteCounter(commands.Cog, name="InfiniteCounter"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._locks: dict[int, asyncio.Lock] = {}

    async def cog_load(self):
        await self.bot.db.execute(SCHEMA)
        await self._ensure_reaction_columns()

    async def _ensure_reaction_columns(self) -> None:
        if self.__dict__.get("_colonnes_reactions"):
            return
        for colonne in ("react_ok", "react_bad"):
            try:
                await self.bot.db.execute(f"ALTER TABLE infinite_counter_config ADD COLUMN {colonne} TEXT")
            except Exception:  # noqa: BLE001 — colonne déjà présente
                pass
        self.__dict__["_colonnes_reactions"] = True

    async def set_reactions(self, guild_id: int, react_ok: str, react_bad: str) -> None:
        await self._ensure_reaction_columns()
        await self.bot.db.execute(
            "UPDATE infinite_counter_config SET react_ok=?,react_bad=? WHERE guild_id=?",
            (str(react_ok)[:80], str(react_bad)[:80], int(guild_id)),
        )
        self._invalidate_enabled(guild_id)

    def _lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[guild_id] = lock
        return lock

    async def configure(self, guild_id: int, channel_id: int, start_number: int = 1):
        await self.bot.db.execute(
            "INSERT INTO infinite_counter_config (guild_id,channel_id,next_number,last_user_id,enabled,updated_at) "
            "VALUES (?,?,?,NULL,1,?) ON CONFLICT(guild_id) DO UPDATE SET "
            "channel_id=excluded.channel_id,next_number=excluded.next_number,last_user_id=NULL,enabled=1,updated_at=excluded.updated_at",
            (guild_id, channel_id, start_number, int(time.time())),
        )
        self._invalidate_enabled(guild_id)

    @staticmethod
    def _reaction(row, cle: str, defaut: str) -> str:
        try:
            valeur = row[cle]
        except (KeyError, IndexError, TypeError):
            valeur = None
        return str(valeur or defaut)

    async def _invalid(
        self,
        message: discord.Message,
        _text: str,
        *,
        expected: int,
        attempted: int | None = None,
        reason: str = "invalid",
        row=None,
    ):
        """Entrée invalide : on explique, puis on nettoie (06/11/2026).

        - texte : supprimé tout de suite, avec « Non, ici on écrit seulement le prochain
          nombre » ;
        - mauvais nombre ou deux nombres de suite : réaction d'erreur (❌ par défaut,
          réglable), puis « ce n'est pas le bon nombre, le suivant est X » ; le message
          et l'avis disparaissent après quelques secondes.
        Aucun ping : la mention reste visuelle.
        """
        auteur = getattr(getattr(message, "author", None), "mention", "")
        if attempted is None:
            avis = f"Non {auteur}, ici on écrit seulement le prochain nombre : **{expected}**."
            supprimer_apres = 0
        elif reason == "consecutive":
            avis = (
                f"{auteur}, vous ne pouvez pas compter deux fois de suite. "
                f"Laissez quelqu'un d'autre écrire **{expected}**."
            )
            supprimer_apres = DUREE_AVIS
        else:
            avis = f"{auteur}, ce n'est pas le bon nombre. Le suivant est **{expected}**."
            supprimer_apres = DUREE_AVIS
        if supprimer_apres:
            try:
                await message.add_reaction(self._reaction(row, "react_bad", REACTION_ERREUR_DEFAUT))
            except Exception:  # noqa: BLE001 — réaction invalide ou refusée : l'avis suffit
                pass
        try:
            await message.channel.send(
                avis, delete_after=DUREE_AVIS, allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:  # noqa: BLE001
            pass
        if supprimer_apres:
            asyncio.get_running_loop().create_task(self._supprimer_plus_tard(message, supprimer_apres))
            return
        try:
            await message.delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

    @staticmethod
    async def _supprimer_plus_tard(message, delai: float) -> None:
        await asyncio.sleep(delai)
        try:
            await message.delete()
        except Exception:  # noqa: BLE001
            pass

    @commands.group(name="infinit", aliases=["infinite", "compteur-infini"], invoke_without_command=True)
    @commands.guild_only()
    @checks.is_owner_or_admin()
    async def infinit(self, ctx: commands.Context):
        """Ouvre le setup interactif du compteur infini."""
        view = InfiniteSetupView(self, ctx)
        panneau = panels.avec_composants(panels.depuis_embed(view.embed()), view)
        msg = await panels.envoyer(ctx, panneau)
        view.message = msg

    @infinit.command(
        name="status",
        aliases=["etat", "état"],
        description="Afficher l'état du compteur infini du serveur.",
    )
    @checks.is_owner_or_admin()
    async def infinit_status(self, ctx: commands.Context):
        row = await self.bot.db.fetchone("SELECT * FROM infinite_counter_config WHERE guild_id=?", (ctx.guild.id,))
        if row is None:
            return await panels.envoyer(ctx, panels.Panneau(
                titre="Compteur infini",
                sections=[panels.Section(
                    "Pas encore configuré",
                    texte=f"Lancez `{command_refs.reference(ctx, 'infinit')}` pour choisir le salon et démarrer le compteur.",
                )],
                kind="warning",
            ))
        channel = ctx.guild.get_channel(int(row["channel_id"]))
        actif = bool(row["enabled"])
        await panels.envoyer(ctx, panels.Panneau(
            titre="Compteur infini",
            sous_titre="Actif sur ce serveur" if actif else "En pause — la progression est gardée",
            sections=[panels.Section("État", [
                panels.Ligne("Compteur", "**● ACTIF**" if actif else "**○ EN PAUSE**",
                             indice=None if actif else f"`{command_refs.reference(ctx, 'infinit resume')}` pour reprendre"),
                panels.Ligne("Salon", channel.mention if channel else "**Introuvable**",
                             indice=None if channel else "Le salon a été supprimé ou n'est plus visible."),
                panels.Ligne("Prochain nombre", f"**{row['next_number']}**"),
                panels.Ligne(
                    "Dernier joueur",
                    f"<@{row['last_user_id']}>" if row["last_user_id"] else "Personne pour l'instant",
                ),
            ])],
            kind="jeux",
        ))

    @infinit.command(
        name="stop",
        aliases=["off", "desactiver", "désactiver"],
        description="Suspendre le compteur infini.",
    )
    @checks.is_owner_or_admin()
    async def infinit_stop(self, ctx: commands.Context):
        await self.bot.db.execute("UPDATE infinite_counter_config SET enabled=0,updated_at=? WHERE guild_id=?", (int(time.time()), ctx.guild.id))
        await journaliser(self.bot, ctx, "config_update", "🔢 Compteur infini arrêté", {})
        self._invalidate_enabled(ctx.guild.id)
        await panels.envoyer(ctx, panels.Panneau(
            titre="Compteur infini",
            sections=[panels.Section(
                "Mis en pause",
                texte=(
                    "Le compteur ne répond plus dans son salon.\n"
                    f"La progression est conservée : `{command_refs.reference(ctx, 'infinit resume')}` la reprend où elle en était."
                ),
            )],
            kind="success",
        ))

    @infinit.command(
        name="resume",
        aliases=["on", "reprendre"],
        description="Reprendre le compteur infini.",
    )
    @checks.is_owner_or_admin()
    async def infinit_resume(self, ctx: commands.Context):
        row = await self.bot.db.fetchone("SELECT 1 FROM infinite_counter_config WHERE guild_id=?", (ctx.guild.id,))
        if row is None:
            return await panels.envoyer(ctx, panels.Panneau(
                titre="Compteur infini",
                sections=[panels.Section(
                    "Rien à reprendre",
                    texte=f"Le compteur n'a jamais été configuré ici. `{command_refs.reference(ctx, 'infinit')}` s'en charge.",
                )],
                kind="warning",
            ))
        await self.bot.db.execute("UPDATE infinite_counter_config SET enabled=1,updated_at=? WHERE guild_id=?", (int(time.time()), ctx.guild.id))
        self._invalidate_enabled(ctx.guild.id)
        await panels.envoyer(ctx, panels.Panneau(
            titre="Compteur infini",
            sections=[panels.Section(
                "Reprise",
                texte="Le compteur repart où il s'était arrêté, avec la progression sauvegardée.",
            )],
            kind="success",
        ))

    _ENABLED_TTL = 15.0

    async def _enabled_config(self, guild_id: int):
        """Pré-filtre en cache : la plupart des serveurs n'ont pas de compteur infini."""
        cache = self.__dict__.setdefault("_enabled_cache", {})
        cached = cache.get(int(guild_id))
        now_mono = time.monotonic()
        if cached is not None and now_mono - cached[0] < self._ENABLED_TTL:
            return cached[1]
        generation = getattr(self, "_enabled_generation", 0)
        row = await self.bot.db.fetchone(
            "SELECT * FROM infinite_counter_config WHERE guild_id=? AND enabled=1", (int(guild_id),)
        )
        # Une sauvegarde intervenue pendant cette lecture rend ce remplissage caduc.
        if generation != getattr(self, "_enabled_generation", 0):
            return row
        if len(cache) > 5000:
            cache.clear()
        cache[int(guild_id)] = (now_mono, row)
        return row

    def _invalidate_enabled(self, guild_id: int) -> None:
        self._enabled_generation = getattr(self, "_enabled_generation", 0) + 1
        self.__dict__.setdefault("_enabled_cache", {}).pop(int(guild_id), None)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is None:
            return
        row = await self._enabled_config(message.guild.id)
        if row is None or int(row["channel_id"]) != message.channel.id:
            return

        async with self._lock(message.guild.id):
            # Relire sous verrou : deux messages arrivés quasi simultanément ne doivent pas
            # valider le même nombre.
            row = await self.bot.db.fetchone(
                "SELECT * FROM infinite_counter_config WHERE guild_id=? AND enabled=1", (message.guild.id,)
            )
            if row is None or int(row["channel_id"]) != message.channel.id:
                return
            expected = int(row["next_number"])
            content = message.content.strip()
            if not content.isdigit() or int(content) != expected:
                attempted = int(content) if content.isdigit() else None
                return await self._invalid(
                    message,
                    "Ce nombre ne suit pas la progression du compteur.",
                    expected=expected,
                    attempted=attempted,
                    reason="wrong",
                    row=row,
                )
            if row["last_user_id"] and int(row["last_user_id"]) == message.author.id:
                return await self._invalid(
                    message,
                    "Tu ne peux pas envoyer deux nombres consécutifs dans ce compteur.",
                    expected=expected,
                    attempted=expected,
                    reason="consecutive",
                    row=row,
                )
            await self.bot.db.execute(
                "UPDATE infinite_counter_config SET next_number=?,last_user_id=?,updated_at=? WHERE guild_id=?",
                (expected + 1, message.author.id, int(time.time()), message.guild.id),
            )
            try:
                await message.add_reaction(self._reaction(row, "react_ok", REACTION_OK_DEFAUT))
            except Exception:  # noqa: BLE001 — réaction refusée : le nombre reste validé
                pass
