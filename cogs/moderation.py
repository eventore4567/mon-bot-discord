"""
Cog MODÉRATION.
/ban /tempban /unban /kick /mute /unmute /warn /unwarn /warnings /clearwarnings
/clear /slowmode /lock /unlock /hide /show /nickname /resetnick /move /disconnect
/case /modhistory

Toutes les commandes existent en slash ET en commande préfixée (+), vérifient les
permissions, respectent la hiérarchie des rôles et journalisent dans le salon de logs.

Refonte visuelle (Phase 3, design premium/sombre) : chaque sanction RÉELLEMENT exécutée
(ban/tempban/unban/kick/mute/unmute/warn, y compris le ban automatique par seuil
d'avertissements) reçoit maintenant un numéro de dossier séquentiel PAR SERVEUR (jamais
partagé entre serveurs, jamais deviné — voir database/db.py::record_sanction()), affiché
sur une "fiche de sanction" façon design_system. /case permet de retrouver une sanction
précise par son numéro, /modhistory affiche l'historique complet d'un membre (tous types
confondus, pas seulement les avertissements comme avec /warnings).

Réponses : une sanction répond dans le salon par UNE ligne de texte
(« @membre a été banni. ») via panels.texte_court ; la fiche complète (membre,
modérateur, raison, durée, dossier, historique) part dans le salon de logs. Les
commandes d'information (/warnings, /case, /modhistory) gardent leur panneau.
"""

import asyncio
import io
import logging
import re
import time
from datetime import datetime, timedelta
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
from utils import embeds, checks, fermeture_salon, helpers, design_system, log_service
from utils.slash_privacy import reponse_privee
from utils.audit_trail import journaliser, noter_acteur
from utils import sentrix_panels as panels
from utils.helpers import parse_duration
from utils.v22_rules import clean_reason
from database.db import now
from services import moderation as moderation_service
from utils.moderation_feedback import build_hierarchy_refusal, build_sanction_confirmation

logger = logging.getLogger("bot.moderation")

# Sentinelle distincte de None : None est une valeur légitime pour case_number
# quand la persistance a déjà été tentée par le service et a ÉCHOUÉ (Core V2,
# Phase 2) — log_sanction ne doit alors PAS retenter un appel non protégé.
_CASE_NUMBER_UNSET = object()


class _BanPurgeSelect(discord.ui.Select):
    """Affiché uniquement après « Oui », avec les périodes acceptées par Discord."""

    def __init__(self):
        super().__init__(
            placeholder="Choisir les anciens messages à supprimer",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label="15 minutes", value="900"),
                discord.SelectOption(label="1 heure", value="3600"),
                discord.SelectOption(label="24 heures", value="86400"),
            ],
        )

    async def callback(self, interaction: discord.Interaction):
        await self.view.apply_ban(interaction, int(self.values[0]))


class _BanPurgeView(discord.ui.View):
    """Confirmation privée de /ban : Oui -> durée, Non -> ban sans purge."""

    def __init__(
        self, cog, ctx: commands.Context, target: discord.Member,
        reason: str, *, envoyer_mp: bool = True,
    ):
        super().__init__(timeout=150)
        self.cog = cog
        self.ctx = ctx
        self.target = target
        self.reason = reason
        self.envoyer_mp = envoyer_mp
        self.actor_id = ctx.author.id
        self.guild_id = ctx.guild.id
        self.message = None
        self.executing = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or interaction.user.id != self.actor_id
        ):
            await interaction.response.send_message(
                "Seul le modérateur ayant lancé /ban peut répondre.", ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Oui", style=discord.ButtonStyle.primary)
    async def yes(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.clear_items()
        self.add_item(_BanPurgeSelect())
        cancel = discord.ui.Button(label="Annuler", style=discord.ButtonStyle.secondary)
        cancel.callback = self.cancel
        self.add_item(cancel)
        await interaction.response.edit_message(
            content=(
                f"**Bannissement de {self.target.display_name}**\n"
                "Combien de temps d'anciens messages voulez-vous supprimer ?\n"
                "Cette période concerne les messages AVANT le bannissement, pas sa durée."
            ),
            view=self,
        )

    @discord.ui.button(label="Non", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.apply_ban(interaction, 0)

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.danger)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cancel(interaction)

    async def cancel(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(
            content="Bannissement annulé : aucune sanction appliquée.", view=None,
        )

    async def apply_ban(self, interaction: discord.Interaction, seconds: int):
        if self.executing:
            await interaction.response.send_message("Bannissement déjà en cours.", ephemeral=True)
            return
        self.executing = True
        self.stop()
        await interaction.response.edit_message(content="Bannissement en cours…", view=None)
        try:
            result = await self.cog._perform_ban(
                self.ctx, self.target, self.reason,
                delete_message_seconds=seconds, send_confirmation=False,
                envoyer_mp=self.envoyer_mp,
            )
        except discord.Forbidden:
            result = "Bannissement impossible : vérifie les permissions de SentriX."
        except discord.HTTPException:
            logger.exception("Erreur Discord pendant le /ban confirmé.")
            result = "Bannissement refusé par Discord."
        except Exception:
            logger.exception("Erreur inattendue après confirmation du /ban.")
            result = "Le résultat du bannissement est incertain. Vérifie les logs."
        try:
            await interaction.edit_original_response(content=result, view=None)
        except discord.HTTPException:
            logger.exception("Impossible d'éditer la confirmation du /ban.")

    async def on_timeout(self):
        self.stop()
        if self.message is not None and not self.executing:
            try:
                await self.message.edit(
                    content="Choix expiré : aucun bannissement effectué.", view=None,
                )
            except (discord.HTTPException, AttributeError):
                pass


#: Indicateurs de frappe en vol. Au niveau du module et non de l'instance :
#: asyncio ne garde qu'une référence faible aux tâches, donc sans cet ensemble
#: le ramasse-miettes peut en annuler une avant son envoi. Le mettre sur le cog
#: le rendrait aussi indisponible aux tests qui construisent un Moderation sans
#: passer par __init__ — et c'est exactement ce qui a cassé vingt-sept d'entre
#: eux au premier essai.
_TACHES_TYPING: set[asyncio.Task] = set()

#: La confirmation d'une sanction est un accusé de réception, pas une archive :
#: le dossier numéroté vit dans les journaux et y reste. La laisser dans le
#: salon de commande empile des cartes que personne ne relit. Assez long pour
#: être lu, assez court pour ne pas encombrer.
DELAI_RETRAIT_CONFIRMATION_SECONDES = 20

#: Une carte de sanction nomme le membre visé ET le staff qui agit. Avec le
#: défaut de panels (`users=True`), les deux recevaient une notification à
#: chaque sanction — y compris le modérateur pour sa propre action. La mention
#: reste cliquable et lisible ; elle ne sonne plus.
_SANS_PING = discord.AllowedMentions.none()

_TACHES_RETRAIT: set[asyncio.Task] = set()


async def _retirer_la_confirmation(ctx, message, delai: float) -> None:
    """Efface l'accusé de réception après coup, sans jamais faire échouer la sanction.

    Deux surfaces, deux façons de supprimer : un message classique se supprime
    lui-même, une réponse d'interaction différée passe par l'interaction. On
    tente la première et on retombe sur la seconde.
    """
    try:
        await asyncio.sleep(delai)
        if message is not None:
            try:
                await message.delete()
                return
            except discord.NotFound:
                return
            except (discord.Forbidden, discord.HTTPException, AttributeError):
                pass
        interaction = getattr(ctx, "interaction", None)
        if interaction is not None:
            await interaction.delete_original_response()
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("Confirmation de sanction non retirée.", exc_info=True)

# Cooldown métier explicite : le runtime SentriX supprime volontairement les
# decorators cooldown Discord globaux. Celui-ci protège seulement clear contre
# les doubles purges / 429 et est partagé entre +clear et /clear.
_CLEAR_COOLDOWN_SECONDS = 2.0
#: Attente maximale de la suppression avant de répondre. Au-delà (messages de plus
#: de 14 jours : Discord impose un appel chacun), elle se termine en arrière-plan.
_CLEAR_ATTENTE_SECONDES = 0.8
#: Salons réservés par un +clear (None tant que sa purge n'est pas lancée) : un second
#: recompterait les mêmes messages.
_CLEAR_EN_COURS: dict[int, asyncio.Task | None] = {}
_CLEAR_COOLDOWNS: dict[tuple[int, int], float] = {}


def _claim_clear_cooldown(guild_id: int, user_id: int) -> float:
    now_mono = time.monotonic()
    key = (int(guild_id), int(user_id))
    expires = _CLEAR_COOLDOWNS.get(key, 0.0)
    if expires > now_mono:
        return expires - now_mono
    _CLEAR_COOLDOWNS[key] = now_mono + _CLEAR_COOLDOWN_SECONDS
    if len(_CLEAR_COOLDOWNS) > 4096:
        for stale_key, stale_expiry in list(_CLEAR_COOLDOWNS.items()):
            if stale_expiry <= now_mono:
                _CLEAR_COOLDOWNS.pop(stale_key, None)
    return 0.0


def _hierarchy_refusal_panel(message: str) -> discord.ui.LayoutView | None:
    """Le refus de hiérarchie est une petite carte native, pas une bannière."""
    return build_hierarchy_refusal(message)


#: Paliers d'avertissements (/setup → Modération) : mute d'1 h, expulsion.
PALIER_MUTE_SECONDES = 3600
_SCHEMA_PALIERS = (
    "CREATE TABLE IF NOT EXISTS sanction_paliers ("
    "guild_id INTEGER PRIMARY KEY, mute_at INTEGER NOT NULL DEFAULT 0, kick_at INTEGER NOT NULL DEFAULT 0)"
)


async def lire_paliers(bot, guild_id: int) -> dict[str, int]:
    """Lecture seule : table absente (jamais réglée) ou illisible = aucun palier."""
    try:
        row = await bot.db.fetchone("SELECT mute_at, kick_at FROM sanction_paliers WHERE guild_id=?", (int(guild_id),))
    except Exception:  # noqa: BLE001 — aucun palier plutôt qu'un warn qui échoue
        row = None
    try:
        return {"mute": int((row["mute_at"] if row else 0) or 0), "kick": int((row["kick_at"] if row else 0) or 0)}
    except (TypeError, KeyError, ValueError):
        return {"mute": 0, "kick": 0}


async def regler_paliers(bot, guild_id: int, mute: int, kick: int) -> None:
    await bot.db.execute(_SCHEMA_PALIERS)
    await bot.db.execute(
        "INSERT INTO sanction_paliers (guild_id, mute_at, kick_at) VALUES (?,?,?) "
        "ON CONFLICT(guild_id) DO UPDATE SET mute_at=excluded.mute_at, kick_at=excluded.kick_at",
        (int(guild_id), int(mute), int(kick)),
    )


#: 25/11/2026 : « Annuler la sanction » sous /case <numéro> (venait de +modundo,
#: cogs/v17_moderation_security, jamais chargé en production depuis août).
SANCTIONS_ANNULABLES = frozenset({"ban", "tempban", "hackban", "mute", "warn"})
_SCHEMA_ANNULATIONS = (
    "CREATE TABLE IF NOT EXISTS sanction_annulations ("
    "guild_id INTEGER NOT NULL, case_number INTEGER NOT NULL, undone_by INTEGER, "
    "detail TEXT, undone_at INTEGER, PRIMARY KEY (guild_id, case_number))"
)


class AnnulerDossierView(discord.ui.View):
    """Un bouton sous la fiche d'un dossier : annuler la sanction."""

    def __init__(self, cog: "Moderation", guild_id: int, numero: int):
        super().__init__(timeout=600)
        self.cog = cog
        self.guild_id = int(guild_id)
        self.numero = int(numero)

    @discord.ui.button(label="Annuler la sanction", style=discord.ButtonStyle.secondary, emoji="↩️")
    async def annuler(self, interaction: discord.Interaction, button: discord.ui.Button):
        perms = getattr(interaction.user, "guild_permissions", None)
        if interaction.guild is None or not getattr(perms, "moderate_members", False):
            return await interaction.response.send_message(
                "❌ Il faut la permission « Exclure temporairement des membres ».", ephemeral=True,
            )
        await interaction.response.defer(ephemeral=True)
        ok, texte = await self.cog.annuler_dossier(interaction.guild, self.numero, interaction.user)
        if ok:
            # Pas d'édition du message (Components V2) : un second clic est
            # refusé par annuler_dossier (« déjà été annulé »).
            try:
                await journaliser(self.cog.bot, interaction, "moderation", "↩️ Sanction annulée", {
                    "📁 Dossier": f"#{self.numero}", "📝 Détail": texte,
                })
            except Exception:  # noqa: BLE001 — le journal ne bloque pas l'annulation
                logger.debug("Journal d'annulation indisponible.", exc_info=True)
        await interaction.followup.send(("↩️ " if ok else "❌ ") + texte, ephemeral=True)


#: Un MP de sanction lent ne retarde jamais la sanction elle-même.
MP_SANCTION_DELAI_MAX = 2.5


class Moderation(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.check_tempactions.start()

    def cog_unload(self):
        self.check_tempactions.cancel()

    @tasks.loop(minutes=1)
    async def check_tempactions(self):
        """Lève les sanctions temporaires échues.

        Toute exception qui sortait d'ici TERMINAIT la tâche : discord.py n'en
        relance que les erreurs réseau de sa liste de reconnexion, et le
        watchdog Mastery était incapable de ressusciter une boucle terminée.
        Un seul incident figeait donc l'expiration des tempbans jusqu'au
        prochain déploiement. Chaque étape est désormais isolée.
        """
        try:
            rows = await self.bot.db.fetchall("SELECT * FROM tempactions WHERE expires_at <= ?", (now(),))
        except Exception:
            logger.exception("Lecture des sanctions temporaires impossible ; nouvel essai dans une minute.")
            return

        for row in rows:
            try:
                consommer = await self._expirer_tempaction(row)
            except Exception:
                # Une ligne défectueuse ne doit jamais emporter la boucle entière —
                # ni être consommée : on la rejouera au tour suivant.
                logger.exception("Expiration de la sanction temporaire #%s impossible.", row["id"])
                continue

            if not consommer:
                # Discord n'a PAS confirmé la levée : garder la ligne est la seule
                # chose qui garantisse un nouvel essai. La supprimer laisserait un
                # bannissement « temporaire » devenir définitif en silence.
                continue

            try:
                await self.bot.db.execute("DELETE FROM tempactions WHERE id = ?", (row["id"],))
            except Exception:
                logger.exception("Suppression de la sanction temporaire #%s impossible.", row["id"])

    async def _expirer_role_de_mute(self, row) -> bool:
        """Fin naturelle d'un mute : on retire le rôle de mute donné par SentriX.

        Le timeout Discord se lève seul, mais le rôle restait pour toujours.
        Rien n'est retiré s'il a été posé à la main (cogs/automatic_role_rules).
        """
        from cogs import automatic_role_rules
        from utils import cluster

        guild, etat = cluster.etat_serveur(self.bot, row["guild_id"])
        if guild is None:
            return etat == cluster.PARTI  # indisponible ou ailleurs : on réessaiera
        member = guild.get_member(int(row["user_id"]))
        if member is None:
            try:
                member = await guild.fetch_member(int(row["user_id"]))
            except discord.NotFound:
                return True  # parti du serveur : il n'a plus le rôle
            except discord.HTTPException:
                return False
        if member.is_timed_out():
            return False  # re-muté entre-temps : le rôle reste jusqu'à la nouvelle fin
        etat_role = await automatic_role_rules.take_back(
            self.bot, member, automatic_role_rules.MUTE_ACTION, reason="Fin du mute"
        )
        return etat_role != "refuse"

    async def _expirer_tempaction(self, row) -> bool:
        """Lève UNE sanction échue.

        Retourne True si la ligne peut être supprimée, False s'il faut la rejouer.

        Ce booléen est tout l'enjeu : la ligne était auparavant supprimée dans un
        ``finally``, donc même quand Discord refusait le débannissement. Une simple
        HTTPException passagère laissait le membre banni ET effaçait la seule trace
        qui aurait permis de réessayer — le bannissement temporaire devenait
        définitif sans que rien ne le signale.

        Après un débannissement réussi, un échec de journalisation remonte à
        l'appelant, qui garde la ligne : le tour suivant retombera sur NotFound et
        la consommera. Réessayer est donc toujours sans danger.
        """
        if row["action"] == "mute_role":
            return await self._expirer_role_de_mute(row)
        guild = self.bot.get_guild(row["guild_id"])
        if not guild or row["action"] != "ban":
            return True  # rien à lever ici : la ligne n'a plus d'objet

        try:
            await guild.unban(discord.Object(id=row["user_id"]), reason="Fin du bannissement temporaire")
        except discord.NotFound:
            # Discord confirme qu'il n'y a plus de bannissement : la sanction EST
            # levée (débannissement manuel, par exemple). Rien à annoncer.
            return True
        except discord.HTTPException as exc:
            # Couvre aussi Forbidden, qui en hérite : permission retirée, panne
            # passagère, rate limit. Dans tous ces cas la levée n'est PAS acquise.
            logger.warning(
                "Débannissement automatique refusé par Discord (serveur %s, membre %s) : %r ; "
                "la sanction est conservée et sera réessayée.",
                row["guild_id"],
                row["user_id"],
                exc,
            )
            return False

        try:
            case_number = await self.bot.db.record_sanction(
                guild.id,
                row["user_id"],
                self.bot.user.id,
                "unban",
                "Fin du bannissement temporaire (automatique)",
            )
        except Exception:
            case_number = None
            logger.exception(
                "Dossier d'unban automatique non persisté guild=%s user=%s.",
                guild.id,
                row["user_id"],
            )

        title = (
            f"⏰ Dossier #{case_number} — Fin de sanction temporaire"
            if case_number is not None
            else "⏰ Fin de sanction temporaire — dossier non enregistré"
        )
        e = design_system.create_embed(
            title=title,
            colour=config.COLOR_INFO,
            footer="SentriX",
        )
        e.add_field(
            name="👤 Utilisateur",
            value=f"<@{row['user_id']}>\n`ID: {row['user_id']}`",
            inline=False,
        )
        e.add_field(
            name="📄 Détail",
            value="Débanni automatiquement (fin du tempban)",
            inline=False,
        )
        try:
            await self.log_action(guild, e)
        except Exception:
            logger.exception(
                "Log d'unban automatique non envoyé guild=%s user=%s.",
                guild.id,
                row["user_id"],
            )

        # Discord a confirmé le débannissement : la ligne est consommable même si
        # l'audit DB/log secondaire a échoué. La conserver ne recréerait pas le log
        # au prochain cycle (Discord répondrait NotFound), mais laisserait une ligne
        # temporaire obsolète inutilement.
        return True

    @check_tempactions.before_loop
    async def before_check_tempactions(self):
        await self.bot.wait_until_ready()

    @check_tempactions.error
    async def check_tempactions_error(self, error: BaseException) -> None:
        """Dernier filet, indépendant du watchdog Mastery (qui peut ne pas être chargé)."""
        logger.error("Boucle check_tempactions interrompue (%r) ; relance immédiate.", error)
        self.check_tempactions.restart()

    # Type d'événement du journal par action : c'est lui qui pilote la phrase narrative
    # de la carte (« X a été mis en timeout par Y pour 1 minute »). Avec le type générique
    # « moderation », la carte perdait modérateur et durée.
    SANCTION_EVENT_TYPES = {
        "ban": "member_ban", "tempban": "member_ban", "kick": "member_kick", "mute": "member_timeout",
        "unmute": "member_untimeout", "warn": "member_warn", "unban": "member_unban",
    }

    async def log_action(self, guild: discord.Guild, embed: discord.Embed, event_type: str = "moderation"):
        # Utilise le salon "logs-moderation" dédié s'il existe (via /create-logs), sinon
        # retombe sur le salon de logs général — jamais de log perdu.
        await helpers.send_log(self.bot, guild, event_type, embed)

    async def log_simple(
        self,
        ctx: commands.Context,
        event_type: str,
        titre: str,
        champs: dict[str, str],
    ) -> None:
        """Journalise une action d'administration qui n'est PAS une sanction.

        ``log_sanction`` ouvre un dossier numéroté contre un membre : inadapté à un
        verrouillage de salon ou à un changement de pseudo. Ces actions changent
        pourtant le serveur, et elles ne laissaient AUCUNE trace — mesuré sur le bot
        booté (tools/log_trace_sweep.py). Leur seule preuve était le message dans le
        salon, que son auteur peut supprimer.

        Comme pour une sanction, l'échec du journal ne doit jamais transformer en
        erreur une action Discord déjà réellement appliquée.
        """
        await journaliser(self.bot, ctx, event_type, titre, champs)

    # "kind" détermine seulement la couleur de la fiche (succès/avertissement/danger) —
    # l'action elle-même (ce qui a réellement été fait) reste toujours le texte exact.
    SANCTION_KIND = {
        "ban": "danger", "tempban": "danger", "kick": "danger", "mute": "warning",
        "warn": "warning", "unban": "success", "unmute": "success",
    }
    SANCTION_LABELS = {
        "ban": "🔨 Bannissement", "tempban": "🔨 Bannissement temporaire", "kick": "👢 Expulsion",
        "mute": "🔇 Mute (timeout)", "warn": "⚠️ Avertissement", "unban": "🔓 Débannissement",
        "unmute": "🔊 Unmute",
    }

    DM_ACTION_LABELS = {
        "ban": "bannissement",
        "tempban": "bannissement temporaire",
        "kick": "expulsion",
        "mute": "mute",
        "warn": "avertissement",
        "unban": "débannissement",
        "unmute": "retrait du mute",
    }
    DM_ACTION_ALIASES = {
        "banni": "ban",
        "bannissement": "ban",
        "temp-ban": "tempban",
        "expulsion": "kick",
        "timeout": "mute",
        "avertissement": "warn",
        "demute": "unmute",
        "démute": "unmute",
        "deban": "unban",
        "déban": "unban",
    }
    DEFAULT_DM_TEMPLATES = {
        "ban": "Vous avez été banni de {serveur}.\nRaison : {raison}",
        "tempban": "Vous avez été banni temporairement de {serveur} pendant {duree}.\nRaison : {raison}",
        "kick": "Vous avez été expulsé de {serveur}.\nRaison : {raison}",
        "mute": "Vous avez été rendu muet sur {serveur} pendant {duree}.\nRaison : {raison}",
        "warn": "Vous avez reçu un avertissement sur {serveur}.\nRaison : {raison}",
        "unban": "Votre bannissement de {serveur} a été retiré.\nRaison : {raison}",
        "unmute": "Votre mute sur {serveur} a été retiré.\nRaison : {raison}",
    }

    async def log_sanction(
        self, ctx: commands.Context, action: str, target: discord.abc.User, reason: str,
        duration_seconds: int | None = None, extra_fields: dict | None = None,
        case_number: int | None = _CASE_NUMBER_UNSET,
    ) -> discord.Embed:
        """Point de passage UNIQUE pour toute sanction réelle : enregistre le dossier en
        base (numéro de dossier séquentiel réel), construit la fiche visuelle, l'envoie
        dans le salon de logs, et retourne l'embed pour l'affichage dans le salon courant.

        ``case_number`` : optionnel, rétrocompatible. Si fourni — y compris explicitement
        None (Core V2, Phase 2 — services/moderation.py::persist_sanction() déjà tenté par
        l'appelant, et échoué) — la persistance n'est PAS retentée ici : un None explicite
        veut dire « déjà essayé, ne recommence pas sans protection ». Seule l'ABSENCE
        d'argument (comportement historique, inchangé pour tempban/kick/mute/unmute/warn/
        unban tant qu'ils ne sont pas migrés) déclenche encore la persistance directe,
        non protégée, ici."""
        if case_number is _CASE_NUMBER_UNSET:
            try:
                case_number = await self.bot.db.record_sanction(
                    ctx.guild.id,
                    target.id,
                    ctx.author.id,
                    action,
                    reason,
                    duration_seconds,
                )
            except Exception:
                # La sanction Discord peut déjà être réellement appliquée. Une panne
                # de persistance du dossier ne doit jamais transformer ce succès en
                # "commande échouée" côté modérateur.
                case_number = None
                logger.exception(
                    "Dossier de sanction non persisté guild=%s target=%s action=%s.",
                    ctx.guild.id,
                    target.id,
                    action,
                )
        kind = self.SANCTION_KIND.get(action, "danger")
        colour = {"success": config.COLOR_SUCCESS, "warning": config.COLOR_WARNING, "danger": config.COLOR_ERROR}[kind]
        label = self.SANCTION_LABELS.get(action, action)
        style = design_system.CATEGORY_STYLES["moderation"]
        # La sanction Discord a réussi même quand case_number est None (échec de
        # persistance, Core V2 Phase 2) — jamais "Dossier #None", un texte honnête.
        titre_dossier = f"Dossier #{case_number}" if case_number is not None else "Sanction (dossier non enregistré)"
        e = design_system.create_embed(
            title=f"{style['emoji']} {titre_dossier} — {label}",
            colour=colour,
            thumbnail=target.display_avatar.url if hasattr(target, "display_avatar") else None,
            footer="SentriX",
        )
        e.add_field(name="👤 Membre", value=f"{getattr(target, 'mention', target)}\n`ID: {target.id}`", inline=True)
        e.add_field(name="🛡️ Modérateur", value=f"{ctx.author.mention}\n`ID: {ctx.author.id}`", inline=True)
        try:
            total = await self.bot.db.get_sanction_count(ctx.guild.id, target.id)
        except Exception:
            total = None
            logger.exception(
                "Comptage de l'historique indisponible guild=%s target=%s.",
                ctx.guild.id,
                target.id,
            )
        e.add_field(
            name="📁 Historique",
            value=(
                f"{total} sanction(s) au total pour ce membre"
                if total is not None
                else "Indisponible temporairement"
            ),
            inline=True,
        )
        if duration_seconds:
            e.add_field(name="⏱️ Durée", value=helpers.format_duration(duration_seconds), inline=True)
        e.add_field(name="📝 Raison", value=reason or "Aucune raison fournie", inline=False)
        for name, value in (extra_fields or {}).items():
            e.add_field(name=name, value=value, inline=False)
        try:
            await self.log_action(
                ctx.guild,
                e,
                self.SANCTION_EVENT_TYPES.get(action, "moderation"),
            )
        except Exception:
            # Le log est important pour l'audit, mais il reste secondaire par
            # rapport à la vérité Discord : l'action a déjà été exécutée.
            logger.exception(
                "Journal de sanction non envoyé guild=%s target=%s action=%s.",
                ctx.guild.id,
                target.id,
                action,
            )
        return e

    # Deux appels identiques (même serveur, même action, même cible) en moins de
    # SANCTION_DUPLICATE_TTL s : double clic, double envoi, deux modérateurs en même
    # temps. Le second est annulé au lieu de produire deux dossiers et deux MP.
    SANCTION_DUPLICATE_TTL = 6.0

    def _sanction_duplicate(self, ctx: commands.Context, action: str, target_id: int | None) -> bool:
        if ctx.guild is None or target_id is None:
            return False
        # Par instance (jamais un dict partagé au niveau de la classe).
        recent: dict[tuple[int, str, int], float] = self.__dict__.setdefault("_recent_sanctions", {})
        key = (int(ctx.guild.id), str(action), int(target_id))
        mono = time.monotonic()
        previous = recent.get(key)
        if previous is not None and mono - previous <= self.SANCTION_DUPLICATE_TTL:
            return True
        recent[key] = mono
        if len(recent) > 5000:
            cutoff = mono - 30.0
            for candidate, stamp in list(recent.items()):
                if stamp < cutoff:
                    recent.pop(candidate, None)
        return False

    @staticmethod
    def _normalise_prefix_duration(duree: str, raison: str) -> tuple[str, str]:
        """Réassemble les durées françaises que le parseur préfixe coupe en deux mots
        (`+mute @x 10 minutes spam` → durée « 10 minutes », raison « spam »)."""
        raw_duration = str(duree or "").strip()
        raw_reason = str(raison or "").strip()
        if parse_duration(raw_duration) is not None or not raw_reason:
            return raw_duration, raw_reason or "Aucune raison"
        first, *rest = raw_reason.split(maxsplit=1)
        candidate = f"{raw_duration} {first}".strip()
        if parse_duration(candidate) is None:
            return raw_duration, raw_reason or "Aucune raison"
        return candidate, rest[0] if rest else "Aucune raison"

    async def _reply(self, ctx: commands.Context, message: str, *, ephemere: bool = False):
        """Une phrase libre, en texte simple (25/11/2026) ; refus de hiérarchie raccourci."""
        # En « / », la réponse d'une action de modération est privée (utils/slash_privacy).
        ephemere = ephemere or reponse_privee(ctx)
        from utils.moderation_feedback import phrase_de_refus

        # Refus, erreur ou information : la phrase seule, sans bouton de suite.
        return await panels.phrase_libre(ctx, phrase_de_refus(message) or message, ephemere=ephemere, suites=False)

    async def _confirm_sanction(
        self, ctx: commands.Context, action: str, target: discord.abc.User,
        reason: str, case_number: int | None, *,
        suffix: str = "", duration: str | None = None,
    ):
        """Une confirmation Discord premium, même pour une sanction sans dossier DB."""
        # 25/11/2026 : « une phrase libre » — texte simple, sans carte, sans
        # bouton de suite ni ligne de mémoire. Le dossier complet reste dans les logs.
        from utils.moderation_feedback import phrase_de_sanction

        texte = phrase_de_sanction(
            action=action, target=target, reason=reason, case_number=case_number,
            suffix=suffix, duration=duration,
        )
        privee = reponse_privee(ctx)
        message = await panels.phrase_libre(ctx, texte, ephemere=privee)
        if privee:
            # Visible du seul modérateur : rien à retirer du salon.
            return message
        tache = asyncio.create_task(
            _retirer_la_confirmation(ctx, message, DELAI_RETRAIT_CONFIRMATION_SECONDES)
        )
        _TACHES_RETRAIT.add(tache)
        tache.add_done_callback(_TACHES_RETRAIT.discard)
        return message

    async def _ack(self, ctx: commands.Context):
        """Accuse réception IMMÉDIATEMENT, avant tout appel API/DB. Corrige la lenteur
        perçue du système de modération : chaque sanction enchaîne plusieurs appels
        séquentiels (DM au membre, action Discord, écriture en base du dossier, envoi
        du log, PUIS seulement la réponse) — sans accusé de réception immédiat, une
        commande slash dépasse facilement les 3 secondes de Discord et affiche
        « L'application ne répond plus », et une commande texte ne donne aucun signe
        de vie pendant tout ce temps. Pour une interaction, on defer() tout de suite
        (le petit indicateur "réflexion en cours" apparaît instantanément) ; pour une
        commande texte, on affiche l'indicateur de frappe."""
        if ctx.interaction:
            # Obligatoire et bloquant : Discord ferme l'interaction sans accusé
            # sous trois secondes.
            if not ctx.interaction.response.is_done():
                await ctx.interaction.response.defer(ephemeral=reponse_privee(ctx))
            return
        # En préfixe, l'indicateur de frappe n'a besoin que d'être DEMANDÉ pour
        # apparaître ; attendre sa confirmation ajoutait un aller-retour Discord
        # complet avant même de commencer le travail. Mesuré à 300 ms par appel
        # en production, sur les six que +mute enchaîne. On le lance et on passe :
        # l'indicateur s'affiche pareil, la sanction part plus tôt.
        tache = asyncio.create_task(self._typing_silencieux(ctx))
        _TACHES_TYPING.add(tache)
        tache.add_done_callback(_TACHES_TYPING.discard)

    async def _typing_silencieux(self, ctx: commands.Context) -> None:
        """Indicateur de frappe best-effort : son échec ne concerne personne."""
        try:
            await ctx.typing()
        except Exception:
            logger.debug("Indicateur de frappe non affiché.", exc_info=True)

    @classmethod
    def _normalise_dm_action(cls, action: str) -> str | None:
        value = action.casefold().strip()
        value = cls.DM_ACTION_ALIASES.get(value, value)
        return value if value in cls.DEFAULT_DM_TEMPLATES else None

    async def _get_sanction_dm_template(self, guild_id: int, action: str) -> str | None:
        row = await self.bot.db.fetchone(
            "SELECT message, enabled FROM sanction_dm_templates WHERE guild_id = ? AND action = ?",
            (guild_id, action),
        )
        if row is None:
            return self.DEFAULT_DM_TEMPLATES[action]
        if not row["enabled"]:
            return None
        return row["message"]

    @staticmethod
    def _render_sanction_dm_text(
        template: str,
        *,
        target: discord.abc.User,
        guild: discord.Guild,
        reason: str,
        duration_seconds: int | None,
        actor: discord.abc.User,
        action_label: str,
    ) -> str:
        """Substitution pure des variables du gabarit — extrait de
        _send_sanction_dm pour être réutilisable par services/moderation.py
        (Core V2, Phase 2) sans dupliquer la logique de substitution."""
        values = {
            "membre": getattr(target, "display_name", str(target)),
            "serveur": guild.name,
            "raison": reason or "Aucune raison fournie",
            "duree": helpers.format_duration(duration_seconds) if duration_seconds else "Non précisée",
            "moderateur": getattr(actor, "display_name", str(actor)),
            "action": action_label,
        }
        message = template
        for key, value in values.items():
            message = message.replace("{" + key + "}", str(value))
        return message[:1900]

    async def _send_sanction_dm(
        self,
        ctx: commands.Context,
        target: discord.abc.User,
        action: str,
        reason: str,
        duration_seconds: int | None = None,
    ) -> bool:
        """Envoyer le MP configuré. Un MP fermé ne bloque jamais la sanction.

        Jamais plus de 2,5 s : un MP lent ne retarde pas la sanction. Le délai et
        le nettoyage du motif venaient de la couche cogs/sentrix_v22 ; réintégrés
        le 24/11/2026 (refactorisation, étape 1).
        """
        try:
            return await asyncio.wait_for(
                self._envoyer_mp_de_sanction(ctx, target, action, clean_reason(reason), duration_seconds),
                timeout=MP_SANCTION_DELAI_MAX,
            )
        except asyncio.TimeoutError:
            logger.info("MP de sanction expiré après %.1f s (action=%s).", MP_SANCTION_DELAI_MAX, action)
            return False

    async def _envoyer_mp_de_sanction(
        self,
        ctx: commands.Context,
        target: discord.abc.User,
        action: str,
        reason: str,
        duration_seconds: int | None = None,
    ) -> bool:
        template = await self._get_sanction_dm_template(ctx.guild.id, action)
        if template is None:
            return False
        message = self._render_sanction_dm_text(
            template,
            target=target,
            guild=ctx.guild,
            reason=reason,
            duration_seconds=duration_seconds,
            actor=ctx.author,
            action_label=self.DM_ACTION_LABELS[action],
        )
        try:
            await target.send(message, allowed_mentions=discord.AllowedMentions.none())
            return True
        except discord.HTTPException:
            return False

    async def _show_sanction_dm_status(self, ctx: commands.Context):
        rows = await self.bot.db.fetchall(
            "SELECT action, message, enabled FROM sanction_dm_templates WHERE guild_id = ?",
            (ctx.guild.id,),
        )
        configured = {row["action"]: row for row in rows}
        lines = []
        for action, label in self.DM_ACTION_LABELS.items():
            row = configured.get(action)
            state = "par défaut" if row is None else ("personnalisé" if row["enabled"] else "désactivé")
            lines.append(f"**{label.capitalize()}** — {state}")
        e = embeds.neutral(
            "Messages privés de sanction",
            "\n".join(lines),
        )
        await panels.envoyer(ctx, panels.depuis_embed(e))

    @commands.group(name="sanctiondm", aliases=["dm-sanction"], invoke_without_command=True)
    @checks.is_owner_or_admin()
    async def sanctiondm(
        self,
        ctx: commands.Context,
        action: str | None = None,
        *,
        message: str | None = None,
    ):
        """Configurer le message privé envoyé lors d'une sanction."""
        if action is None:
            return await self._show_sanction_dm_status(ctx)
        normalised = self._normalise_dm_action(action)
        if normalised is None:
            return await self._reply(ctx, "Action inconnue : ban, tempban, kick, mute, warn, unban ou unmute.", ephemere=True)
        if not message:
            return await self._reply(ctx, f"Ajoutez le texte. Exemple : `+sanctiondm {normalised} Votre message`", ephemere=True)
        if len(message) > 1900:
            return await self._reply(ctx, "Le message doit contenir au maximum 1 900 caractères.", ephemere=True)
        await self.bot.db.execute(
            """
            INSERT INTO sanction_dm_templates (guild_id, action, message, enabled)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(guild_id, action)
            DO UPDATE SET message = excluded.message, enabled = 1
            """,
            (ctx.guild.id, normalised, message),
        )
        await self._reply(ctx, f"MP de **{self.DM_ACTION_LABELS[normalised]}** configuré. Aperçu :\n{message[:1000]}")

    @sanctiondm.command(name="off", aliases=["disable", "desactiver"])
    @checks.is_owner_or_admin()
    async def sanctiondm_off(self, ctx: commands.Context, action: str):
        """Désactiver le MP d'un type de sanction."""
        normalised = self._normalise_dm_action(action)
        if normalised is None:
            return await self._reply(ctx, "Action de sanction inconnue.", ephemere=True)
        await self.bot.db.execute(
            """
            INSERT INTO sanction_dm_templates (guild_id, action, message, enabled)
            VALUES (?, ?, '', 0)
            ON CONFLICT(guild_id, action)
            DO UPDATE SET enabled = 0
            """,
            (ctx.guild.id, normalised),
        )
        await self._reply(ctx, f"MP de **{self.DM_ACTION_LABELS[normalised]}** désactivé.")

    @sanctiondm.command(name="reset", aliases=["default", "defaut"])
    @checks.is_owner_or_admin()
    async def sanctiondm_reset(self, ctx: commands.Context, action: str):
        """Remettre le message par défaut d'un type de sanction."""
        normalised = self._normalise_dm_action(action)
        if normalised is None:
            return await self._reply(ctx, "Action de sanction inconnue.", ephemere=True)
        await self.bot.db.execute(
            "DELETE FROM sanction_dm_templates WHERE guild_id = ? AND action = ?",
            (ctx.guild.id, normalised),
        )
        await self._reply(ctx, f"MP de **{self.DM_ACTION_LABELS[normalised]}** : texte par défaut rétabli.")

    @sanctiondm.command(name="status", aliases=["liste", "list"])
    @checks.is_owner_or_admin()
    async def sanctiondm_status(self, ctx: commands.Context):
        """Afficher l'état des messages privés de sanction."""
        await self._show_sanction_dm_status(ctx)

    async def check_targetable(self, ctx: commands.Context, membre: discord.Member) -> bool:
        # Les propriétaires de SentriX ne sont jamais sanctionnés par lui
        # (venait de cogs/owner_sanction_immunity, réintégré le 24/11/2026).
        from utils.owner_access import is_bot_owner_id

        if is_bot_owner_id(getattr(membre, "id", None)):
            await panels.envoyer(ctx, panels.depuis_embed(
                embeds.error("Ce compte est protégé : SentriX ne peut pas le sanctionner.")
            ))
            return False
        err = checks.check_hierarchy(ctx.author, membre)
        if err:
            await self._reply(ctx, err, ephemere=True)
            return False
        err = checks.check_bot_hierarchy(ctx.guild, membre)
        if err:
            await self._reply(ctx, err, ephemere=True)
            return False
        return True

    # ---------------------------------------------------------------- BAN

    @commands.hybrid_command(name="ban", description="Bannir définitivement un membre du serveur.")
    @app_commands.describe(
        membre="Membre à bannir, ou identifiant d'un compte absent du serveur",
        raison="Raison du bannissement",
        envoyer_mp="True : envoyer le MP de sanction avant le ban ; False : aucun MP",
        supprimer_messages="Anciens messages à supprimer : conserver, 15 minutes, 1 heure ou 24 heures.",
    )
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("ban_members",), target="member_moderation")
    async def ban(
        # discord.User et non discord.Member : le sélecteur Discord accepte alors
        # aussi l'identifiant d'un compte absent. Un membre présent est retrouvé
        # juste en dessous et passe par la hiérarchie des rôles.
        self, ctx: commands.Context, membre: discord.User, *,
        raison: str = "Aucune raison fournie",
        envoyer_mp: bool = True,
        supprimer_messages: Literal["Conserver", "15 minutes", "1 heure", "24 heures"] = "Conserver",
    ):
        """Bannit avec le choix de suppression fourni dans les options de la commande.

        22/11/2026 : « fais qu'on puisse ban avec l'ID ». Un identifiant d'un
        compte ABSENT du serveur est accepté et suit le chemin de +hackban
        (_bannir_absent : compte réel vérifié, immunité, déjà banni…). Un membre
        présent passe toujours par la hiérarchie des rôles ci-dessous.
        """
        raison = clean_reason(raison)
        periods = {"Conserver": 0, "15 minutes": 900, "1 heure": 3600, "24 heures": 86400}
        if supprimer_messages not in periods:
            return await self._reply(
                ctx, "Choisissez Conserver, 15 minutes, 1 heure ou 24 heures.", ephemere=True,
            )
        # discord.User (et non Member) : le convertisseur n'a trouvé qu'un compte,
        # pas un membre du serveur.
        if isinstance(membre, discord.User) and not isinstance(membre, discord.Member):
            present = ctx.guild.get_member(membre.id)
            if present is None:
                return await self._bannir_absent(
                    ctx, membre, raison, delete_message_seconds=periods[supprimer_messages],
                )
            membre = present
        if not await self.check_targetable(ctx, membre):
            return
        await self._ack(ctx)
        result = await self._perform_ban(
            ctx, membre, raison, delete_message_seconds=periods[supprimer_messages], send_confirmation=True,
            envoyer_mp=envoyer_mp,
        )
        if result != "success":
            await self._reply(ctx, result, ephemere=True)

    async def _perform_ban(
        self, ctx: commands.Context, membre: discord.Member, raison: str, *,
        delete_message_seconds: int, send_confirmation: bool,
        envoyer_mp: bool = True,
    ) -> str:
        """Unique exécution métier ; le MP est facultatif et envoyé AVANT le ban."""
        if delete_message_seconds not in (0, 900, 3600, 86400):
            return "Période invalide : choisis aucune, 15 minutes, 1 heure ou 24 heures."
        if self._sanction_duplicate(ctx, "ban", membre.id):
            return "Cette sanction vient déjà d'être lancée sur ce membre."

        dm_text = None
        if envoyer_mp:
            template = await self._get_sanction_dm_template(ctx.guild.id, "ban")
        else:
            template = None
        if template is not None:
            dm_text = self._render_sanction_dm_text(
                template,
                target=membre,
                guild=ctx.guild,
                reason=raison,
                duration_seconds=None,
                actor=ctx.author,
                action_label=self.DM_ACTION_LABELS["ban"],
            )

        outcome = await moderation_service.ban(
            self.bot, guild=ctx.guild, actor=ctx.author, target=membre, reason=raison,
            dm_text=dm_text, delete_message_seconds=delete_message_seconds,
        )
        if not outcome.executed:
            return outcome.rejection_reason or "Ce membre ne peut pas être banni."

        labels = {
            0: "Aucun", 900: "15 dernières minutes",
            3600: "1 dernière heure", 86400: "24 dernières heures",
        }
        suffixes = {
            0: "",
            900: " Ses messages des 15 dernières minutes ont été supprimés.",
            3600: " Ses messages de la dernière heure ont été supprimés.",
            86400: " Ses messages des 24 dernières heures ont été supprimés.",
        }
        mp_label = (
            "Désactivé par le modérateur" if not envoyer_mp
            else "Désactivé dans /setup" if dm_text is None
            else "Envoyé" if getattr(outcome, "dm_sent", False)
            else "Non distribué (MP fermés ou indisponibles)"
        )
        message = f"{membre.mention} a été banni.{suffixes[delete_message_seconds]} MP : {mp_label}."
        try:
            await self.log_sanction(
                ctx, "ban", membre, raison, case_number=outcome.case_number,
                extra_fields={
                    "Messages supprimés": labels[delete_message_seconds],
                    "Message privé": mp_label,
                },
            )
        except Exception:
            logger.exception("Le ban a été exécuté mais son log a échoué.")
            message += " (Journalisation indisponible.)"

        if send_confirmation:
            await self._confirm_sanction(
                ctx, "ban", membre, raison, outcome.case_number,
                suffix=suffixes[delete_message_seconds],
            )
            return "success"
        return message

    @commands.hybrid_command(name="tempban", description="Bannir temporairement un membre (ex: 1h, 2j).", with_app_command=False)
    @app_commands.describe(membre="Le membre à bannir", duree="Durée (ex: 30m, 2h, 1j)", raison="La raison")
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("ban_members",), target="member_moderation")
    async def tempban(self, ctx: commands.Context, membre: discord.Member, duree: str, *, raison: str = "Aucune raison fournie"):
        """Core V2, Phase 2 (docs/core-v2-plan.md) : cinquième commande de
        sanction migrée — voir services/moderation.py::tempban(). Remplace au
        passage @checks.has_permission_or_modrole (autorisation locale,
        redondante avec utils/access_matrix.py) par @checks.action_validation,
        déjà en place sur ban/kick/mute/unmute — même famille de commandes,
        même garde-fou : le bot doit réellement posséder la permission
        Discord avant l'exécution."""
        raison = clean_reason(raison)
        if ctx.interaction is None:
            duree, raison = self._normalise_prefix_duration(duree, raison)
        if self._sanction_duplicate(ctx, "tempban", membre.id):
            return await self._reply(ctx, "Cette sanction vient déjà d'être lancée sur ce membre.", ephemere=True)
        await self._ack(ctx)
        existing = await self.bot.db.fetchone(
            "SELECT id FROM tempactions WHERE guild_id=? AND user_id=? AND action='ban' AND expires_at>? LIMIT 1",
            (ctx.guild.id, membre.id, now()),
        )
        if existing:
            return await self._reply(ctx, f"{membre.mention} a déjà un bannissement temporaire actif.", ephemere=True)

        template = await self._get_sanction_dm_template(ctx.guild.id, "tempban")

        def render_dm_text(seconds: int) -> str | None:
            if template is None:
                return None
            return self._render_sanction_dm_text(
                template,
                target=membre,
                guild=ctx.guild,
                reason=raison,
                duration_seconds=seconds,
                actor=ctx.author,
                action_label=self.DM_ACTION_LABELS["tempban"],
            )

        outcome = await moderation_service.tempban(
            self.bot, guild=ctx.guild, actor=ctx.author, target=membre, reason=raison,
            duree=duree, render_dm_text=render_dm_text,
        )
        if not outcome.executed:
            return await self._reply(ctx, outcome.rejection_reason, ephemere=True)

        journal = asyncio.create_task(self.log_sanction(
            ctx, "tempban", membre, raison,
            duration_seconds=outcome.duration_seconds, case_number=outcome.case_number,
        ))
        try:
            await self._confirm_sanction(
                ctx, "tempban", membre, raison, outcome.case_number,
                duration=helpers.format_duration(outcome.duration_seconds),
            )
        finally:
            # Log en fond (autre salon) ; toujours attendu : un log de
            # sanction perdu en silence est pire qu'un aller-retour.
            await journal

    @commands.hybrid_command(name="unban", description="Débannir un utilisateur via son identifiant Discord.")
    @app_commands.describe(user_id="L'identifiant Discord de l'utilisateur", raison="La raison")
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("ban_members",), target="external_user")
    async def unban(self, ctx: commands.Context, user_id: str, *, raison: str = "Aucune raison fournie"):
        """Core V2, Phase 2 (docs/core-v2-plan.md) : septième et dernière
        commande de sanction migrée — voir services/moderation.py::unban().
        Corrige le même trou que les six précédentes : record_sanction()
        n'était protégé par aucun try/except alors que le débannissement
        Discord avait déjà réellement réussi."""
        raison = clean_reason(raison)
        # Une mention collée (« <@123…> ») est acceptée autant que l'identifiant brut.
        brut = str(user_id).strip().removeprefix("<@").removeprefix("!").removesuffix(">")
        try:
            uid = int(brut)
        except ValueError:
            return await self._reply(ctx, "Identifiant Discord invalide : donnez l'identifiant (ou la mention) du compte banni.", ephemere=True)
        if self._sanction_duplicate(ctx, "unban", uid):
            return await self._reply(ctx, "Ce débannissement vient déjà d'être lancé.", ephemere=True)
        await self._ack(ctx)

        template = await self._get_sanction_dm_template(ctx.guild.id, "unban")

        def render_dm_text(user: discord.abc.User) -> str | None:
            if template is None:
                return None
            return self._render_sanction_dm_text(
                template, target=user, guild=ctx.guild, reason=raison,
                duration_seconds=None, actor=ctx.author, action_label=self.DM_ACTION_LABELS["unban"],
            )

        outcome = await moderation_service.unban(
            self.bot, guild=ctx.guild, actor=ctx.author, user_id=uid, reason=raison,
            fetch_user=self.bot.fetch_user, render_dm_text=render_dm_text,
        )
        if not outcome.executed:
            return await self._reply(ctx, outcome.rejection_reason, ephemere=True)

        journal = asyncio.create_task(self.log_sanction(ctx, "unban", outcome.resolved_target, raison, case_number=outcome.case_number))
        try:
            await self._confirm_sanction(
                ctx, "unban", outcome.resolved_target, raison, outcome.case_number,
            )
        finally:
            # Log en fond (autre salon) ; toujours attendu : un log de
            # sanction perdu en silence est pire qu'un aller-retour.
            await journal

    # ---------------------------------------------------------------- HACKBAN

    @commands.command(name="hackban", help="Bannir par identifiant quelqu'un qui n'est PAS sur le serveur (ex. un raideur connu).")
    # AUTORISATION -> utils/access_matrix.py (même décision que +ban : Bannir des membres).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("ban_members",), target="external_user")
    async def hackban(self, ctx: commands.Context, user_id: str, *, raison: str = "Aucune raison fournie"):
        """Bannissement préventif d'un compte absent du serveur.

        22/11/2026 : +ban <ID> fait désormais la même chose (_bannir_absent) ;
        +hackban reste pour qui en a l'habitude. Une faute de frappe ne bannit
        pas un inconnu : l'identifiant doit désigner un compte Discord réel, et
        la confirmation montre qui a été banni. Une personne PRÉSENTE est
        renvoyée vers +ban, où la hiérarchie s'applique.
        """
        raison = clean_reason(raison)
        digits = user_id.strip().removeprefix("<@").removeprefix("!").removesuffix(">")
        if not digits.isdigit() or not 15 <= len(digits) <= 22:
            return await self._reply(ctx, "Identifiant Discord invalide : donnez l'identifiant (17 à 20 chiffres) du compte.", ephemere=True)
        uid = int(digits)
        if uid == ctx.author.id:
            return await self._reply(ctx, "Vous ne pouvez pas vous bannir vous-même.", ephemere=True)
        if uid == getattr(self.bot.user, "id", None) or uid == ctx.guild.owner_id:
            return await self._reply(ctx, "Ce compte ne peut pas être banni.", ephemere=True)
        if ctx.guild.get_member(uid) is not None:
            return await self._reply(ctx, f"<@{uid}> est sur le serveur : utilisez `+ban`, qui vérifie la hiérarchie des rôles.", ephemere=True)
        try:
            user = await self.bot.fetch_user(uid)
        except discord.NotFound:
            return await self._reply(ctx, "Aucun compte Discord ne porte cet identifiant.", ephemere=True)
        await self._bannir_absent(ctx, user, raison)

    async def _bannir_absent(
        self, ctx: commands.Context, user: discord.abc.User, raison: str, *, delete_message_seconds: int = 0,
    ) -> None:
        """Bannissement d'un compte absent du serveur, par +ban <ID> ou +hackban <ID>.

        Le compte a été résolu par Discord (il existe réellement) : une faute de
        frappe donne « aucun compte » au lieu de bannir un inconnu, et la
        confirmation affiche son nom et son avatar.
        """
        uid = int(user.id)
        if uid == ctx.author.id:
            return await self._reply(ctx, "Vous ne pouvez pas vous bannir vous-même.", ephemere=True)
        if uid == getattr(self.bot.user, "id", None) or uid == ctx.guild.owner_id:
            return await self._reply(ctx, "Ce compte ne peut pas être banni.", ephemere=True)
        try:
            row = await self.bot.db.fetchone(
                "SELECT enabled FROM user_immunity_settings WHERE guild_id = ? AND user_id = ?", (ctx.guild.id, uid),
            )
        except Exception:
            row = None
        if row is not None and int(row["enabled"] or 0):
            return await self._reply(ctx, "Ce compte a activé son immunité SentriX.", ephemere=True)
        try:
            await ctx.guild.fetch_ban(user)
            return await self._reply(ctx, f"{user.mention} est déjà banni de ce serveur.", ephemere=True)
        except discord.NotFound:
            pass
        if self._sanction_duplicate(ctx, "ban", uid):
            return await self._reply(ctx, "Cette sanction vient déjà d'être lancée sur ce compte.", ephemere=True)
        await self._ack(ctx)
        log_service.mark_sanction(ctx.guild.id, uid, "ban")
        await ctx.guild.ban(
            user, reason=f"{ctx.author} : {raison} (hors serveur)", delete_message_seconds=delete_message_seconds,
        )
        case_number, _error = await moderation_service.persist_sanction(
            self.bot, guild_id=ctx.guild.id, target_id=uid, actor_id=ctx.author.id, action="ban", reason=raison,
        )
        journal = asyncio.create_task(self.log_sanction(ctx, "ban", user, raison, case_number=case_number))
        try:
            await self._confirm_sanction(
                ctx, "hackban", user, raison, case_number,
                suffix="Compte absent du serveur.",
            )
        finally:
            # Log en fond (autre salon) ; toujours attendu : un log de
            # sanction perdu en silence est pire qu'un aller-retour.
            await journal

    # ---------------------------------------------------------------- KICK

    @commands.hybrid_command(name="kick", description="Expulser un membre du serveur.")
    @app_commands.describe(membre="Membre du serveur à expulser (peu importe le salon)", raison="La raison de l'expulsion")
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("kick_members",), target="member_moderation")
    async def kick(self, ctx: commands.Context, membre: discord.Member, *, raison: str = "Aucune raison fournie"):
        """Core V2, Phase 2 (docs/core-v2-plan.md) : deuxième commande de
        sanction migrée vers services/moderation.py — voir le docstring de
        ban() ci-dessus pour le détail de la migration et du trou de
        persistance corrigé en l'extrayant."""
        raison = clean_reason(raison)
        if self._sanction_duplicate(ctx, "kick", membre.id):
            return await self._reply(ctx, "Cette sanction vient déjà d'être lancée sur ce membre.", ephemere=True)
        await self._ack(ctx)

        template = await self._get_sanction_dm_template(ctx.guild.id, "kick")
        dm_text = None
        if template is not None:
            dm_text = self._render_sanction_dm_text(
                template,
                target=membre,
                guild=ctx.guild,
                reason=raison,
                duration_seconds=None,
                actor=ctx.author,
                action_label=self.DM_ACTION_LABELS["kick"],
            )

        outcome = await moderation_service.kick(
            self.bot, guild=ctx.guild, actor=ctx.author, target=membre, reason=raison, dm_text=dm_text,
        )
        if not outcome.executed:
            return await self._reply(ctx, outcome.hierarchy_error, ephemere=True)

        journal = asyncio.create_task(self.log_sanction(ctx, "kick", membre, raison, case_number=outcome.case_number))
        try:
            await self._confirm_sanction(
                ctx, "kick", membre, raison, outcome.case_number,
            )
        finally:
            # Log en fond (autre salon) ; toujours attendu : un log de
            # sanction perdu en silence est pire qu'un aller-retour.
            await journal

    # ---------------------------------------------------------------- MUTE

    async def get_mute_role(self, guild: discord.Guild) -> discord.Role | None:
        conf = await self.bot.db.get_guild_config(guild.id)
        if conf and conf["mute_role"]:
            role = guild.get_role(conf["mute_role"])
            if role:
                return role
        return discord.utils.get(guild.roles, name="Muet")

    @commands.hybrid_command(name="mute", description="Rendre muet un membre (timeout Discord natif).")
    @app_commands.describe(
        membre="Membre du serveur à timeout (peu importe le salon)", duree="Durée (ex: 10m, 1h)", raison="La raison",
        notifier="Envoyer un message privé au membre ? (true/false)",
    )
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("moderate_members",), target="member_moderation")
    async def mute(
        self, ctx: commands.Context, membre: discord.Member, duree: str = "10m", *,
        raison: str = "Aucune raison fournie", notifier: bool = True,
    ):
        """Core V2, Phase 2 (docs/core-v2-plan.md) : troisième commande de
        sanction migrée. Forme différente de ban()/kick() (durée à valider, MP
        après l'exécution) — voir services/moderation.py::mute()."""
        if ctx.interaction is None:
            duree, raison = self._normalise_prefix_duration(duree, raison)
        raison = clean_reason(raison)
        if self._sanction_duplicate(ctx, "mute", membre.id):
            return await self._reply(ctx, "Cette sanction vient déjà d'être lancée sur ce membre.", ephemere=True)
        await self._ack(ctx)

        # 04/11/2026 : option « notifier » (comme /warn) : false = aucun MP.
        template = await self._get_sanction_dm_template(ctx.guild.id, "mute") if notifier else None

        def render_dm_text(seconds: int) -> str | None:
            if template is None:
                return None
            return self._render_sanction_dm_text(
                template,
                target=membre,
                guild=ctx.guild,
                reason=raison,
                duration_seconds=seconds,
                actor=ctx.author,
                action_label=self.DM_ACTION_LABELS["mute"],
            )

        outcome = await moderation_service.mute(
            self.bot, guild=ctx.guild, actor=ctx.author, target=membre, reason=raison,
            duree=duree, render_dm_text=render_dm_text,
        )
        if not outcome.executed:
            return await self._reply(ctx, outcome.rejection_reason, ephemere=True)

        # La fiche de log part vers le salon de logs, la confirmation vers le
        # salon courant : deux destinations sans lien, donc deux allers-retours
        # Discord qui n'ont aucune raison de s'attendre. Mesuré en production,
        # +mute tenait 2,35 s pour six appels HTTP enchaînés alors que tout le
        # calcul local coûte 12 ms : la latence, c'est la file d'attente. Les
        # lancer ensemble retire un aller-retour du temps que l'auteur subit,
        # sans rien changer à ce qui est envoyé ni à l'ordre perçu.
        journal = asyncio.create_task(self.log_sanction(
            ctx, "mute", membre, raison,
            duration_seconds=outcome.duration_seconds, case_number=outcome.case_number,
        ))
        try:
            await self._confirm_sanction(
                ctx, "mute", membre, raison, outcome.case_number,
                duration=helpers.format_duration(outcome.duration_seconds),
            )
        finally:
            # Toujours attendu : une tâche abandonnée avalerait son erreur, et
            # un log de sanction perdu en silence est exactement ce qu'il ne
            # faut pas.
            await journal

    @commands.hybrid_command(name="unmute", description="Retirer le mute (timeout) d'un membre.", with_app_command=False)
    @app_commands.describe(
        membre="Le membre à démuter", raison="La raison",
        notifier="Envoyer un message privé au membre ? (true/false)",
    )
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("moderate_members",), target="member_moderation")
    async def unmute(
        self, ctx: commands.Context, membre: discord.Member, *,
        raison: str = "Aucune raison fournie", notifier: bool = True,
    ):
        """Core V2, Phase 2 (docs/core-v2-plan.md) : quatrième commande de
        sanction migrée — voir services/moderation.py::unmute()."""
        raison = clean_reason(raison)
        if self._sanction_duplicate(ctx, "unmute", membre.id):
            return await self._reply(ctx, "Cette action vient déjà d'être lancée sur ce membre.", ephemere=True)
        await self._ack(ctx)

        template = await self._get_sanction_dm_template(ctx.guild.id, "unmute") if notifier else None
        dm_text = None
        if template is not None:
            dm_text = self._render_sanction_dm_text(
                template,
                target=membre,
                guild=ctx.guild,
                reason=raison,
                duration_seconds=None,
                actor=ctx.author,
                action_label=self.DM_ACTION_LABELS["unmute"],
            )

        outcome = await moderation_service.unmute(
            self.bot, guild=ctx.guild, actor=ctx.author, target=membre, reason=raison, dm_text=dm_text,
        )
        if not outcome.executed:
            return await self._reply(ctx, outcome.rejection_reason, ephemere=True)

        journal = asyncio.create_task(self.log_sanction(ctx, "unmute", membre, raison, case_number=outcome.case_number))
        try:
            await self._confirm_sanction(
                ctx, "unmute", membre, raison, outcome.case_number,
            )
        finally:
            # Log en fond (autre salon) ; toujours attendu : un log de
            # sanction perdu en silence est pire qu'un aller-retour.
            await journal

    # ---------------------------------------------------------------- WARN

    @commands.hybrid_command(name="warn", description="Avertir un membre (enregistré en base de données).")
    @app_commands.describe(
        membre="Membre à avertir", raison="Raison de l'avertissement",
        notifier="Envoyer un message privé au membre ? (true/false)",
    )
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("moderate_members",), target="member_moderation")
    async def warn(
        self, ctx: commands.Context, membre: discord.Member, *,
        raison: str = "Aucune raison fournie", notifier: bool = True,
    ):
        """Core V2, Phase 2 (docs/core-v2-plan.md) : sixième commande de
        sanction migrée — voir services/moderation.py::warn(). Forme la plus
        large de toutes les commandes migrées : au-delà du dossier de
        sanction habituel, corrige aussi le même trou de persistance sur le
        bannissement automatique par seuil d'avertissements (une sanction
        Discord distincte, déjà réellement exécutée avant son propre
        record_sanction() non protégé) et sur le comptage total (une lecture
        qui ne doit plus jamais faire passer un avertissement déjà enregistré
        pour un échec)."""
        raison = clean_reason(raison)
        if self._sanction_duplicate(ctx, "warn", membre.id):
            return await self._reply(ctx, "Cet avertissement vient déjà d'être lancé sur ce membre.", ephemere=True)
        await self._ack(ctx)

        template = await self._get_sanction_dm_template(ctx.guild.id, "warn") if notifier else None
        dm_text = None
        if template is not None:
            dm_text = self._render_sanction_dm_text(
                template, target=membre, guild=ctx.guild, reason=raison,
                duration_seconds=None, actor=ctx.author, action_label=self.DM_ACTION_LABELS["warn"],
            )

        conf = await self.bot.db.get_guild_config(ctx.guild.id)
        # Rôle automatique d'avertissement (/setwarnrole) : ajouté au membre à chaque
        # /warn, tant qu'il ne l'a pas déjà et que le bot a la permission de le faire.
        warn_role = ctx.guild.get_role(conf["warn_role"]) if conf and conf["warn_role"] else None
        # Bannissement automatique au bout de N avertissements (/setwarnbanthreshold,
        # 3 par défaut, 0 = désactivé). Pas de confirmation demandée : c'est le but de
        # ce seuil, agir automatiquement dès qu'il est atteint.
        threshold = conf["warn_ban_threshold"] if conf and conf["warn_ban_threshold"] else 0

        template_ban = await self._get_sanction_dm_template(ctx.guild.id, "ban")

        def render_ban_dm_text() -> str | None:
            if template_ban is None:
                return None
            return self._render_sanction_dm_text(
                template_ban, target=membre, guild=ctx.guild,
                reason=f"Seuil de {threshold} avertissements atteint",
                duration_seconds=None, actor=ctx.author, action_label=self.DM_ACTION_LABELS["ban"],
            )

        outcome = await moderation_service.warn(
            self.bot, guild=ctx.guild, actor=ctx.author, target=membre, reason=raison,
            dm_text=dm_text, warn_role=warn_role, ban_threshold=threshold,
            render_ban_dm_text=render_ban_dm_text if notifier else None,
        )
        if not outcome.executed:
            return await self._reply(ctx, outcome.hierarchy_error, ephemere=True)

        role_note = ""
        if warn_role is not None:
            if outcome.role_assigned:
                role_note = f"\nRôle {warn_role.mention} attribué automatiquement."
            elif outcome.role_error:
                role_note = f"\n⚠️ Impossible d'attribuer le rôle {warn_role.mention} (permissions/hiérarchie)."

        total_txt = (
            str(outcome.total_warnings) if outcome.total_warnings is not None
            else "inconnu (erreur de comptage)"
        )
        extra = {"📌 Détails": f"Total d'avertissements : {total_txt}{role_note}"}
        if not notifier:
            extra["Notification"] = "Aucun MP envoyé (option notifier : false)."
        journal = asyncio.create_task(self.log_sanction(ctx, "warn", membre, raison, extra_fields=extra, case_number=outcome.case_number))
        total_note = f" ({total_txt} au total)" if outcome.total_warnings is not None else ""
        try:
            await self._confirm_sanction(
                ctx, "warn", membre, raison, outcome.case_number,
                suffix=(
                    f"{total_txt} avertissement(s) au total." + role_note
                    + ("" if notifier else " Aucun message privé envoyé.")
                ),
            )
        finally:
            # Log en fond (autre salon) ; toujours attendu : un log de
            # sanction perdu en silence est pire qu'un aller-retour.
            await journal

        if not outcome.auto_ban_triggered:
            # 25/11/2026 : paliers (venaient de +sanctionpolicy, jamais chargé en
            # production depuis août) : mute 1 h ou expulsion au palier EXACT, pour
            # ne pas re-sanctionner à chaque avertissement suivant.
            if outcome.total_warnings is not None:
                await self._appliquer_palier(ctx, membre, int(outcome.total_warnings))
            return
        if outcome.auto_ban_hierarchy_error:
            return await self._reply(
                ctx,
                f"{membre.mention} a atteint {outcome.total_warnings} avertissements (seuil : {threshold}) "
                f"mais n'a pas pu être banni automatiquement : {outcome.auto_ban_hierarchy_error}",
            )
        if not outcome.auto_ban_executed:
            return await self._reply(ctx, f"Le bannissement automatique de {membre.mention} a échoué (permissions).")

        style = design_system.CATEGORY_STYLES["moderation"]
        titre_dossier = (
            f"Dossier #{outcome.auto_ban_case_number}" if outcome.auto_ban_case_number is not None
            else "Sanction (dossier non enregistré)"
        )
        ban_e = design_system.create_embed(
            title=f"{style['emoji']} {titre_dossier} — 🚨 Bannissement automatique (seuil d'avertissements)",
            colour=config.COLOR_ERROR,
            thumbnail=membre.display_avatar.url,
            footer="SentriX",
        )
        ban_e.add_field(name="👤 Membre", value=f"{membre.mention}\n`ID: {membre.id}`", inline=True)
        ban_e.add_field(name="🛡️ Modérateur", value=f"{self.bot.user.mention} (automatique)", inline=True)
        ban_e.add_field(name="📝 Raison", value=f"Seuil de {threshold} avertissements atteint", inline=False)
        ban_e.add_field(name="📌 Détails", value=f"Bannissement automatique — total d'avertissements : {outcome.total_warnings}", inline=False)
        await self.log_action(ctx.guild, ban_e)
        await self._confirm_sanction(
            ctx, "ban", membre, f"Seuil de {threshold} avertissements atteint",
            outcome.auto_ban_case_number,
            suffix="Bannissement automatique : seuil configuré atteint.",
        )

    @commands.hybrid_command(name="unwarn", description="Supprimer un avertissement précis via son identifiant.", with_app_command=False)
    @app_commands.describe(warn_id="L'identifiant de l'avertissement (voir /warnings)")
    @checks.has_permission_or_modrole("moderate_members")
    async def unwarn(self, ctx: commands.Context, warn_id: int):
        await self._ack(ctx)
        row = await self.bot.db.fetchone(
            "SELECT * FROM warnings WHERE id = ? AND guild_id = ?", (warn_id, ctx.guild.id)
        )
        if not row:
            return await self._reply(ctx, "Aucun avertissement trouvé avec cet identifiant.", ephemere=True)
        member = ctx.guild.get_member(int(row["user_id"]))
        if member is not None and not await self.check_targetable(ctx, member):
            return
        await self.bot.db.execute("DELETE FROM warnings WHERE id = ?", (warn_id,))
        note = await self._retirer_role_avertissement_si_plus_aucun(ctx.guild, member)
        await self._reply(ctx, f"Avertissement #{warn_id} supprimé.{note}")

    @commands.hybrid_command(name="warnings", description="Afficher les avertissements d'un membre.")
    @app_commands.describe(membre="Le membre à consulter")
    @checks.has_permission_or_modrole("moderate_members")
    async def warnings_cmd(self, ctx: commands.Context, membre: discord.Member):
        await self._ack(ctx)
        rows = await self.bot.db.fetchall(
            "SELECT * FROM warnings WHERE guild_id = ? AND user_id = ? ORDER BY timestamp DESC",
            (ctx.guild.id, membre.id),
        )
        if not rows:
            return await self._reply(ctx, f"{membre.mention} n'a aucun avertissement.", ephemere=True)
        e = embeds.neutral(f"⚠️ Avertissements de {membre.display_name}", f"Total : {len(rows)}")
        for row in rows[:15]:
            mod = ctx.guild.get_member(row["moderator_id"])
            e.add_field(
                name=f"#{row['id']} — <t:{row['timestamp']}:R>",
                value=f"Par {mod.mention if mod else 'Modérateur inconnu'}\n{row['reason']}",
                inline=False,
            )
        await panels.envoyer(ctx, panels.depuis_embed(e))

    @commands.hybrid_command(name="clearwarnings", description="Supprimer tous les avertissements d'un membre.", with_app_command=False)
    @app_commands.describe(membre="Le membre concerné")
    @checks.has_permission_or_modrole("moderate_members")
    async def clearwarnings(self, ctx: commands.Context, membre: discord.Member):
        await self._ack(ctx)
        if not await self.check_targetable(ctx, membre):
            return
        # Compté AVANT la suppression : après, l'information n'existe plus, et une
        # trace qui ne dit pas combien d'avertissements ont disparu ne sert à rien.
        try:
            ligne = await self.bot.db.fetchone(
                "SELECT COUNT(*) AS total FROM warnings WHERE guild_id = ? AND user_id = ?",
                (ctx.guild.id, membre.id),
            )
            efface = int((ligne["total"] if ligne else 0) or 0)
        except Exception:
            logger.exception("Comptage des avertissements impossible guild=%s target=%s.",
                             ctx.guild.id, membre.id)
            efface = -1
        await self.bot.db.execute(
            "DELETE FROM warnings WHERE guild_id = ? AND user_id = ?", (ctx.guild.id, membre.id)
        )
        note = await self._retirer_role_avertissement_si_plus_aucun(ctx.guild, membre)
        await self.log_simple(ctx, "warnings_cleared", "🧹 Avertissements effacés", {
            "👤 Membre": f"{membre.mention}\n`{membre.id}`",
            "🗑️ Effacés": "nombre indisponible" if efface < 0 else f"{efface} avertissement(s)",
        })
        await self._reply(ctx, f"Tous les avertissements de {membre.mention} ont été supprimés.{note}")

    async def _retirer_role_avertissement_si_plus_aucun(self, guild, member) -> str:
        """Plus aucun avertissement : le rôle d'avertissement donné par SentriX part
        aussi. Il restait pour toujours. Un rôle posé à la main n'est jamais touché."""
        if member is None:
            return ""
        from cogs import automatic_role_rules

        reste = await self.bot.db.fetchone(
            "SELECT COUNT(*) AS n FROM warnings WHERE guild_id = ? AND user_id = ?", (guild.id, member.id)
        )
        if reste and int(reste["n"] or 0) > 0:
            return ""
        etat = await automatic_role_rules.take_back(
            self.bot, member, automatic_role_rules.WARN_ACTION, reason="Avertissements effacés"
        )
        if etat == "retire":
            return " Le rôle d'avertissement a été retiré."
        if etat == "refuse":
            return " ⚠️ Le rôle d'avertissement n'a pas pu être retiré (hiérarchie ou permissions)."
        return ""

    async def _appliquer_palier(self, ctx: commands.Context, membre: discord.Member, total: int) -> None:
        paliers = await lire_paliers(self.bot, ctx.guild.id)
        if paliers["kick"] and total == paliers["kick"]:
            action, raison = "kick", f"Palier : {total} avertissements"
        elif paliers["mute"] and total == paliers["mute"]:
            action, raison = "mute", f"Palier : {total} avertissements"
        else:
            return
        if checks.check_bot_hierarchy(ctx.guild, membre):
            return await self._reply(ctx, f"Palier de {total} avertissements atteint, mais {membre.mention} est au-dessus de SentriX.")
        try:
            if action == "kick":
                await membre.kick(reason=raison)
            else:
                fin = discord.utils.utcnow() + timedelta(seconds=PALIER_MUTE_SECONDES)
                actuelle = getattr(membre, "timed_out_until", None)
                if isinstance(actuelle, datetime) and actuelle >= fin:
                    # Déjà exclu plus longtemps : le palier ne raccourcit jamais.
                    return await self._reply(ctx, f"Palier de {total} avertissements atteint : {membre.mention} est déjà exclu plus longtemps.")
                await membre.timeout(fin, reason=raison)
        except discord.HTTPException:
            return await self._reply(ctx, f"Palier de {total} avertissements atteint, mais Discord a refusé la sanction.")
        numero, _erreur = await moderation_service.persist_sanction(
            self.bot, guild_id=ctx.guild.id, target_id=membre.id, actor_id=self.bot.user.id,
            action=action, reason=raison, **({"duration_seconds": PALIER_MUTE_SECONDES} if action == "mute" else {}),
        )
        await self._confirm_sanction(
            ctx, action, membre, raison, numero,
            duration=helpers.format_duration(PALIER_MUTE_SECONDES) if action == "mute" else None,
        )

    # ---------------------------------------------------------------- DOSSIERS DE SANCTION

    async def annulation_du_dossier(self, guild_id: int, numero: int):
        """Lecture seule : table absente (aucune annulation encore) = None."""
        try:
            return await self.bot.db.fetchone(
                "SELECT undone_by, detail, undone_at FROM sanction_annulations WHERE guild_id=? AND case_number=?",
                (int(guild_id), int(numero)),
            )
        except Exception:  # noqa: BLE001 — table pas encore créée
            return None

    async def annuler_dossier(self, guild: discord.Guild, numero: int, acteur) -> tuple[bool, str]:
        """Annule une sanction réversible : ban levé, exclusion retirée, avertissement supprimé."""
        row = await self.bot.db.get_sanction_by_case(guild.id, numero)
        if not row:
            return False, f"Aucun dossier #{numero} sur ce serveur."
        if await self.annulation_du_dossier(guild.id, numero):
            return False, f"Le dossier #{numero} a déjà été annulé."
        action = str(row["action"] or "")
        if action not in SANCTIONS_ANNULABLES:
            return False, "Cette sanction ne s'annule pas automatiquement (une expulsion, par exemple)."
        # Lever un ban exige le droit de bannir, comme /unban : le bouton seul
        # (ouvert avec « Exclure temporairement ») ne suffit pas.
        droit = "ban_members" if action in {"ban", "tempban", "hackban"} else "moderate_members"
        if not getattr(getattr(acteur, "guild_permissions", None), droit, False):
            libelle = "Bannir des membres" if droit == "ban_members" else "Exclure temporairement des membres"
            return False, f"Il faut la permission « {libelle} » pour annuler cette sanction."
        user_id = int(row["user_id"])
        raison = f"Annulation du dossier #{numero} par {acteur}"
        # Mêmes contrôles de cible que /unwarn et /unmute : ni soi-même, ni un
        # membre de rang supérieur ou égal (revue Codex, PR #727).
        cible = guild.get_member(user_id)
        if cible is not None and action not in {"ban", "tempban", "hackban"}:
            erreur = checks.check_hierarchy(acteur, cible)
            if erreur:
                return False, erreur
        # Un ban ou une exclusion plus récent (autre dossier) a pu remplacer
        # celui-ci : l'annuler ici lèverait la sanction d'un autre dossier.
        if action != "warn":
            famille = "('ban','tempban','hackban')" if action != "mute" else "('mute')"
            plus_recent = await self.bot.db.fetchone(
                f"SELECT MAX(case_number) AS n FROM sanctions WHERE guild_id=? AND user_id=? AND action IN {famille}",
                (guild.id, user_id),
            )
            if plus_recent and int(plus_recent["n"] or 0) > int(numero):
                return False, (
                    f"Une sanction plus récente (dossier #{int(plus_recent['n'])}) a remplacé celle-ci : "
                    "annulez plutôt ce dossier."
                )
        try:
            if action in {"ban", "tempban", "hackban"}:
                try:
                    await guild.unban(discord.Object(id=user_id), reason=raison)
                except discord.NotFound:
                    return False, "Ce membre n'est plus banni."
                await self.bot.db.execute(
                    "DELETE FROM tempactions WHERE guild_id=? AND user_id=? AND action='ban'", (guild.id, user_id),
                )
                detail = "bannissement levé"
            elif action == "mute":
                membre = guild.get_member(user_id)
                if membre is None:
                    return False, "Le membre n'est plus sur le serveur : son exclusion ne peut pas être retirée."
                await membre.timeout(None, reason=raison)
                await moderation_service._apply_mute_role(self.bot, guild, membre, add=False, reason=raison)
                detail = "exclusion temporaire retirée"
            else:  # warn
                # Seul le lien exact dossier -> avertissement fait foi : deviner
                # par l'heure supprimerait un avertissement voisin.
                try:
                    lien = await self.bot.db.fetchone(
                        "SELECT warning_id FROM sanction_avertissements WHERE guild_id=? AND case_number=?",
                        (guild.id, int(numero)),
                    )
                except Exception:  # noqa: BLE001 — table absente : aucun lien encore
                    lien = None
                if not lien:
                    return False, "Ce dossier est antérieur à l'annulation : retirez l'avertissement avec /unwarn."
                avertissement = await self.bot.db.fetchone(
                    "SELECT id FROM warnings WHERE id=? AND guild_id=? AND user_id=?",
                    (int(lien["warning_id"]), guild.id, user_id),
                )
                if not avertissement:
                    return False, "L'avertissement d'origine est introuvable (déjà supprimé ?)."
                await self.bot.db.execute("DELETE FROM warnings WHERE id=?", (avertissement["id"],))
                detail = "avertissement supprimé"
                note = await self._retirer_role_avertissement_si_plus_aucun(guild, guild.get_member(user_id))
                if note:
                    detail += "." + note.rstrip(".")
        except discord.Forbidden:
            return False, "Discord refuse l'annulation : vérifiez les permissions et le rôle de SentriX."
        except discord.HTTPException:
            return False, "Discord a refusé l'annulation, réessayez dans un instant."
        await self.bot.db.execute(_SCHEMA_ANNULATIONS)
        await self.bot.db.execute(
            "INSERT INTO sanction_annulations (guild_id, case_number, undone_by, detail, undone_at) VALUES (?,?,?,?,?)",
            (guild.id, int(numero), int(getattr(acteur, "id", 0) or 0), detail, now()),
        )
        return True, f"Dossier #{numero} annulé : {detail}."

    @commands.hybrid_command(
        name="case",
        description="Ouvrir le centre des dossiers ou consulter une sanction par numéro.",
    )
    @app_commands.describe(numero="Numéro d'une sanction existante (facultatif)")
    @checks.has_permission_or_modrole("moderate_members")
    async def case(self, ctx: commands.Context, numero: int | None = None):
        # Sans numéro, /case devient la porte d'entrée premium des dossiers staff.
        # Avec un numéro, l'ancien comportement reste strictement compatible.
        if numero is None:
            suite = self.bot.get_cog("StaffSuite")
            if suite is None:
                return await self._reply(
                    ctx,
                    "Le centre des dossiers staff n'est pas disponible pour le moment.",
                    ephemere=True,
                )
            return await suite.open_case_center(ctx)

        await self._ack(ctx)
        row = await self.bot.db.get_sanction_by_case(ctx.guild.id, numero)
        if not row:
            # Le même numéro peut désigner un nouveau dossier staff SC-XXXX :
            # on le tente avant d'annoncer qu'il n'existe nulle part.
            suite = self.bot.get_cog("StaffSuite")
            if suite is not None and await suite.open_case_if_exists(ctx, numero):
                return
            return await self._reply(ctx, f"Aucun dossier #{numero} sur ce serveur.", ephemere=True)
        label = self.SANCTION_LABELS.get(row["action"], row["action"])
        kind = self.SANCTION_KIND.get(row["action"], "danger")
        colour = {"success": config.COLOR_SUCCESS, "warning": config.COLOR_WARNING, "danger": config.COLOR_ERROR}[kind]
        style = design_system.CATEGORY_STYLES["moderation"]
        e = design_system.create_embed(title=f"{style['emoji']} Dossier #{row['case_number']} — {label}", colour=colour, footer="SentriX")
        e.add_field(name="👤 Membre", value=f"<@{row['user_id']}>\n`ID: {row['user_id']}`", inline=True)
        e.add_field(name="🛡️ Modérateur", value=f"<@{row['moderator_id']}>\n`ID: {row['moderator_id']}`", inline=True)
        e.add_field(name="📅 Date", value=f"<t:{row['created_at']}:F>", inline=True)
        if row["duration_seconds"]:
            e.add_field(name="⏱️ Durée", value=helpers.format_duration(row["duration_seconds"]), inline=True)
        e.add_field(name="📝 Raison", value=row["reason"] or "Aucune raison fournie", inline=False)
        annulation = await self.annulation_du_dossier(ctx.guild.id, numero)
        if annulation:
            e.add_field(
                name="↩️ Annulé",
                value=f"Par <@{annulation['undone_by']}> <t:{int(annulation['undone_at'] or 0)}:R> — {annulation['detail']}",
                inline=False,
            )
        vue = None
        if not annulation and row["action"] in SANCTIONS_ANNULABLES:
            vue = AnnulerDossierView(self, ctx.guild.id, numero)
        panneau = panels.depuis_embed(e)
        if vue is not None:
            # La vue est relogée DANS le panneau (Components V2 refuse embed + vue).
            panneau = panels.avec_composants(panneau, vue)
        await panels.envoyer(ctx, panneau)

    @commands.hybrid_command(name="modhistory", description="Afficher l'historique complet des sanctions d'un membre (tous types confondus).", with_app_command=False)
    @app_commands.describe(membre="Le membre à consulter")
    @checks.has_permission_or_modrole("moderate_members")
    async def modhistory(self, ctx: commands.Context, membre: discord.Member):
        await self._ack(ctx)
        rows = await self.bot.db.get_sanction_history(ctx.guild.id, membre.id, limit=15)
        total = await self.bot.db.get_sanction_count(ctx.guild.id, membre.id)
        if not rows:
            return await self._reply(ctx, f"{membre.mention} n'a aucune sanction enregistrée sur ce serveur.", ephemere=True)
        style = design_system.CATEGORY_STYLES["moderation"]
        e = design_system.create_embed(
            title=f"{style['emoji']} Historique de sanctions — {membre.display_name}",
            description=f"**{total}** dossier(s) au total"
                        + (f" (les {len(rows)} plus récents affichés ci-dessous)" if total > len(rows) else ""),
            colour=style["colour"],
            thumbnail=membre.display_avatar.url,
            footer="SentriX",
        )
        for row in rows:
            label = self.SANCTION_LABELS.get(row["action"], row["action"])
            e.add_field(
                name=f"Dossier #{row['case_number']} — {label} — <t:{row['created_at']}:R>",
                value=f"Par <@{row['moderator_id']}> — {row['reason'] or 'Aucune raison fournie'}",
                inline=False,
            )
        await panels.envoyer(ctx, panels.depuis_embed(e))

    # ---------------------------------------------------------------- SALON

    @commands.hybrid_command(name="clear", description="Supprimer un nombre de messages dans le salon.")
    @app_commands.describe(
        nombre="Nombre de messages à supprimer (2 à 100)",
        filtre="« liens » : seulement les messages avec un lien ; « liens serveur » : dans tous les salons",
    )
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("manage_messages",), target="channel_target")
    async def clear(self, ctx: commands.Context, nombre: commands.Range[int, 2, 100], *, filtre: str = ""):
        """Implémentation UNIQUE de +clear / /clear.

        Historique : trois implémentations coexistaient (ce corps, cogs/help_clear_fix_v80
        et utils/sentrix_runtime._patch_clear, la dernière posée gagnant). Elles sont
        fusionnées ici : la réponse est une ligne de texte, l'utilisateur est servi
        AVANT le journal (transcription + aperçu, envoyés en tâche de fond), et les
        identifiants purgés sont marqués pour que le journal « Messages » ne reçoive
        pas N cartes individuelles avant le récapitulatif.
        """
        requested = max(2, min(int(nombre), 100))
        filtre_bas = str(filtre or "").casefold()
        retry_after = _claim_clear_cooldown(ctx.guild.id, ctx.author.id)
        if retry_after > 0:
            message = f"Réessaie dans {retry_after:.1f} s."
            if ctx.interaction is None:
                return await panels.texte_court(
                    ctx.channel,
                    message,
                    supprimer_apres=3,
                )
            return await panels.texte_court(ctx, message, ephemere=True)

        if "lien" in filtre_bas or "link" in filtre_bas:
            return await self._clear_liens(
                ctx, requested, serveur=any(m in filtre_bas for m in ("serveur", "serv", "partout", "server")),
            )

        is_prefix = ctx.interaction is None
        if ctx.channel.id in _CLEAR_EN_COURS:
            message = "Une suppression est déjà en cours dans ce salon."
            if is_prefix:
                return await panels.texte_court(ctx.channel, message, supprimer_apres=3)
            return await panels.texte_court(ctx, message, ephemere=True)
        # Réservé avant le premier await : deux +clear simultanés lisaient sinon le même
        # historique (revue Codex, 21/12/2026).
        salon = ctx.channel.id
        _CLEAR_EN_COURS[salon] = None
        try:
            await self._clear_salon(ctx, requested)
        finally:
            purge = _CLEAR_EN_COURS[salon]
            if purge is None or purge.done():
                del _CLEAR_EN_COURS[salon]
            else:
                purge.add_done_callback(lambda _t: _CLEAR_EN_COURS.pop(salon, None))

    async def _clear_salon(self, ctx: commands.Context, requested: int) -> None:
        is_prefix = ctx.interaction is None
        protected_ids: set[int] = set()
        # Chronométrage par étape : /clear prend 4 à 6 s en prod (mesuré du
        # 24 au 26/10) sans limitation de débit visible. Journalisé seulement
        # au-delà de 2 s, pour savoir QUELLE étape coûte avant de corriger.
        etapes: list[tuple[str, float]] = [("début", time.perf_counter())]
        if is_prefix:
            # Accusé de réception : l'indicateur « SentriX écrit… », demandé
            # sans l'attendre. L'ancien message « Suppression en cours… »
            # coûtait deux allers-retours sur le chemin critique (envoi, puis
            # modification) avant même la purge : +clear passe de 4 à 3 appels
            # enchaînés, mesuré avec 300 ms de latence simulée.
            tache = asyncio.create_task(self._typing_silencieux(ctx))
            _TACHES_TYPING.add(tache)
            tache.add_done_callback(_TACHES_TYPING.discard)

        if ctx.interaction is not None:
            # Les wrappers slash SentriX peuvent déjà avoir defer() avant d'entrer ici.
            # La réponse originale devient alors un vrai message Discord. Si on la laisse
            # dans l'historique à purger, /clear la supprime puis tente de l'éditer :
            # Discord répond 404 Unknown Message.
            # Une réponse différée en éphémère n'est jamais dans l'historique du
            # salon : la relire coûtait un aller-retour Discord pour rien (5 appels
            # enchaînés → 4). Seule une réponse déjà ouverte par un wrapper, dont
            # on ignore la visibilité, doit être protégée.
            if not ctx.interaction.response.is_done():
                await ctx.interaction.response.defer(ephemeral=True, thinking=True)
            else:
                try:
                    original = await ctx.interaction.original_response()
                    protected_ids.add(int(original.id))
                except (discord.NotFound, discord.HTTPException, discord.ClientException):
                    pass

        invocation = getattr(ctx, "message", None) if is_prefix else None
        invocation_id = getattr(invocation, "id", None)
        # 23/12/2026, « le giveaway se supprime tout seul » : un +clear dans le salon effaçait le
        # panneau, et le tirage continuait sans lui.
        giveaways: set[int] = set()
        cog_giveaway = self.bot.get_cog("GiveawayV2")
        if cog_giveaway is not None:
            try:
                giveaways = await cog_giveaway.messages_actifs(ctx.channel.id)
            except Exception:  # noqa: BLE001 — sans la liste, +clear reste utilisable
                logger.exception("Giveaways en cours illisibles salon=%s", ctx.channel.id)
        protected_ids |= giveaways
        gardes = 0
        # Les N messages demandés sont distincts du message +clear lui-même.
        # Cette commande doit toujours être supprimée, même si elle n'apparaît
        # plus dans la fenêtre d'historique à cause de nouveaux messages.
        candidates: list[discord.Message] = []
        async for message in ctx.channel.history(limit=requested + len(protected_ids) + (1 if is_prefix else 0)):
            gardes += message.id in giveaways
            if message.id in protected_ids or message.id == invocation_id:
                continue
            candidates.append(message)
            if len(candidates) >= requested:
                break
        if invocation is not None and invocation_id not in protected_ids:
            candidates.append(invocation)
        etapes.append(("historique", time.perf_counter()))

        log_service.mark_purged(int(message.id) for message in candidates)

        try:
            purge = asyncio.create_task(self._purge_messages(ctx, candidates))
            _TACHES_TYPING.add(purge)
            purge.add_done_callback(_TACHES_TYPING.discard)
            _CLEAR_EN_COURS[ctx.channel.id] = purge
            finie, _ = await asyncio.wait({purge}, timeout=_CLEAR_ATTENTE_SECONDES)
            deleted = purge.result() if finie else candidates
        except discord.Forbidden:
            message = (
                "Permission manquante : `Gérer les messages` "
                "ou `Voir l'historique`."
            )
            if is_prefix:
                return await ctx.channel.send(message, delete_after=8)
            try:
                return await ctx.interaction.edit_original_response(content=message)
            except (discord.NotFound, discord.HTTPException):
                return await ctx.interaction.followup.send(message, ephemeral=True)
        except discord.HTTPException:
            message = "Une erreur est survenue, merci de réessayer."
            if is_prefix:
                return await ctx.channel.send(message, delete_after=5)
            try:
                return await ctx.interaction.edit_original_response(content=message)
            except (discord.NotFound, discord.HTTPException):
                return await ctx.interaction.followup.send(message, ephemeral=True)

        etapes.append(("suppression", time.perf_counter()))
        messages = [
            message for message in deleted
            if invocation_id is None or int(message.id) != int(invocation_id)
        ]

        texte = f"{len(messages)} message(s) supprimé(s)."
        if not finie:
            texte = f"Suppression de {len(messages)} message(s) en cours."
        if gardes:
            texte += " Le giveaway en cours est conservé." if gardes == 1 else f" {gardes} giveaways en cours sont conservés."
        if is_prefix:
            # Réponse courte, sans embed ni bloc visuel. Elle disparaît
            # rapidement (delete_after : programmé côté client, pas d'appel).
            await panels.texte_court(ctx.channel, texte, supprimer_apres=4)
        else:
            # texte_court sait utiliser la réponse différée de /clear et garde la
            # confirmation éphémère, sans dépendre directement de response.send_message.
            await panels.texte_court(ctx, texte, ephemere=True)
        etapes.append(("réponse", time.perf_counter()))
        total = etapes[-1][1] - etapes[0][1]
        if total > 2.0:
            logger.info(
                "Clear lent guild=%s : %.2fs (%s), %s message(s) dont %s supprimé(s) un par un",
                getattr(ctx.guild, "id", "?"), total,
                ", ".join(
                    f"{nom}={(t - etapes[i][1]) * 1000:.0f}ms"
                    for i, (nom, t) in enumerate(etapes[1:])
                ),
                len(messages),
                getattr(ctx, "_sentrix_purge_unitaire", "?"),
            )

        suite = asyncio.create_task(self._terminer_clear(ctx, purge, messages, requested))
        _TACHES_TYPING.add(suite)
        suite.add_done_callback(_TACHES_TYPING.discard)

    async def _terminer_clear(self, ctx: commands.Context, purge: asyncio.Task, messages: list, requested: int) -> None:
        """Attend la fin de la purge, puis journalise. Un échec tardif est dit au modérateur."""
        try:
            await purge
        except Exception:
            logger.warning("Purge inachevée guild=%s", getattr(ctx.guild, "id", "?"), exc_info=True)
            try:
                texte = "Certains messages n'ont pas pu être supprimés."
                if ctx.interaction is None:
                    await panels.texte_court(ctx.channel, texte, supprimer_apres=8)
                else:
                    await ctx.interaction.followup.send(texte, ephemeral=True)
            except discord.HTTPException:
                logger.debug("Échec de purge non affiché.", exc_info=True)
            return
        await self._log_clear_safely(ctx, messages, requested)

    @staticmethod
    async def _purge_messages(ctx: commands.Context, candidates: list) -> list:
        """Supprime uniquement les messages déjà sélectionnés.

        Ne relit jamais l'historique : la réponse slash protégée ne peut donc pas
        réentrer dans la purge pendant un fallback.
        """
        if not candidates:
            return []

        limite_groupee = discord.utils.utcnow() - timedelta(days=14)
        recent = [message for message in candidates if message.created_at > limite_groupee]
        old = [message for message in candidates if message.created_at <= limite_groupee]
        individuels: list = list(old)

        for start in range(0, len(recent), 100):
            batch = recent[start:start + 100]
            if not batch:
                continue
            if len(batch) == 1:
                individuels.extend(batch)
                continue
            try:
                await ctx.channel.delete_messages(batch)
            except discord.Forbidden:
                raise
            except (discord.HTTPException, discord.ClientException) as exc:
                # Repli message par message, mais toujours sur la sélection initiale.
                logger.info("Suppression groupée refusée (%s) : repli un par un sur %s messages.", exc, len(batch))
                individuels.extend(batch)

        # Suppressions unitaires (plus de 14 jours, repli) en parallèle :
        # enchaînées, elles coûtaient un aller-retour chacune (11 messages en
        # 3,4 s en prod le 26/10). discord.py respecte seul la limite de débit
        # de la route ; le sémaphore évite juste de tout empiler d'un coup.
        if individuels:
            verrou = asyncio.Semaphore(5)

            async def supprimer(message) -> None:
                async with verrou:
                    try:
                        await message.delete()
                    except discord.NotFound:
                        pass

            resultats = await asyncio.gather(
                *(supprimer(message) for message in individuels), return_exceptions=True
            )
            for resultat in resultats:
                if isinstance(resultat, discord.Forbidden):
                    raise resultat
            for resultat in resultats:
                if isinstance(resultat, BaseException):
                    raise resultat
        try:
            ctx._sentrix_purge_unitaire = len(individuels)
        except Exception:
            pass

        return candidates

    async def _clear_liens(self, ctx: commands.Context, requested: int, *, serveur: bool) -> None:
        """27/11/2026 : « supprime les liens qui sont dans ce serveur ».

        Parmi les ``requested`` derniers messages du salon (ou de CHAQUE salon où
        SentriX peut gérer les messages, avec « serveur »), seuls ceux qui
        contiennent un lien sont supprimés. Les messages épinglés sont gardés.
        """
        from types import SimpleNamespace

        from cogs.automod import LINK_RE

        if ctx.interaction is not None and not ctx.interaction.response.is_done():
            await ctx.interaction.response.defer(ephemeral=True, thinking=True)
        invocation_id = getattr(getattr(ctx, "message", None), "id", None) if ctx.interaction is None else None
        moi = ctx.guild.me
        salons = [ctx.channel]
        if serveur:
            salons = [
                salon for salon in ctx.guild.text_channels
                if moi is not None and salon.permissions_for(moi).manage_messages
                and salon.permissions_for(moi).read_message_history
            ]
        total, touches = 0, 0
        for salon in salons:
            cibles = []
            # Revue Codex (PR #735) : le message de la commande ne prend pas une
            # place des « n derniers » (comme pour un +clear ordinaire).
            limite = requested + (1 if invocation_id is not None and salon.id == ctx.channel.id else 0)
            examines = 0
            try:
                async for message in salon.history(limit=limite):
                    if message.id == invocation_id:
                        continue
                    # Revue Codex (PR #735) : jamais plus de « n » messages examinés,
                    # même si la commande n'est plus dans la fenêtre (messages
                    # arrivés entre-temps, confirmation de l'IA).
                    if examines >= requested:
                        break
                    examines += 1
                    if message.pinned:
                        continue
                    if LINK_RE.search(str(message.content or "")):
                        cibles.append(message)
            except (discord.Forbidden, discord.HTTPException):
                continue
            if not cibles:
                continue
            log_service.mark_purged(int(m.id) for m in cibles)
            try:
                supprimes = await self._purge_messages(SimpleNamespace(channel=salon), cibles)
            except (discord.Forbidden, discord.HTTPException):
                continue
            total += len(supprimes)
            touches += 1
        if invocation_id is not None:
            try:
                await ctx.message.delete()
            except (discord.HTTPException, AttributeError):
                pass
        texte = (
            f"{total} message(s) avec un lien supprimé(s)"
            + (f" dans {touches} salon(s)." if serveur else ".")
            if total else "Aucun message avec un lien parmi les derniers messages."
        )
        try:
            await journaliser(self.bot, ctx, "moderation", "🔗 Liens supprimés", {
                "🧹 Messages": str(total),
                "📍 Portée": f"tout le serveur ({touches} salon(s))" if serveur else f"<#{ctx.channel.id}>",
                "🔎 Examinés": f"{requested} derniers messages par salon",
            })
        except Exception:  # noqa: BLE001 — le journal ne bloque pas la réponse
            logger.debug("Journal des liens supprimés indisponible.", exc_info=True)
        if ctx.interaction is None:
            await panels.texte_court(ctx.channel, texte, supprimer_apres=6)
        else:
            await panels.texte_court(ctx, texte, ephemere=True)

    async def _log_clear_safely(self, ctx: commands.Context, messages: list, requested: int) -> None:
        """Journal de purge hors du chemin critique : un échec ici ne casse pas la commande."""
        try:
            await self._send_clear_log(ctx, messages, requested=requested)
        except Exception:
            logger.exception(
                "Journal de purge impossible guild=%s salon=%s",
                getattr(ctx.guild, "id", None), getattr(ctx.channel, "id", None),
            )

    _MASS_MENTION_RE = re.compile(r"@(everyone|here)\b", re.IGNORECASE)

    @classmethod
    def _neutralize_mentions(cls, value: object) -> str:
        """Garde le texte lisible sans transformer @everyone/@here en mention Discord."""
        return cls._MASS_MENTION_RE.sub(lambda m: "@\u200b" + m.group(1), str(value or ""))

    @classmethod
    def _clear_preview(cls, messages: list, limit: int = 10) -> str:
        rows: list[str] = []
        budget = 1000
        for index, message in enumerate(messages[:limit], start=1):
            author = cls._neutralize_mentions(getattr(message.author, "display_name", str(message.author)))
            content = cls._neutralize_mentions(message.content or "[message sans texte]")
            content = discord.utils.escape_markdown(content).replace("\n", " ").strip()
            if len(content) > 120:
                content = content[:119].rstrip() + "…"
            timestamp = getattr(message, "created_at", None)
            when = f" · <t:{int(timestamp.timestamp())}:t>" if timestamp is not None else ""
            attachments = len(getattr(message, "attachments", ()) or ())
            attached = f" · {attachments} pièce(s) jointe(s)" if attachments else ""
            row = (
                f"╭ **#{index} · {author}**{when}\n"
                f"│ {content}\n"
                f"╰ `ID {message.id}`{attached}"
            )
            if len("\n\n".join([*rows, row])) > budget:
                break
            rows.append(row)
        return "\n\n".join(rows) if rows else "Aucun contenu texte disponible."

    @staticmethod
    def _clear_transcript(ctx: commands.Context, messages: list, requested: int) -> bytes:
        lines = [
            "SentriX — transcription de clear",
            f"Serveur: {ctx.guild.name} ({ctx.guild.id})",
            f"Salon: #{ctx.channel.name} ({ctx.channel.id})",
            f"Modérateur: {ctx.author} ({ctx.author.id})",
            f"Demandé: {requested}",
            f"Supprimé: {len(messages)}",
            "",
        ]
        for index, message in enumerate(sorted(messages, key=lambda m: m.created_at), start=1):
            lines.append(
                f"[{index}] {message.created_at.isoformat()} | {message.author} ({message.author.id}) | "
                f"message={message.id}"
            )
            lines.append(message.content or "[message sans texte]")
            if message.attachments:
                lines.append("Pièces jointes: " + " | ".join(attachment.url for attachment in message.attachments))
            lines.append("")
        return "\n".join(lines).encode("utf-8", errors="replace")

    async def _send_clear_log(self, ctx: commands.Context, messages: list, *, requested: int) -> None:
        if ctx.guild is None:
            return
        command_name = "/clear" if ctx.interaction is not None else "+clear"
        panel = embeds.canonical_log_embed(
            "Messages supprimés",
            fields=(
                ("Messages supprimés", str(len(messages)), True),
                ("Salon", f"<#{ctx.channel.id}>", True),
                ("Modérateur", f"<@{ctx.author.id}>", True),
                ("Commande", f"`{command_name} {requested}`", True),
                ("Aperçu", self._clear_preview(messages), False),
                (
                    "Transcription",
                    "Le fichier joint contient la totalité des messages supprimés, leurs auteurs, IDs et pièces jointes.",
                    False,
                ),
            ),
        )
        file: discord.File | None = None
        setting = await log_service.get_log_setting(self.bot, ctx.guild.id, "messages")
        if setting.get("enabled"):
            ok, _reason = log_service.validate_channel(ctx.guild, setting.get("channel_id"), needs_file=True)
            if ok:
                file = discord.File(
                    io.BytesIO(self._clear_transcript(ctx, messages, requested)),
                    filename=f"sentrix-clear-{ctx.channel.id}-{int(time.time())}.txt",
                )
        event_key = log_service.make_event_key(
            ctx.guild.id,
            "message_bulk",
            executor_id=ctx.author.id,
            discriminator=f"clear:{requested}:{time.time_ns()}",
        )
        await log_service.send_log(
            self.bot,
            ctx.guild,
            "message_bulk",
            panel,
            file=file,
            event_key=event_key,
        )

    @commands.hybrid_command(name="slowmode", description="Définir le mode lent du salon (durée libre : 5s, 1m, 10m, 1h...).", with_app_command=False)
    @app_commands.describe(duree="Ex: 5s, 30s, 1m, 10m, 1h — ou 0 / off pour désactiver (maximum 6 heures)")
    @checks.has_permission_or_modrole("manage_channels")
    async def slowmode(self, ctx: commands.Context, duree: str):
        await self._ack(ctx)
        raw = duree.strip().lower()
        if raw in ("0", "off", "desactive", "désactive", "désactivé", "aucun", "none", "stop"):
            secondes = 0
        elif raw.isdigit():
            # Rétrocompatibilité : un nombre seul (ex: "300") reste interprété comme des secondes,
            # comme avant ce changement.
            secondes = int(raw)
        else:
            secondes = helpers.parse_duration(raw)
            if secondes is None:
                return await self._reply(ctx, "Durée invalide. Exemples : `5s`, `30s`, `1m`, `10m`, `1h`, ou `0` / `off` pour désactiver.", ephemere=True)
        secondes = max(0, min(21600, secondes))
        ancien = int(getattr(ctx.channel, "slowmode_delay", 0) or 0)
        await ctx.channel.edit(slowmode_delay=secondes)
        await self.log_simple(ctx, "channel_slowmode", "🐢 Mode lent modifié", {
            "📍 Salon": f"{ctx.channel.mention}\n`{ctx.channel.id}`",
            "↩️ Avant": "désactivé" if ancien == 0 else helpers.format_duration(ancien),
            "➡️ Après": "désactivé" if secondes == 0 else helpers.format_duration(secondes),
        })
        if secondes == 0:
            await self._reply(ctx, f"Mode lent désactivé dans {ctx.channel.mention}.")
        else:
            await self._reply(ctx, f"Mode lent : {helpers.format_duration(secondes)} entre deux messages dans {ctx.channel.mention}.")

    @commands.hybrid_command(name="lock", description="Verrouiller le salon : seul le staff peut écrire.", with_app_command=False)
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("manage_channels",), target="channel_target")
    async def lock(self, ctx: commands.Context, *, raison: str = "Aucune raison fournie"):
        await self._ack(ctx)
        error = checks.check_channel_target(ctx.author, ctx.channel)
        if error:
            return await self._reply(ctx, error, ephemere=True)
        if not await self._changer_acces(ctx, "send_messages", ouvrir=False, raison=raison):
            return
        await self.log_simple(ctx, "channel_lock", "🔒 Salon verrouillé", {
            "📍 Salon": f"{ctx.channel.mention}\n`{ctx.channel.id}`",
            "📝 Raison": raison,
        })
        await self._reply(ctx, f"{ctx.channel.mention} est verrouillé. Raison : {raison}")

    @commands.hybrid_command(name="unlock", description="Déverrouiller le salon.", with_app_command=False)
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("manage_channels",), target="channel_target")
    async def unlock(self, ctx: commands.Context):
        await self._ack(ctx)
        error = checks.check_channel_target(ctx.author, ctx.channel)
        if error:
            return await self._reply(ctx, error, ephemere=True)
        if not await self._changer_acces(ctx, "send_messages", ouvrir=True):
            return
        await self.log_simple(ctx, "channel_unlock", "🔓 Salon déverrouillé", {
            "📍 Salon": f"{ctx.channel.mention}\n`{ctx.channel.id}`",
        })
        await self._reply(ctx, f"{ctx.channel.mention} est déverrouillé.")

    @commands.hybrid_command(name="hide", description="Cacher le salon à tous, sauf au staff.", with_app_command=False)
    @checks.has_permission_or_modrole("manage_channels")
    async def hide(self, ctx: commands.Context):
        await self._ack(ctx)
        if await self._changer_acces(ctx, "view_channel", ouvrir=False):
            await self._reply(ctx, f"{ctx.channel.mention} est maintenant caché aux membres.")

    @commands.hybrid_command(name="show", aliases=["unhide"], description="Rendre le salon à nouveau visible.", with_app_command=False)
    @checks.has_permission_or_modrole("manage_channels")
    async def show(self, ctx: commands.Context):
        await self._ack(ctx)
        if await self._changer_acces(ctx, "view_channel", ouvrir=True):
            await self._reply(ctx, f"{ctx.channel.mention} est à nouveau visible.")

    # Code d'erreur Discord renvoyé quand on tente de cacher un salon déclaré dans
    # l'onboarding communautaire (« Onboarding channels must be readable by everyone »).
    _ONBOARDING_CHANNEL_ERROR = 350003

    async def _changer_acces(self, ctx: commands.Context, droit: str, *, ouvrir: bool, raison: str = "") -> bool:
        """Ferme ou rouvre le salon à tous ; retourne False (après une phrase
        courte) quand Discord refuse — ce n'est pas une erreur technique."""
        motif = f"{ctx.author} : {raison or ctx.command.name}"[:512]
        try:
            if ouvrir:
                refusees = await fermeture_salon.rouvrir(self.bot, ctx.channel, droit, motif)
            else:
                refusees = await fermeture_salon.fermer(self.bot, ctx.channel, ctx.author, droit, motif)
        except discord.Forbidden:
            await self._reply(ctx, "Il manque à SentriX la permission **Gérer les salons** ou **Gérer les rôles** ici.", ephemere=True)
            return False
        except discord.HTTPException as exc:
            if getattr(exc, "code", None) == self._ONBOARDING_CHANNEL_ERROR:
                await self._reply(
                    ctx,
                    f"{ctx.channel.mention} fait partie de l'onboarding du serveur : Discord impose qu'il reste visible par tous. "
                    "Retirez-le de l'onboarding (Paramètres du serveur › Onboarding) pour pouvoir le cacher.",
                    ephemere=True,
                )
                return False
            raise
        if refusees:
            noms = ", ".join(getattr(c, "name", str(c.id)) for c in refusees[:10])
            await self._reply(ctx, f"Discord a refusé la modification pour : {noms}.", ephemere=True)
            return False
        return True

    # ---------------------------------------------------------------- DIVERS

    # `nickname` fait partie des commandes directes normales du catalogue, mais était
    # la seule sans version slash : with_app_command=False la privait de /nickname
    # depuis le premier commit, alors que sa signature et son @app_commands.describe
    # étaient déjà prêts pour Discord.
    @commands.hybrid_command(name="nickname", description="Changer le pseudo d'un membre.")
    @app_commands.describe(membre="Le membre concerné", pseudo="Le nouveau pseudo")
    # AUTORISATION -> utils/access_matrix.py (matrice unique).
    # VALIDATION METIER -> le bot doit réellement posséder la permission Discord.
    @checks.action_validation(bot_permissions=("manage_nicknames",), target="member_moderation")
    async def nickname(self, ctx: commands.Context, membre: discord.Member, *, pseudo: str):
        await self._ack(ctx)
        if not await self.check_targetable(ctx, membre):
            return
        # Pas de carte ici : Discord renvoie la mise à jour du membre, que
        # cogs/logs.py journalise déjà (avant / après, modérateur lu dans le
        # journal d'audit). Une carte de plus en faisait deux (mesuré le 08/10/2026).
        noter_acteur(self.bot, ctx.guild.id, membre.id, "member_update", ctx.author.id)
        await membre.edit(nick=pseudo[:32], reason=f"Pseudo modifié par {ctx.author}")
        await self._reply(ctx, f"Le pseudo de {membre.mention} est maintenant **{pseudo[:32]}**.")

    @commands.hybrid_command(name="move", description="Déplacer un membre vers un autre salon vocal.", with_app_command=False)
    @app_commands.describe(membre="Le membre à déplacer", salon="Le salon vocal de destination")
    @checks.has_permission_or_modrole("move_members")
    async def move(self, ctx: commands.Context, membre: discord.Member, salon: discord.VoiceChannel):
        await self._ack(ctx)
        if not await self.check_targetable(ctx, membre):
            return
        if not membre.voice:
            return await self._reply(ctx, "Ce membre n'est pas en vocal.", ephemere=True)
        await membre.move_to(salon)
        await self._reply(ctx, f"{membre.mention} a été déplacé vers **{salon.name}**.")

    @commands.hybrid_command(name="disconnect", description="Déconnecter un membre du vocal.", with_app_command=False)
    @app_commands.describe(membre="Le membre à déconnecter")
    @checks.has_permission_or_modrole("move_members")
    async def disconnect(self, ctx: commands.Context, membre: discord.Member):
        await self._ack(ctx)
        if not await self.check_targetable(ctx, membre):
            return
        if not membre.voice:
            return await self._reply(ctx, "Ce membre n'est pas en vocal.", ephemere=True)
        await membre.move_to(None)
        await self._reply(ctx, f"{membre.mention} a été déconnecté du vocal.")


async def setup(bot: commands.Bot):
    # 25/11/2026 (alerte « Base de données lente : execute 1732 ms » juste après
    # le déploiement) : ces tables étaient créées au premier usage, pendant un
    # +warn. Sur PostgreSQL une création de table recharge le catalogue sous le
    # verrou d'écriture (jusqu'à ~1,5 s). Créées ici, au chargement : les
    # CREATE … IF NOT EXISTS rejoués ensuite sont gratuits (déjà connus).
    from services.moderation import SCHEMA_LIENS_AVERTISSEMENT

    for schema in (_SCHEMA_PALIERS, _SCHEMA_ANNULATIONS, SCHEMA_LIENS_AVERTISSEMENT):
        try:
            await bot.db.execute(schema)
        except Exception:  # noqa: BLE001 — créée au premier usage, comme avant
            logger.warning("Table de modération non créée au démarrage.", exc_info=True)
    await bot.add_cog(Moderation(bot))
