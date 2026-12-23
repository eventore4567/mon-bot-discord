"""Commandes personnalisées à actions, gérées en « / » (30/10/2026).

Demande de Jayden, sur le modèle de DraftBot : le préfixe « + » est retiré
pour les commandes de SentriX mais reste pour les commandes PERSONNALISÉES du
serveur (préfixe réglable), et une commande peut enchaîner des actions :
message, ajout ou retrait de rôles, rôle temporaire, argent, XP. Le message
qui a déclenché la commande peut être supprimé.

La commande elle-même (nom, message) reste dans ``platform_custom_commands``
(cogs/platform_v4, partagée avec le dashboard). Ce module ajoute les actions
et l'exécute depuis ``PlatformV4.on_message`` (pas d'écouteur de plus).
"""
from __future__ import annotations

import logging
import time

import discord
from discord.ext import commands, tasks
from utils.command_prefixes import get_custom_prefix

from utils import checks, helpers
from utils import sentrix_panels as panels

logger = logging.getLogger("bot.custom-commands")

TABLES = (
    """
    CREATE TABLE IF NOT EXISTS custom_command_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        kind TEXT NOT NULL,
        value INTEGER NOT NULL DEFAULT 0,
        duration_s INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS custom_temp_roles (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        role_id INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        PRIMARY KEY (guild_id, user_id, role_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS custom_command_settings (
        guild_id INTEGER PRIMARY KEY,
        delete_trigger INTEGER NOT NULL DEFAULT 0
    )
    """,
)

#: Au plus 10 actions par commande, comme un enchaînement lisible.
MAX_ACTIONS = 10
LIBELLES = {
    "role_add": "Ajouter le rôle",
    "role_remove": "Retirer le rôle",
    "role_temp": "Rôle temporaire",
    "money": "Ajouter de l'argent",
    "xp": "Ajouter de l'XP",
}


def decrire(action) -> str:
    kind, value, duree = action["kind"], int(action["value"]), int(action["duration_s"])
    if kind in ("role_add", "role_remove"):
        return f"{LIBELLES[kind]} <@&{value}>"
    if kind == "role_temp":
        return f"{LIBELLES[kind]} <@&{value}> pendant {helpers.format_duration(duree)}"
    if kind == "money":
        return f"{LIBELLES[kind]} : {value}"
    return f"{LIBELLES.get(kind, kind)} : {value}"


async def actions_de(db, guild_id: int, name: str) -> list:
    return list(await db.fetchall(
        "SELECT * FROM custom_command_actions WHERE guild_id=? AND name=? ORDER BY id",
        (int(guild_id), str(name)),
    ))


async def supprimer_declencheur(db, guild_id: int) -> bool:
    row = await db.fetchone("SELECT delete_trigger FROM custom_command_settings WHERE guild_id=?", (int(guild_id),))
    return bool(row and row["delete_trigger"])


async def executer_actions(bot, message: discord.Message, name: str) -> list[str]:
    """Exécute les actions de la commande pour l'auteur du message. Rend les échecs."""
    member = message.author
    guild = message.guild
    echecs: list[str] = []
    for action in await actions_de(bot.db, guild.id, name):
        kind, value = action["kind"], int(action["value"])
        try:
            if kind in ("role_add", "role_remove", "role_temp"):
                role = guild.get_role(value)
                if role is None or guild.me is None or role >= guild.me.top_role or role.managed:
                    echecs.append(f"rôle <@&{value}> introuvable ou au-dessus de SentriX")
                    continue
                if kind == "role_remove":
                    await member.remove_roles(role, reason=f"Commande personnalisée {name}")
                else:
                    await member.add_roles(role, reason=f"Commande personnalisée {name}")
                if kind == "role_temp":
                    await bot.db.execute(
                        "INSERT INTO custom_temp_roles(guild_id,user_id,role_id,expires_at) VALUES(?,?,?,?) "
                        "ON CONFLICT(guild_id,user_id,role_id) DO UPDATE SET expires_at=excluded.expires_at",
                        (guild.id, member.id, role.id, int(time.time()) + int(action["duration_s"])),
                    )
            elif kind == "money":
                from cogs.setup_v2_core import module_enabled
                if not await module_enabled(bot, guild.id, "economy"):
                    echecs.append("module économie désactivé")
                    continue
                await bot.db.add_balance(guild.id, member.id, value)
            elif kind == "xp":
                from cogs.setup_v2_core import module_enabled
                if not await module_enabled(bot, guild.id, "levels"):
                    echecs.append("module niveaux désactivé")
                    continue
                levels = bot.get_cog("Levels")
                if levels is None or not hasattr(levels, "_apply_xp_delta"):
                    echecs.append("module niveaux indisponible")
                    continue
                _xp, niveau, monte = await levels._apply_xp_delta(guild.id, member.id, value)
                if monte:
                    await levels._assign_level_role(guild, member, niveau, await bot.db.get_stats_settings(guild.id))
        except discord.HTTPException:
            echecs.append(f"{LIBELLES.get(kind, kind)} refusé par Discord")
        except Exception:
            logger.exception("Action personnalisée %s échouée guild=%s", kind, guild.id)
            echecs.append(f"{LIBELLES.get(kind, kind)} impossible")
    return echecs


def _role_id(texte: str) -> int:
    chiffres = "".join(c for c in str(texte) if c.isdigit())
    return int(chiffres) if chiffres else 0


class CustomCommands(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        db = getattr(self.bot, "db", None)
        if db is not None:
            for table in TABLES:
                await db.execute(table)
        # PlatformV4 (stockage + exécution des commandes personnalisées) n'était
        # chargé qu'au démarrage du dashboard web : sans lui, aucune commande
        # personnalisée ne répondait. Le chargeur du dashboard vérifie sa présence.
        if self.bot.get_cog("PlatformV4") is None:
            try:
                from cogs import platform_v4

                await platform_v4.setup(self.bot)
            except Exception:
                logger.exception("PlatformV4 indisponible : commandes personnalisées inactives.")
        self.retirer_roles_temporaires.start()

    def cog_unload(self) -> None:
        self.retirer_roles_temporaires.cancel()

    @tasks.loop(minutes=1)
    async def retirer_roles_temporaires(self) -> None:
        db = getattr(self.bot, "db", None)
        if db is None:
            return
        rows = await db.fetchall("SELECT * FROM custom_temp_roles WHERE expires_at <= ?", (int(time.time()),))
        for row in rows:
            guild = self.bot.get_guild(int(row["guild_id"]))
            member = guild.get_member(int(row["user_id"])) if guild else None
            role = guild.get_role(int(row["role_id"])) if guild else None
            if member is not None and role is not None and role in member.roles:
                try:
                    await member.remove_roles(role, reason="Rôle temporaire expiré (commande personnalisée)")
                except discord.HTTPException:
                    continue
            await db.execute(
                "DELETE FROM custom_temp_roles WHERE guild_id=? AND user_id=? AND role_id=?",
                (row["guild_id"], row["user_id"], row["role_id"]),
            )

    @retirer_roles_temporaires.before_loop
    async def _avant(self) -> None:
        await self.bot.wait_until_ready()

    def _platform(self):
        return self.bot.get_cog("PlatformV4")

    async def _commande(self, guild_id: int, nom: str):
        return await self.bot.db.fetchone(
            "SELECT * FROM platform_custom_commands WHERE guild_id=? AND name=?", (guild_id, nom.lower().lstrip("+"))
        )

    async def _ajouter_action(self, ctx, nom: str, kind: str, value: int, duree: int = 0):
        row = await self._commande(ctx.guild.id, nom)
        if row is None:
            return await panels.envoyer(ctx, panels.Panneau(
                titre="Commande introuvable", sous_titre=f"Créez-la d'abord avec `/custom create`.", kind="danger"))
        if len(await actions_de(self.bot.db, ctx.guild.id, row["name"])) >= MAX_ACTIONS:
            return await panels.envoyer(ctx, panels.Panneau(
                titre="Trop d'actions", sous_titre=f"{MAX_ACTIONS} actions au plus par commande.", kind="warning"))
        await self.bot.db.execute(
            "INSERT INTO custom_command_actions(guild_id,name,kind,value,duration_s) VALUES(?,?,?,?,?)",
            (ctx.guild.id, row["name"], kind, int(value), int(duree)),
        )
        await self._montrer(ctx, row["name"], titre="Action ajoutée")

    async def _montrer(self, ctx, nom: str, *, titre: str | None = None):
        row = await self._commande(ctx.guild.id, nom)
        if row is None:
            return await panels.envoyer(ctx, panels.Panneau(titre="Commande introuvable", sous_titre=nom, kind="danger"))
        conf = await self.bot.db.get_guild_config(ctx.guild.id)
        prefixe = await get_custom_prefix(self.bot, ctx.guild.id)
        actions = await actions_de(self.bot.db, ctx.guild.id, row["name"])
        lignes = [panels.Ligne("Déclencheur", f"`{prefixe}{row['name']}`"),
                  panels.Ligne("Message", str(row["response"])[:300])]
        for i, action in enumerate(actions, 1):
            lignes.append(panels.Ligne(f"Action {i}", decrire(action)))
        await panels.envoyer(ctx, panels.Panneau(
            titre=titre or f"Commande {prefixe}{row['name']}",
            sections=[panels.Section("Commande personnalisée", lignes)], kind="success" if titre else "info"))

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CustomCommands(bot))
