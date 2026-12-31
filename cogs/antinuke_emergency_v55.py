"""Anti-nuke V55: attribution fiable, confinement immédiat et restauration complète.

Objectifs :
- retrouver l'auteur réel d'une rafale via les logs d'audit, même si Discord les publie
  avec un léger retard ;
- bannir/neutraliser l'auteur AVANT de commencer la restauration ;
- mémoriser les dégâts au fil des événements Discord ;
- restaurer rôles, catégories, salons, permissions et victimes bannies sur plusieurs
  passes afin de récupérer aussi les événements arrivés en retard.

Cette couche ne change pas le seuil anti-nuke historique d'AutoMod : elle rend son
attribution et son rollback beaucoup plus robustes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict
from datetime import datetime, timezone
from types import MethodType
from typing import Any

import discord
from discord.ext import commands

from utils import audit_entries
from utils.sliding_window import FenetreGlissante
from utils import coffre_messages, empreinte_serveur, fermeture_salon, sentrix_trace
from utils import embeds

logger = logging.getLogger("bot.security.antinuke-v55")

_COG_NAME = "AntiNukeEmergencyV55"
_TABLE = "antinuke_v55_damage"

# Un serveur Discord peut avoir plusieurs centaines de salons. 80 lignes, comme dans
# l'ancien rollback, tronquait une vraie destruction massive.
DAMAGE_WINDOW_SECONDS = 180
MAX_DAMAGE_ROWS = 1500
# Une restauration différée attend l'auteur jusqu'à 1 h (DEFERRAL_MAX_SECONDS) :
# ses dégâts non traités doivent survivre jusque-là (Codex, PR 753).
DEFERRAL_MAX_SECONDS = 3600
# Durée pendant laquelle un incident garde ses correspondances d'objets recréés.
_CARTE_INCIDENT_S = 600
PURGE_AFTER_SECONDS = DEFERRAL_MAX_SECONDS + DAMAGE_WINDOW_SECONDS + 120

# Les Audit Logs Discord ne sont pas toujours visibles au même instant que l'événement.
AUDIT_LOOKBACK_SECONDS = 90
AUDIT_SCAN_LIMIT = 100
AUDIT_CACHE_TTL = 18.0
AUDIT_RETRY_DELAYS = (0.0, 0.18, 0.45, 0.85, 1.35)
#: Une lecture d'audit plus récente que ça sert à tous les appelants (le cache est rempli).
AUDIT_LECTURE_PARTAGEE_S = 0.15

# Après le ban, plusieurs passes récupèrent les listeners/audits encore en vol.
RESTORE_DRAIN_DELAYS = (0.45, 0.90, 1.60, 2.40)
PUNISH_COOLDOWN_SECONDS = 20.0
#: Salons créés par un même auteur : 4 en 3 s = nuke (07/12/2026). Un humain ou un bot
#: de tickets n'en crée pas autant aussi vite.
RAFALE_CREATIONS = 4
RAFALE_CREATIONS_S = 3.0
SUPPRESSIONS_PARALLELES = 8
#: Marge avant la limite Discord de 500 salons par serveur.
SALONS_AVANT_PLEIN = 400
#: Nuke lent (27/12/2026) : un salon toutes les 16 s n'atteignait jamais 3 actions en 30 s.
SUPPRESSIONS_LENTES = 5
SUPPRESSIONS_LENTES_S = 600
#: Même règle quand l'auteur supprime aussi ce qu'il avait créé lui-même.
SUPPRESSIONS_LENTES_SIENNES = 15
#: Un salon plus jeune (ticket, vocal temporaire) se supprime normalement.
AGE_MIN_SUPPRESSION_LENTE_S = 24 * 3600

#: Fréquence du tour de veille de la copie préventive. Le tour lui-même ne
#: coûte presque rien : il saute les serveurs dont l'empreinte est récente
#: sans toucher à la base (marqueur en mémoire).
BOUCLE_EMPREINTE_S = 120.0
#: Laissé au cache de discord.py pour se remplir après le démarrage. Capturer
#: un serveur dont les salons ne sont pas encore connus donnerait une
#: empreinte amputée, et c'est exactement ce qu'on ne veut pas écrire.
DELAI_AVANT_PREMIERE_EMPREINTE_S = 20.0
CREATE_RETRIES = 3


def _action_key(action: discord.AuditLogAction) -> int | str:
    value = getattr(action, "value", None)
    return value if value is not None else str(action)


def _target_id(entry: discord.AuditLogEntry) -> int | None:
    target = audit_entries.cible(entry)
    value = getattr(target, "id", None)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _permission_overwrites_snapshot(channel: discord.abc.GuildChannel) -> list[dict[str, Any]]:
    """Capture les overwrites même si le rôle ciblé vient déjà d'être supprimé."""
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()

    # discord.py conserve la forme brute des overwrites avec l'ID de la cible. Cette voie
    # est importante pendant un nuke : guild.get_role(id) peut déjà renvoyer None.
    for raw in list(getattr(channel, "_overwrites", []) or []):
        try:
            target_id = int(raw.id)
            raw_type = int(raw.type)
            target_type = "role" if raw_type == 0 else "member"
            key = (target_type, target_id)
            if key in seen:
                continue
            seen.add(key)
            result.append(
                {
                    "id": target_id,
                    "type": target_type,
                    "allow": int(raw.allow),
                    "deny": int(raw.deny),
                }
            )
        except Exception:
            continue

    # Repli public pour compatibilité avec d'autres versions de discord.py.
    try:
        items = channel.overwrites.items()
    except Exception:
        items = []
    for target, overwrite in items:
        try:
            target_type = "role" if isinstance(target, discord.Role) else "member"
            target_id = int(target.id)
            key = (target_type, target_id)
            if key in seen:
                continue
            allow, deny = overwrite.pair()
            seen.add(key)
            result.append(
                {
                    "id": target_id,
                    "type": target_type,
                    "allow": int(allow.value),
                    "deny": int(deny.value),
                }
            )
        except Exception:
            continue
    return result


def _channel_kind(channel: discord.abc.GuildChannel) -> str:
    if isinstance(channel, discord.CategoryChannel):
        return "category"
    if isinstance(channel, discord.StageChannel):
        return "stage"
    if isinstance(channel, discord.VoiceChannel):
        return "voice"
    forum_cls = getattr(discord, "ForumChannel", None)
    if forum_cls is not None and isinstance(channel, forum_cls):
        return "forum"
    if isinstance(channel, discord.TextChannel):
        return "news" if channel.is_news() else "text"
    return "unknown"


def _channel_snapshot(channel: discord.abc.GuildChannel) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": int(channel.id),
        "kind": _channel_kind(channel),
        "name": str(channel.name),
        "position": int(getattr(channel, "position", 0) or 0),
        "category_id": int(channel.category_id) if getattr(channel, "category_id", None) else None,
        "overwrites": _permission_overwrites_snapshot(channel),
    }
    if isinstance(channel, discord.CategoryChannel):
        data["child_ids"] = [int(child.id) for child in list(channel.channels)]
        return data

    for attr in (
        "topic",
        "nsfw",
        "slowmode_delay",
        "default_auto_archive_duration",
        "default_thread_slowmode_delay",
        "bitrate",
        "user_limit",
    ):
        if hasattr(channel, attr):
            value = getattr(channel, attr)
            if isinstance(value, (str, int, bool)) or value is None:
                data[attr] = value

    rtc_region = getattr(channel, "rtc_region", None)
    if rtc_region is not None:
        data["rtc_region"] = str(rtc_region)
    video_quality = getattr(channel, "video_quality_mode", None)
    if video_quality is not None:
        data["video_quality_mode"] = int(getattr(video_quality, "value", video_quality))
    return data


def _channel_update_snapshot(channel: discord.abc.GuildChannel) -> dict[str, Any]:
    return _channel_snapshot(channel)


def _role_snapshot(role: discord.Role) -> dict[str, Any]:
    return {
        "id": int(role.id),
        "name": str(role.name),
        "permissions": int(role.permissions.value),
        "colour": int(role.colour.value),
        "hoist": bool(role.hoist),
        "mentionable": bool(role.mentionable),
        "position": int(role.position),
        "managed": bool(role.managed),
    }


async def _ensure_table(bot: commands.Bot) -> None:
    await bot.db.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            actor_id INTEGER NOT NULL,
            action_type TEXT NOT NULL,
            target_id INTEGER,
            payload_json TEXT NOT NULL DEFAULT '{{}}',
            created_at INTEGER NOT NULL,
            handled INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    await bot.db.execute(
        f"CREATE INDEX IF NOT EXISTS idx_{_TABLE}_actor "
        f"ON {_TABLE} (guild_id, actor_id, handled, created_at)"
    )


def _patch_audit_actor(bot: commands.Bot) -> None:
    """Remplace la lecture audit limitée à 5 entrées par un resolver rafale + cache."""
    automod = bot.get_cog("Automod")
    if automod is None or getattr(automod, "_sentrix_audit_actor_v55", False):
        return

    cache: dict[tuple[int, int | str, int], tuple[float, discord.abc.User]] = {}
    locks: dict[tuple[int, int | str], asyncio.Lock] = defaultdict(asyncio.Lock)
    derniere_lecture: dict[tuple[int, int | str], float] = {}
    bloque_jusqu_a: dict[int, float] = {}

    cacheable_actions = {
        discord.AuditLogAction.channel_delete,
        discord.AuditLogAction.channel_create,
        discord.AuditLogAction.role_delete,
        discord.AuditLogAction.role_create,
        discord.AuditLogAction.ban,
    }

    # 21/11/2026 : actions qu'on ne met JAMAIS en cache, même sous la clé exacte
    # (serveur, action, cible). Un salon n'est supprimé qu'une fois ; en
    # revanche les rôles d'un même membre changent légitimement plusieurs fois
    # de suite — un autorôle, puis une attribution à la main. Avec un cache de
    # 18 s, la deuxième modification héritait de l'auteur de la première : une
    # attribution malveillante juste après un autorôle passait pour l'œuvre du
    # bot, donc exemptée, et à l'inverse un rôle donné par le bot pouvait se
    # faire retirer au nom d'un auteur non exempté.
    # 30/12/2026 : même règle pour toute action répétable (rôle ou salon modifié), par
    # alerte de sécurité ; seules les créations, suppressions et bans restent gardés.

    async def robust_get_audit_actor(
        _self,
        guild: discord.Guild,
        action: discord.AuditLogAction,
        target_id: int | None = None,
    ):
        action_key = _action_key(action)
        normalized_target = int(target_id) if target_id is not None else 0
        lookup_key = (guild.id, action_key, normalized_target)
        now = time.monotonic()

        jamais_en_cache = action not in cacheable_actions
        if target_id is not None:
            directe = audit_entries.recue(guild.id, action, int(target_id))
            if directe is not None:
                return directe.user  # toujours plus récente que le cache
            if action is discord.AuditLogAction.ban and audit_entries.recue(
                guild.id, discord.AuditLogAction.unban, int(target_id)
            ) is not None:
                cache.pop(lookup_key, None)  # débanni depuis : ce ban-ci a un autre auteur
        cached = None if jamais_en_cache else cache.get(lookup_key)
        if cached and cached[0] > now:
            return cached[1]
        if cached:
            cache.pop(lookup_key, None)
        if target_id is not None and not jamais_en_cache:
            directe = await audit_entries.attendre(guild.id, action, int(target_id))
            if directe is not None:
                return directe.user

        # 12/12/2026 (raid Saturn) : 41 salons supprimés, et chaque écouteur
        # attendait le verrou PUIS refaisait ses 5 essais, attentes comprises,
        # verrou tenu. Avec Discord en 429 global, la file a mis environ 90 s à se
        # vider : sanction et restauration en retard d'autant. Désormais l'attente
        # se fait hors verrou, une lecture récente sert à tous, et un 429 coupe
        # court au lieu d'être réessayé par chaque appelant.
        cle_verrou = (guild.id, action_key)
        retries = AUDIT_RETRY_DELAYS if target_id is not None else (0.0, 0.25)
        for essai, delay in enumerate(retries):
            # Après un 429, on attend la fin du blocage hors verrou au lieu de
            # rendre « aucun auteur » : sans auteur, personne n'est sanctionné.
            attente = max(delay, bloque_jusqu_a.get(guild.id, 0.0) - time.monotonic())
            if attente > 0:
                await asyncio.sleep(attente)
            debut_essai = time.monotonic()
            async with locks[cle_verrou]:
                now = time.monotonic()
                cached = None if jamais_en_cache else cache.get(lookup_key)
                if cached and cached[0] > now:
                    return cached[1]
                directe = None if jamais_en_cache or target_id is None else audit_entries.recue(guild.id, action, int(target_id))
                if directe is not None:
                    return directe.user
                if bloque_jusqu_a.get(guild.id, 0.0) > now:
                    continue  # un autre appelant vient de prendre un 429 : on attend sa fin
                lue_recemment = derniere_lecture.get(cle_verrou, -1e9)
                # Dernier essai : on ne se fie qu'à une lecture faite PENDANT cet essai.
                seuil = debut_essai if essai == len(retries) - 1 else now - AUDIT_LECTURE_PARTAGEE_S
                if action in cacheable_actions and lue_recemment >= seuil:
                    continue  # lue à l'instant par un autre appelant : le cache dit tout
                try:
                    chosen = None
                    vues: set[int] = set()
                    async for entry in guild.audit_logs(limit=AUDIT_SCAN_LIMIT, action=action):
                        age = (discord.utils.utcnow() - entry.created_at).total_seconds()
                        if age > AUDIT_LOOKBACK_SECONDS:
                            break
                        entry_actor = getattr(entry, "user", None)
                        if entry_actor is None:
                            continue
                        entry_target_id = _target_id(entry)

                        # Du plus récent au plus ancien : la première entrée d'une cible gagne.
                        if action in cacheable_actions and entry_target_id is not None and entry_target_id not in vues:
                            vues.add(entry_target_id)
                            cache[(guild.id, action_key, entry_target_id)] = (
                                time.monotonic() + AUDIT_CACHE_TTL,
                                entry_actor,
                            )

                        # 21/11/2026 : « chosen is None » manquait sur la
                        # deuxième branche. Discord rend les audits du plus
                        # RÉCENT au plus ancien, et la boucle réaffectait
                        # ``chosen`` à chaque correspondance : elle renvoyait
                        # donc l'auteur de la modification la PLUS ANCIENNE des
                        # 90 dernières secondes. Un autorôle du bot suivi d'une
                        # attribution Administrateur par un attaquant restait
                        # attribuée au bot, donc exemptée. La première branche
                        # avait bien la garde, ce qui dit l'intention : la
                        # première correspondance gagne.
                        if chosen is not None:
                            continue
                        if target_id is None:
                            chosen = entry_actor
                        elif entry_target_id == int(target_id):
                            chosen = entry_actor

                    derniere_lecture[cle_verrou] = time.monotonic()
                    if chosen is not None:
                        if not jamais_en_cache:
                            cache[lookup_key] = (time.monotonic() + AUDIT_CACHE_TTL, chosen)
                        return chosen
                except discord.HTTPException as exc:
                    if getattr(exc, "status", None) == 429:
                        attente = float(getattr(exc, "retry_after", 0) or 1.0)
                        bloque_jusqu_a[guild.id] = time.monotonic() + min(max(attente, 0.5), 5.0)
                    logger.warning(
                        "Anti-nuke V55: audit log indisponible pour %s sur %s (%s): %s",
                        action,
                        guild.name,
                        guild.id,
                        exc,
                    )
                    continue
                except Exception:
                    logger.exception(
                        "Anti-nuke V55: erreur inattendue pendant l'attribution audit sur %s.",
                        guild.id,
                    )
                    continue
        return None

    automod.get_audit_actor = MethodType(robust_get_audit_actor, automod)
    automod._sentrix_audit_actor_v55 = True
    logger.info("Anti-nuke V55: attribution Audit Log 100 entrées + cache/retries activée.")


class AntiNukeEmergencyV55(commands.Cog, name=_COG_NAME):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._restore_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._late_tasks: set[asyncio.Task] = set()
        self._last_summary: dict[tuple[int, int], float] = {}
        #: Dernière capture réussie par serveur (time.monotonic), pour que le
        #: tour de veille coûte zéro lecture de base quand rien n'est dû.
        self._derniere_empreinte: dict[int, float] = {}
        self._tache_empreinte: asyncio.Task | None = None
        self._tache_coffre: asyncio.Task | None = None
        self._etat_coffre: dict[int, tuple] = {}
        self._sanctionnes: dict[tuple[int, int], float] = {}
        #: (serveur, auteur) dont la restauration attend son départ : l'anti-nuke
        #: n'a pu ni le bannir ni l'expulser (04/12/2026).
        #: Valeur : début de l'incident (epoch), pour retrouver tous ses dégâts.
        self._restaurations_differees: dict[tuple[int, int], int] = {}
        #: Fin de la dernière restauration par (serveur, auteur), et rattrapages en attente.
        self._restaures_recemment: dict[tuple[int, int], float] = {}
        self._rattrapages_prevus: set[tuple[int, int]] = set()
        self._cartes_incident: dict[int, tuple] = {}
        #: Icône/bannière du serveur gardées en mémoire (clé d'asset → octets) :
        #: une fois remplacée par le raideur, l'ancienne n'est plus lisible.
        self._images: dict[int, dict[str, bytes]] = {}

    def image_gardee(self, guild_id: int, asset: Any) -> bytes | None:
        return self._images.get(int(guild_id), {}).get(getattr(asset, "key", None))

    async def _garder_images(self, guild: discord.Guild) -> None:
        gardees = self._images.setdefault(guild.id, {})
        for asset in (getattr(guild, "icon", None), getattr(guild, "banner", None)):
            cle = getattr(asset, "key", None)
            if not cle or cle in gardees:
                continue
            try:
                gardees[cle] = await asset.read()
            except (discord.HTTPException, ValueError):
                continue
            while len(gardees) > 4:  # les plus anciennes partent
                gardees.pop(next(iter(gardees)))

    _ATTENTE_DEPART_S = 5.0

    def differer_restauration(self, guild: discord.Guild, actor_id: int, *, depuis: int | None = None) -> None:
        cle = (int(guild.id), int(actor_id))
        if cle in self._restaurations_differees:
            return
        self.__dict__.setdefault("_sanctionnes", {})[cle] = time.monotonic()
        self._restaurations_differees[cle] = depuis or int(time.time()) - DAMAGE_WINDOW_SECONDS
        tache = asyncio.create_task(
            self._attendre_depart(guild, int(actor_id)), name=f"sentrix-v55-depart-{guild.id}"
        )
        self._late_tasks.add(tache)
        tache.add_done_callback(self._late_tasks.discard)

    async def _attendre_depart(self, guild: discord.Guild, actor_id: int) -> None:
        """Expulsion manuelle ou départ volontaire : restaurer dès qu'il n'est plus là.

        Sondage du cache local (aucune requête Discord) plutôt qu'un écouteur
        on_member_remove de plus : le budget d'écouteurs est atteint.
        Au bout d'1 h, l'attente est abandonnée : les dégâts ne sont plus gardés.
        """
        for _ in range(int(DEFERRAL_MAX_SECONDS / self._ATTENTE_DEPART_S)):
            await asyncio.sleep(self._ATTENTE_DEPART_S)
            if (int(guild.id), actor_id) not in self._restaurations_differees:
                return
            if guild.get_member(actor_id) is None:
                await self._restaurer_si_differee(guild, actor_id)
                return
        if self._restaurations_differees.pop((int(guild.id), actor_id), None) is not None:
            logger.warning(
                "Restauration différée abandonnée après 1 h guild=%s actor=%s.", guild.id, actor_id
            )

    async def _restaurer_si_differee(self, guild: discord.Guild, user_id: int) -> None:
        cle = (int(guild.id), int(user_id))
        depuis = self._restaurations_differees.pop(cle, None)
        if depuis is None:
            return
        try:
            await self.restore_burst(
                guild, int(user_id), "Restauration après le départ de l'auteur du nuke", depuis=depuis
            )
        except Exception:
            logger.exception("Restauration différée incomplète guild=%s actor=%s.", guild.id, user_id)

    async def cog_load(self) -> None:
        if self._tache_empreinte is None:
            self._tache_empreinte = asyncio.create_task(
                self._boucle_empreinte(), name="sentrix-v55-empreinte"
            )
            self._tache_coffre = asyncio.create_task(self._boucle_coffre(), name="sentrix-v55-coffre")

    async def cog_unload(self) -> None:
        for task in list(self._late_tasks):
            task.cancel()
        if self._tache_empreinte is not None:
            self._tache_empreinte.cancel()
            self._tache_empreinte = None
            self._tache_coffre.cancel()

    # ------------------------------------------------------------------ COPIE PRÉVENTIVE
    async def _capturer_empreinte(self, guild: discord.Guild, *, forcer: bool = False):
        """Prend (ou rafraîchit) la copie préventive d'un serveur."""
        try:
            contenu = await empreinte_serveur.capturer(
                self.bot.db,
                guild,
                instantane_role=_role_snapshot,
                instantane_salon=_channel_snapshot,
                forcer=forcer,
            )
        except Exception:
            logger.exception("Empreinte : capture impossible sur %s.", guild.id)
            return None
        try:
            await self._garder_images(guild)
        except Exception:
            logger.warning("Empreinte : icône non gardée sur %s.", guild.id, exc_info=True)
        # Marqueur posé même quand la capture a été refusée (trop récente, ou
        # serveur vu vide) : sinon le tour suivant repasserait tout de suite.
        self._derniere_empreinte[guild.id] = time.monotonic()
        if contenu is not None:
            logger.info(
                "Empreinte prise sur %s : %s rôles, %s salons.",
                guild.id, len(contenu.get("roles") or []), len(contenu.get("salons") or []),
            )
        return contenu

    async def _tour_empreinte(self) -> None:
        automod = self.bot.get_cog("Automod")
        if automod is None:
            return
        maintenant = time.monotonic()
        for guild in list(self.bot.guilds):
            precedent = self._derniere_empreinte.get(guild.id)
            if precedent is not None and maintenant - precedent < empreinte_serveur.DELAI_ENTRE_CAPTURES_S:
                continue
            try:
                conf = await automod.get_automod_cached(guild.id)
            except Exception:
                continue
            if not conf or not conf.get("antinuke"):
                continue
            await self._capturer_empreinte(guild)
            # Étalement : cent serveurs ne doivent pas écrire en même temps.
            await asyncio.sleep(0.25)

    async def _boucle_empreinte(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except Exception:
            pass
        await asyncio.sleep(DELAI_AVANT_PREMIERE_EMPREINTE_S)
        while True:
            try:
                await self._tour_empreinte()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Empreinte : tour de veille ignoré.")
            await asyncio.sleep(BOUCLE_EMPREINTE_S)

    async def _tour_coffre(self) -> None:
        """Copie des messages vitrine, dans sa propre boucle : elle attend beaucoup Discord."""
        automod = self.bot.get_cog("Automod")
        copies = 0
        for guild in list(self.bot.guilds) if automod is not None else ():
            try:
                conf = await automod.get_automod_cached(guild.id)
                if conf and conf.get("antinuke"):
                    copies += await coffre_messages.capturer(self.bot, guild, self._etat_coffre)
            except Exception:
                logger.warning("Coffre à messages ignoré sur %s.", guild.id, exc_info=True)
        await coffre_messages.purger(self.bot.db)
        if copies:
            logger.info("Coffre à messages : %s messages copiés.", copies)

    async def _boucle_coffre(self) -> None:
        await self.bot.wait_until_ready()
        try:
            for ligne in await self.bot.db.fetchall(f"SELECT DISTINCT channel_id FROM {coffre_messages.TABLE}"):
                self._etat_coffre.setdefault(int(ligne["channel_id"]), (None, 0))
        except Exception:
            logger.warning("Coffre à messages : salons suivis non relus.", exc_info=True)
        await asyncio.sleep(DELAI_AVANT_PREMIERE_EMPREINTE_S)
        while True:
            try:
                await self._tour_coffre()
            except Exception:
                logger.exception("Coffre à messages : tour ignoré.")
            await asyncio.sleep(empreinte_serveur.DELAI_ENTRE_CAPTURES_S)

    async def _restaurer_depuis_empreinte(
        self,
        guild: discord.Guild,
        channel_map: dict[int, discord.abc.GuildChannel],
        role_map: dict[int, discord.Role],
        channel_snapshots: dict[int, dict[str, Any]],
        *,
        roles_aussi: bool = True,
    ) -> dict[str, int]:
        """Filet de sécurité : recrée ce que l'empreinte connaît et que le serveur n'a plus.

        Les passes précédentes rejouent les dégâts **vus passer**. Celle-ci
        compare l'état réel à la copie préventive : c'est la seule qui sache
        encore quoi faire quand le bot a redémarré pendant le nuke, était hors
        ligne, ou n'a jamais reçu l'événement de suppression.

        Trois pièges trouvés en revue, tous dus au fait que l'empreinte parle en
        ANCIENS IDs alors que les passes événementielles ont déjà pu recréer les
        objets sous de nouveaux :

        * un objet déjà recréé est absent de Discord sous son ancien ID, donc
          ``disparus()`` le croit manquant. ``_restore_role`` ne consulte pas
          ``role_map`` avant de créer : il en faisait un deuxième, et écrasait la
          correspondance — les salons restaurés avant visaient le premier rôle,
          ceux d'après le second. D'où le filtre sur les correspondances déjà
          connues, ici et pas dans le helper, dont le contrat ne change pas ;
        * la réconciliation des salons tournait AVANT le filet : un salon recréé
          sans sa catégorie ou sans son rôle restait à la racine, voire sans ses
          restrictions d'accès. On la refait donc après, maintenant que les
          correspondances sont complètes ;
        * deux auteurs sanctionnés pendant le même nuke, deux restaurations : la
          seconde relisait les mêmes anciens IDs. En fin de restauration,
          ``restore_burst`` remplace dans l'empreinte les anciens IDs par les
          nouveaux (``remplacer_ids``) : plus de doublon, et un second raid
          retrouve les salons recréés.
        """
        bilan = {"roles_restored": 0, "channels_restored": 0, "failed": 0}
        try:
            empreinte = await empreinte_serveur.lire(self.bot.db, guild.id)
        except Exception:
            logger.exception("Empreinte : lecture impossible sur %s.", guild.id)
            return bilan
        if empreinte is None:
            return bilan
        absents = empreinte_serveur.disparus(empreinte, guild)
        # Déjà recréé par une passe événementielle : la correspondance existe,
        # recréer une deuxième fois ferait un doublon avec des permissions
        # divergentes.
        roles = [s for s in absents["roles"] if roles_aussi and int(s.get("id") or 0) not in role_map]
        salons = [
            s
            for cle in ("categories", "salons")
            for s in absents[cle]
            if int(s.get("id") or 0) not in channel_map
        ]
        if not roles and not salons:
            return bilan
        logger.warning(
            "Anti-nuke V55 : filet empreinte sur %s, %s rôle(s) et %s salon(s) manquants.",
            guild.id, len(roles), len(salons),
        )
        for instantane in roles:
            if await self._restore_role(guild, instantane, role_map) is not None:
                bilan["roles_restored"] += 1
            else:
                bilan["failed"] += 1
        async def recreer(instantane):
            ancien = int(instantane.get("id") or 0)
            if await self._restore_deleted_channel(
                guild, instantane, channel_map, role_map
            ) is not None:
                bilan["channels_restored"] += 1
                # Pour que la réconciliation ci-dessous sache quoi réappliquer.
                channel_snapshots.setdefault(ancien, instantane)
            else:
                bilan["failed"] += 1

        # Les catégories d'abord : chaque salon doit trouver la sienne.
        for groupe in (True, False):
            await asyncio.gather(*(
                recreer(s) for s in salons if (str(s.get("kind")) == "category") is groupe
            ))
        if bilan["channels_restored"] or bilan["roles_restored"]:
            # Parent et permissions réappliqués une fois les correspondances
            # complètes : c'est la seule passe qui peut encore corriger un salon
            # recréé plus tôt sans sa catégorie ou sans son rôle.
            await self._reconcile_restored_channels(
                guild, channel_map, role_map, channel_snapshots
            )
        return bilan

    async def _context(
        self,
        guild: discord.Guild,
        action: discord.AuditLogAction,
        target_id: int | None,
    ):
        automod = self.bot.get_cog("Automod")
        if automod is None:
            return None, None
        try:
            conf = await automod.get_automod_cached(guild.id)
        except Exception:
            return automod, None
        if not conf or not conf.get("antinuke"):
            return automod, None
        actor = await automod.get_audit_actor(guild, action, target_id)
        if actor is None:
            return automod, None
        try:
            if await automod.is_antinuke_exempt(guild, actor):
                return automod, None
        except Exception:
            return automod, None
        return automod, actor

    async def _record(
        self,
        guild: discord.Guild,
        actor_id: int,
        action_type: str,
        target_id: int | None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        if action_type == "channel_create":
            # Compté avant la base : pendant un raid, l'écriture attendait jusqu'à 3 s (30/12/2026).
            self._surveiller_rafale_creations(guild, int(actor_id))
        now_ts = int(time.time())
        try:
            await self.bot.db.execute(
                f"DELETE FROM {_TABLE} WHERE created_at < ? OR (handled = 1 AND created_at < ?)",
                (now_ts - PURGE_AFTER_SECONDS, now_ts - 60),
            )
            await self.bot.db.execute(
                f"INSERT INTO {_TABLE} "
                "(guild_id, actor_id, action_type, target_id, payload_json, created_at, handled) "
                "VALUES (?, ?, ?, ?, ?, ?, 0)",
                (
                    guild.id,
                    int(actor_id),
                    action_type,
                    int(target_id) if target_id is not None else None,
                    json.dumps(payload or {}, ensure_ascii=False),
                    now_ts,
                ),
            )
        except Exception:
            logger.exception("Anti-nuke V55: impossible d'enregistrer un dégât sur %s.", guild.id)
            return
        if action_type in ("channel_delete", "role_delete"):
            tache = asyncio.create_task(self._surveiller_suppressions_lentes(guild, int(actor_id)))
            self._late_tasks.add(tache)
            tache.add_done_callback(self._late_tasks.discard)
        self._rattraper_si_deja_restaure(guild, int(actor_id))

    async def _surveiller_suppressions_lentes(self, guild: discord.Guild, actor_id: int) -> None:
        """SUPPRESSIONS_LENTES salons ou rôles en SUPPRESSIONS_LENTES_S par le même auteur = nuke.

        Compté en base : un redémarrage ou une bascule ne remet pas l'attaque à zéro.
        """
        automod = self.bot.get_cog("Automod")
        if automod is None:
            return
        maintenant = int(time.time())
        depuis = maintenant - SUPPRESSIONS_LENTES_S
        try:
            lignes = await self.bot.db.fetchall(
                f"SELECT action_type, target_id, payload_json, created_at FROM {_TABLE} "
                "WHERE guild_id = ? AND actor_id = ? AND handled = 0 AND created_at >= ? "
                "AND action_type IN ('channel_delete', 'role_delete')",
                (guild.id, actor_id, depuis),
            )
            anciens = {}
            for ligne in lignes:
                cible = int(ligne["target_id"] or 0)
                if not cible or json.loads(ligne["payload_json"] or "{}").get("managed"):
                    continue  # rôle d'un bot expulsé : supprimé par Discord
                if int(ligne["created_at"]) - discord.utils.snowflake_time(cible).timestamp() >= AGE_MIN_SUPPRESSION_LENTE_S:
                    anciens[cible] = ligne["action_type"]
            if len(anciens) < SUPPRESSIONS_LENTES or await automod._bot_is_allowlisted(guild.id, actor_id):
                return
            tickets = {
                int(t["channel_id"]) for t in await self.bot.db.fetchall(
                    f"SELECT channel_id FROM tickets WHERE channel_id IN ({','.join('?' * len(anciens))})",
                    tuple(anciens),
                )
            }
            for ticket in tickets:
                anciens.pop(ticket, None)
            comptes = 0
            for cible, action in anciens.items():
                creation = (
                    discord.AuditLogAction.channel_create if action == "channel_delete"
                    else discord.AuditLogAction.role_create
                )
                if not await automod.cree_par_auteur(guild, actor_id, cible, creation):
                    comptes += 1
            # Petit serveur : la moitié des salons supprimés suffit, même créés par l'auteur (tickets exclus).
            salons = sum(a == "channel_delete" for a in anciens.values())
            # Même population des deux côtés : créer 50 salons vides ne masque pas l'attaque.
            restants = sum(
                maintenant - discord.utils.snowflake_time(c.id).timestamp() >= AGE_MIN_SUPPRESSION_LENTE_S
                for c in guild.channels
            )
            rase = salons >= SUPPRESSIONS_LENTES and salons >= restants
            if comptes >= SUPPRESSIONS_LENTES or rase or len(anciens) >= SUPPRESSIONS_LENTES_SIENNES:
                # La restauration remonte jusqu'à la première suppression, pas aux 3 dernières minutes.
                motif = "Suppressions répétées de salons ou de rôles"
                if maintenant - min(int(ligne["created_at"]) for ligne in lignes) <= 30:
                    # Rafale rapide : ce contrôle a seulement devancé le compteur court.
                    motif = "Suppression massive de salons" if salons else "Suppression massive de rôles"
                await automod.punish_nuker(guild, actor_id, motif, depuis=depuis)
        except Exception:
            logger.exception("Nuke lent : contrôle impossible guild=%s actor=%s.", guild.id, actor_id)

    def _surveiller_rafale_creations(self, guild: discord.Guild, actor_id: int) -> None:
        """07/12/2026 : un bot créait 300 salons en 10 s sans jamais être sanctionné :
        les créations étaient notées pour la restauration, jamais comptées comme attaque.
        RAFALE_CREATIONS salons en RAFALE_CREATIONS_S secondes par le même auteur = nuke.
        """
        cle = (int(guild.id), actor_id)
        maintenant = time.monotonic()
        fenetre = self.__dict__.get("_rafales_creations")
        if fenetre is None:
            # FenetreGlissante oublie les auteurs inactifs (Codex, PR 763).
            fenetre = self.__dict__["_rafales_creations"] = FenetreGlissante(RAFALE_CREATIONS_S, purge_toutes=500)
        if fenetre.ajouter(cle, None, maintenant) < RAFALE_CREATIONS:
            return
        declenches = self.__dict__.setdefault("_rafales_declenchees", {})
        # Une sanction par rafale : les 300 créations suivantes ne relancent rien.
        if maintenant - declenches.get(cle, -1e9) < 20:
            return
        declenches[cle] = maintenant
        automod = self.bot.get_cog("Automod")
        if automod is None:
            return
        taches = self.__dict__.setdefault("_taches_rafale", set())
        async def sanctionner():
            # Un bot autorisé dans /setup (bot de sauvegarde qui recharge un serveur) n'est pas un raid.
            if await automod._bot_is_allowlisted(guild.id, actor_id):
                return
            await automod.punish_nuker(guild, actor_id, "Création de salons en rafale")

        tache = asyncio.create_task(sanctionner())
        taches.add(tache)
        tache.add_done_callback(taches.discard)

    _RATTRAPAGE_FENETRE_S = 300.0
    _RATTRAPAGE_DELAI_S = 3.0

    def _rattraper_si_deja_restaure(self, guild: discord.Guild, actor_id: int) -> None:
        """Dégâts livrés APRÈS la restauration (audit log en retard, 429) :
        04/12/2026, des salons renommés « nuked by » restaient, car le bot avait
        été banni et restauré avant que Discord livre ses derniers renommages."""
        cle = (int(guild.id), actor_id)
        fin = self._restaures_recemment.get(cle)
        if fin is None or time.monotonic() - fin > self._RATTRAPAGE_FENETRE_S:
            return
        if cle in self._rattrapages_prevus:
            return
        self._rattrapages_prevus.add(cle)

        async def rattrapage():
            try:
                await asyncio.sleep(self._RATTRAPAGE_DELAI_S)
                self._rattrapages_prevus.discard(cle)
                await self.restore_burst(
                    guild, actor_id, "Rattrapage : dégâts arrivés après la restauration",
                    depuis=int(time.time()) - int(self._RATTRAPAGE_FENETRE_S) - DAMAGE_WINDOW_SECONDS,
                )
            except Exception:
                self._rattrapages_prevus.discard(cle)
                logger.exception("Rattrapage anti-nuke incomplet guild=%s actor=%s.", guild.id, actor_id)

        tache = asyncio.create_task(rattrapage(), name=f"sentrix-v55-rattrapage-{guild.id}")
        self._late_tasks.add(tache)
        tache.add_done_callback(self._late_tasks.discard)

    def _schedule_late_record(
        self,
        guild: discord.Guild,
        action: discord.AuditLogAction,
        target_id: int,
        action_type: str,
        payload: dict[str, Any],
    ) -> None:
        async def worker():
            await asyncio.sleep(2.2)
            automod = self.bot.get_cog("Automod")
            if automod is None:
                return
            try:
                conf = await automod.get_automod_cached(guild.id)
            except Exception:
                return
            if not conf or not conf.get("antinuke"):
                return
            actor = await automod.get_audit_actor(guild, action, target_id)
            if actor is None:
                return
            try:
                if await automod.is_antinuke_exempt(guild, actor):
                    return
            except Exception:
                return
            await self._record(guild, actor.id, action_type, target_id, payload)

        task = asyncio.create_task(worker(), name=f"sentrix-v55-late-{guild.id}-{target_id}")
        self._late_tasks.add(task)
        task.add_done_callback(self._late_tasks.discard)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        snapshot = _channel_snapshot(channel)
        _automod, actor = await self._context(
            channel.guild, discord.AuditLogAction.channel_delete, channel.id
        )
        if actor is None:
            self._schedule_late_record(
                channel.guild,
                discord.AuditLogAction.channel_delete,
                channel.id,
                "channel_delete",
                snapshot,
            )
            return
        await self._record(channel.guild, actor.id, "channel_delete", channel.id, snapshot)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        _automod, actor = await self._context(
            channel.guild, discord.AuditLogAction.channel_create, channel.id
        )
        payload = {"id": int(channel.id), "name": channel.name, "kind": _channel_kind(channel)}
        if actor is None:
            # Audit log en retard pendant une rafale : sans ce rattrapage, le
            # salon du raideur n'était jamais supprimé à la restauration.
            self._schedule_late_record(
                channel.guild, discord.AuditLogAction.channel_create, channel.id,
                "channel_create", payload,
            )
            return
        await self._record(channel.guild, actor.id, "channel_create", channel.id, payload)

    @commands.Cog.listener()
    async def on_guild_channel_update(
        self,
        before: discord.abc.GuildChannel,
        after: discord.abc.GuildChannel,
    ):
        if (
            before.name == after.name
            and before.overwrites == after.overwrites
            and getattr(before, "category_id", None) == getattr(after, "category_id", None)
        ):
            return
        if fermeture_salon.vient_de_sentrix(before, after):
            return
        snapshot = _channel_update_snapshot(before)
        snapshot["_t"] = time.time()  # ordre réel, même si l'enregistrement est différé
        _automod, actor = await self._context(
            after.guild, discord.AuditLogAction.channel_update, after.id
        )
        if actor is None:
            self._schedule_late_record(
                after.guild, discord.AuditLogAction.channel_update, after.id,
                "channel_update", snapshot,
            )
            return
        await self._record(after.guild, actor.id, "channel_update", after.id, snapshot)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role):
        if role.is_default():
            return
        snapshot = _role_snapshot(role)
        _automod, actor = await self._context(
            role.guild, discord.AuditLogAction.role_delete, role.id
        )
        if actor is None:
            self._schedule_late_record(
                role.guild,
                discord.AuditLogAction.role_delete,
                role.id,
                "role_delete",
                snapshot,
            )
            return
        await self._record(role.guild, actor.id, "role_delete", role.id, snapshot)

    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role):
        if role.is_default():
            return
        _automod, actor = await self._context(
            role.guild, discord.AuditLogAction.role_create, role.id
        )
        if actor is None:
            return
        await self._record(
            role.guild,
            actor.id,
            "role_create",
            role.id,
            {"id": int(role.id), "name": role.name, "managed": bool(role.managed)},
        )

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role):
        if (
            before.name == after.name
            and before.permissions == after.permissions
            and before.colour == after.colour
            and before.hoist == after.hoist
            and before.mentionable == after.mentionable
        ):
            return
        snapshot = _role_snapshot(before)
        snapshot["_t"] = time.time()  # ordre réel, même si l'enregistrement est différé
        _automod, actor = await self._context(
            after.guild, discord.AuditLogAction.role_update, after.id
        )
        if actor is None:
            return
        await self._record(after.guild, actor.id, "role_update", after.id, snapshot)

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.User):
        await self._restaurer_si_differee(guild, user.id)
        _automod, actor = await self._context(guild, discord.AuditLogAction.ban, user.id)
        if actor is None:
            return
        await self._record(guild, actor.id, "ban", user.id, {"user_id": int(user.id)})

    def _restore_overwrites(
        self,
        guild: discord.Guild,
        raw: list[dict[str, Any]] | None,
        role_map: dict[int, discord.Role],
    ) -> dict[Any, discord.PermissionOverwrite]:
        result: dict[Any, discord.PermissionOverwrite] = {}
        for item in raw or []:
            try:
                target_id = int(item["id"])
                if item.get("type") == "role":
                    target = role_map.get(target_id) or guild.get_role(target_id)
                else:
                    target = guild.get_member(target_id)
                if target is None:
                    continue
                allow = discord.Permissions(permissions=int(item.get("allow", 0)))
                deny = discord.Permissions(permissions=int(item.get("deny", 0)))
                result[target] = discord.PermissionOverwrite.from_pair(allow, deny)
            except Exception:
                continue
        return result

    async def _retry_create(self, factory, *, label: str, **kwargs):
        last_exc = None
        for attempt in range(CREATE_RETRIES):
            try:
                return await factory(**kwargs)
            except discord.Forbidden:
                raise
            except (discord.HTTPException, TypeError, ValueError) as exc:
                last_exc = exc
                if attempt + 1 < CREATE_RETRIES:
                    await asyncio.sleep(0.35 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
        return None

    async def _restore_role(
        self,
        guild: discord.Guild,
        snapshot: dict[str, Any],
        role_map: dict[int, discord.Role],
    ) -> discord.Role | None:
        old_id = int(snapshot.get("id") or 0)
        # Déjà recréé par une passe précédente du même incident (Codex, PR 754).
        if old_id in role_map:
            return role_map[old_id]
        existing = guild.get_role(old_id)
        if existing is not None:
            role_map[old_id] = existing
            return existing
        if bool(snapshot.get("managed")):
            return None

        reason = "SentriX anti-nuke V55 : restauration automatique d'un rôle supprimé"
        try:
            role = await self._retry_create(
                guild.create_role,
                label=f"role:{old_id}",
                name=str(snapshot.get("name") or "rôle-restauré")[:100],
                permissions=discord.Permissions(permissions=int(snapshot.get("permissions") or 0)),
                colour=discord.Colour(int(snapshot.get("colour") or 0)),
                hoist=bool(snapshot.get("hoist") or False),
                mentionable=bool(snapshot.get("mentionable") or False),
                reason=reason,
            )
        except (discord.Forbidden, discord.HTTPException, TypeError, ValueError):
            logger.exception("Anti-nuke V55: impossible de recréer le rôle %s sur %s.", old_id, guild.id)
            return None
        if old_id:
            role_map[old_id] = role
        try:
            await role.edit(position=max(1, int(snapshot.get("position") or 1)), reason=reason)
        except (discord.Forbidden, discord.HTTPException, TypeError, ValueError):
            pass
        return role

    async def _restore_deleted_channel(
        self,
        guild: discord.Guild,
        snapshot: dict[str, Any],
        channel_map: dict[int, discord.abc.GuildChannel],
        role_map: dict[int, discord.Role],
    ) -> discord.abc.GuildChannel | None:
        old_id = int(snapshot.get("id") or 0)
        if old_id in channel_map:
            return channel_map[old_id]
        existing = guild.get_channel(old_id) if old_id else None
        if existing is not None:
            channel_map[old_id] = existing
            return existing

        kind = str(snapshot.get("kind") or "text")
        name = str(snapshot.get("name") or "salon-restauré")[:100]
        position = max(0, int(snapshot.get("position") or 0))
        overwrites = self._restore_overwrites(guild, snapshot.get("overwrites"), role_map)
        reason = "SentriX anti-nuke V55 : restauration automatique d'un salon supprimé"

        category = None
        old_category_id = snapshot.get("category_id")
        if old_category_id:
            category = channel_map.get(int(old_category_id)) or guild.get_channel(int(old_category_id))
            if not isinstance(category, discord.CategoryChannel):
                category = None

        common = {"name": name, "overwrites": overwrites, "position": position, "reason": reason}
        try:
            if kind == "category":
                created = await self._retry_create(guild.create_category, label=name, **common)
            elif kind == "voice":
                rich = dict(
                    common,
                    category=category,
                    bitrate=int(snapshot.get("bitrate") or 64000),
                    user_limit=int(snapshot.get("user_limit") or 0),
                )
                created = await self._retry_create(guild.create_voice_channel, label=name, **rich)
            elif kind == "stage":
                rich = dict(common, category=category)
                created = await self._retry_create(guild.create_stage_channel, label=name, **rich)
            elif kind == "forum" and hasattr(guild, "create_forum_channel"):
                rich = dict(
                    common,
                    category=category,
                    topic=snapshot.get("topic"),
                    nsfw=bool(snapshot.get("nsfw") or False),
                    slowmode_delay=int(snapshot.get("slowmode_delay") or 0),
                    default_auto_archive_duration=int(snapshot.get("default_auto_archive_duration") or 1440),
                    default_thread_slowmode_delay=int(snapshot.get("default_thread_slowmode_delay") or 0),
                )
                created = await self._retry_create(guild.create_forum_channel, label=name, **rich)
            else:
                rich = dict(
                    common,
                    category=category,
                    topic=snapshot.get("topic"),
                    nsfw=bool(snapshot.get("nsfw") or False),
                    slowmode_delay=int(snapshot.get("slowmode_delay") or 0),
                    default_auto_archive_duration=int(snapshot.get("default_auto_archive_duration") or 1440),
                    default_thread_slowmode_delay=int(snapshot.get("default_thread_slowmode_delay") or 0),
                )
                if kind == "news":
                    rich["news"] = True
                created = await self._retry_create(guild.create_text_channel, label=name, **rich)
        except (discord.Forbidden, discord.HTTPException, TypeError, ValueError):
            try:
                if kind == "category":
                    created = await guild.create_category(name, overwrites=overwrites, reason=reason)
                elif kind == "voice":
                    created = await guild.create_voice_channel(name, category=category, overwrites=overwrites, reason=reason)
                elif kind == "stage":
                    created = await guild.create_stage_channel(name, category=category, overwrites=overwrites, reason=reason)
                elif kind == "forum" and hasattr(guild, "create_forum_channel"):
                    created = await guild.create_forum_channel(name, category=category, overwrites=overwrites, reason=reason)
                else:
                    created = await guild.create_text_channel(name, category=category, overwrites=overwrites, reason=reason)
            except (discord.Forbidden, discord.HTTPException, TypeError, ValueError):
                logger.exception("Anti-nuke V55: impossible de recréer %s (%s) sur %s.", name, old_id, guild.id)
                return None

        if old_id:
            channel_map[old_id] = created
        return created

    async def _restore_channel_state(
        self,
        guild: discord.Guild,
        snapshot: dict[str, Any],
        channel_map: dict[int, discord.abc.GuildChannel],
        role_map: dict[int, discord.Role],
    ) -> bool:
        old_id = int(snapshot.get("id") or 0)
        channel = channel_map.get(old_id) or guild.get_channel(old_id)
        if channel is None:
            return False
        reason = "SentriX anti-nuke V55 : restauration de la configuration du salon"
        kwargs: dict[str, Any] = {
            "name": str(snapshot.get("name") or channel.name)[:100],
            "overwrites": self._restore_overwrites(guild, snapshot.get("overwrites"), role_map),
            "position": max(0, int(snapshot.get("position") or 0)),
            "reason": reason,
        }
        if not isinstance(channel, discord.CategoryChannel):
            old_category_id = snapshot.get("category_id")
            category = None
            if old_category_id:
                candidate = channel_map.get(int(old_category_id)) or guild.get_channel(int(old_category_id))
                if isinstance(candidate, discord.CategoryChannel):
                    category = candidate
            kwargs["category"] = category

        if isinstance(channel, discord.TextChannel):
            kwargs["topic"] = snapshot.get("topic")
            kwargs["nsfw"] = bool(snapshot.get("nsfw") or False)
            kwargs["slowmode_delay"] = int(snapshot.get("slowmode_delay") or 0)
        elif isinstance(channel, discord.VoiceChannel):
            if snapshot.get("bitrate") is not None:
                kwargs["bitrate"] = int(snapshot["bitrate"])
            if snapshot.get("user_limit") is not None:
                kwargs["user_limit"] = int(snapshot["user_limit"])

        # 05/12/2026 : chaque passe renvoyait position et catégorie de chaque salon.
        # Discord traite ça par la route « positions », très limitée : 815 refus à
        # 7 s d'attente, la restauration durait des minutes. On n'envoie que ce
        # qui diffère réellement de l'état actuel.
        if "category" in kwargs and getattr(channel, "category_id", None) == getattr(kwargs["category"], "id", None):
            kwargs.pop("category")
        for champ in ("name", "position", "overwrites", "topic", "nsfw", "slowmode_delay", "bitrate", "user_limit"):
            if champ in kwargs and getattr(channel, champ, object()) == kwargs[champ]:
                kwargs.pop(champ)
        if set(kwargs) <= {"reason"}:
            return True
        try:
            await channel.edit(**kwargs)
            return True
        except (discord.Forbidden, discord.HTTPException, TypeError, ValueError):
            safe = {cle: kwargs[cle] for cle in ("overwrites", "position", "category", "reason") if cle in kwargs}
            try:
                await channel.edit(**safe)
                return True
            except (discord.Forbidden, discord.HTTPException, TypeError, ValueError):
                return False

    async def _restore_role_state(
        self,
        guild: discord.Guild,
        snapshot: dict[str, Any],
        role_map: dict[int, discord.Role],
    ) -> bool:
        old_id = int(snapshot.get("id") or 0)
        role = role_map.get(old_id) or guild.get_role(old_id)
        if role is None or role.managed or role.is_default():
            return False
        try:
            await role.edit(
                name=str(snapshot.get("name") or role.name)[:100],
                permissions=discord.Permissions(permissions=int(snapshot.get("permissions") or 0)),
                colour=discord.Colour(int(snapshot.get("colour") or 0)),
                hoist=bool(snapshot.get("hoist") or False),
                mentionable=bool(snapshot.get("mentionable") or False),
                position=max(1, int(snapshot.get("position") or 1)),
                reason="SentriX anti-nuke V55 : restauration d'un rôle modifié",
            )
            return True
        except (discord.Forbidden, discord.HTTPException, TypeError, ValueError):
            return False

    async def _rollback_once(
        self,
        guild: discord.Guild,
        actor_id: int,
        channel_map: dict[int, discord.abc.GuildChannel],
        role_map: dict[int, discord.Role],
        channel_snapshots: dict[int, dict[str, Any]],
        depuis: int | None = None,
        etats_initiaux: dict[tuple[str, int], dict[str, Any]] | None = None,
        noms_audit: dict[int, str] | None = None,
    ) -> dict[str, int]:
        cutoff = depuis if depuis is not None else int(time.time()) - DAMAGE_WINDOW_SECONDS
        rows = await self.bot.db.fetchall(
            f"SELECT * FROM {_TABLE} "
            "WHERE guild_id = ? AND actor_id = ? AND handled = 0 AND created_at >= ? "
            "ORDER BY id DESC LIMIT ?",
            (guild.id, int(actor_id), cutoff, MAX_DAMAGE_ROWS),
        )
        result = {
            "unbanned": 0,
            "channels_restored": 0,
            "channels_deleted": 0,
            "channels_reverted": 0,
            "roles_restored": 0,
            "roles_deleted": 0,
            "roles_reverted": 0,
            "failed": 0,
        }
        if not rows:
            return result

        parsed: list[tuple[Any, dict[str, Any]]] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError):
                payload = {}
            parsed.append((row, payload))
            if row["action_type"] == "channel_delete":
                old_id = int(row["target_id"] or payload.get("id") or 0)
                if old_id:
                    # De l'empreinte posée par le filet, on garde ce que le raideur change
                    # avant de supprimer (nom, place) ; le reste, dont les permissions
                    # réglées depuis la dernière capture, vient de la suppression (Codex, PR 771).
                    connu = channel_snapshots.get(old_id) or {}
                    channel_snapshots[old_id] = {
                        **payload, **{k: connu[k] for k in ("name", "category_id", "position") if k in connu}
                    }

        # L'état d'AVANT le raid gagne pour chaque salon/rôle modifié, même si
        # ses modifications arrivent en plusieurs passes (Codex, PR 754) : sinon
        # un rattrapage « Raid 1 → Raid 2 » remettait « Raid 1 ».
        if etats_initiaux is not None:
            # Le plus ANCIEN événement gagne, d'après l'heure de réception notée
            # dans le snapshot : un enregistrement différé arrive en base après
            # un plus récent (Codex, PR 754).
            for row, payload in sorted(parsed, key=lambda item: int(item[0]["id"])):
                if row["action_type"] in ("channel_update", "role_update") and row["target_id"]:
                    cle = (row["action_type"], int(row["target_id"]))
                    retenu = etats_initiaux.get(cle)
                    if retenu is None or float(payload.get("_t", float("inf"))) < float(
                        retenu.get("_t", float("inf"))
                    ):
                        etats_initiaux[cle] = payload
            parsed = [
                (row, etats_initiaux.get((row["action_type"], int(row["target_id"] or 0)), payload))
                for row, payload in parsed
            ]

        # 13/12/2026 (test Saturn) : renommé « me » puis supprimé, l'instantané de
        # suppression porte l'état du raid ; la réconciliation finale le réappliquait
        # et des salons « me » restaient à la racine. L'état d'avant le raid gagne.
        for old_id in list(channel_snapshots):
            avant = (etats_initiaux or {}).get(("channel_update", old_id))
            nom = (noms_audit or {}).get(old_id)
            if avant or nom:
                channel_snapshots[old_id] = {
                    **channel_snapshots[old_id], **(avant or {}), **({"name": nom} if nom else {})
                }

        handled_ids: set[int] = set()

        for row, payload in parsed:
            if row["action_type"] != "ban":
                continue
            target_id = int(row["target_id"] or payload.get("user_id") or 0)
            if not target_id or target_id == int(actor_id):
                handled_ids.add(int(row["id"]))
                continue
            try:
                await guild.unban(
                    discord.Object(id=target_id),
                    reason=f"SentriX anti-nuke V55 : annulation du nuke de {actor_id}",
                )
                result["unbanned"] += 1
                handled_ids.add(int(row["id"]))
            except discord.NotFound:
                handled_ids.add(int(row["id"]))
            except (discord.Forbidden, discord.HTTPException):
                result["failed"] += 1

        # 07/12/2026 : 300 salons du raid supprimés un par un prenaient des minutes.
        # Chaque salon a sa propre limite Discord : jusqu'à 8 suppressions à la fois.
        limite = asyncio.Semaphore(SUPPRESSIONS_PARALLELES)

        async def supprimer_salon(row, payload):
            target_id = int(row["target_id"] or payload.get("id") or 0)
            channel = guild.get_channel(target_id)
            if channel is None:
                handled_ids.add(int(row["id"]))
                return
            async with limite:
                try:
                    await channel.delete(reason=f"SentriX anti-nuke V55 : salon créé par le nuker {actor_id}")
                    result["channels_deleted"] += 1
                    handled_ids.add(int(row["id"]))
                except (discord.Forbidden, discord.HTTPException):
                    result["failed"] += 1

        await asyncio.gather(*(
            supprimer_salon(row, payload) for row, payload in parsed if row["action_type"] == "channel_create"
        ))
        for row, payload in parsed:
            if row["action_type"] == "role_create":
                target_id = int(row["target_id"] or payload.get("id") or 0)
                role = guild.get_role(target_id)
                if role is None:
                    handled_ids.add(int(row["id"]))
                    continue
                if role.managed or role.is_default():
                    handled_ids.add(int(row["id"]))
                    continue
                try:
                    await role.delete(reason=f"SentriX anti-nuke V55 : rôle créé par le nuker {actor_id}")
                    result["roles_deleted"] += 1
                    handled_ids.add(int(row["id"]))
                except (discord.Forbidden, discord.HTTPException):
                    result["failed"] += 1

        # Salons d'abord (04/12/2026 : on voyait les permissions revenir avant les salons) ;
        # la réconciliation remet ensuite les permissions des rôles recréés.
        channel_deletes = [(row, payload) for row, payload in parsed if row["action_type"] == "channel_delete"]
        channel_deletes.sort(
            key=lambda item: (
                0 if item[1].get("kind") == "category" else 1,
                int(item[1].get("position") or 0),
            )
        )
        for row, payload in channel_deletes:
            old_id = int(row["target_id"] or payload.get("id") or 0)
            deja_recree = old_id in channel_map  # par le filet : ne compte pas deux fois
            restored = await self._restore_deleted_channel(
                guild, channel_snapshots.get(old_id, payload), channel_map, role_map
            )
            if restored is not None:
                result["channels_restored"] += 0 if deja_recree else 1
                handled_ids.add(int(row["id"]))
            else:
                result["failed"] += 1

        role_deletes = [(row, payload) for row, payload in parsed if row["action_type"] == "role_delete"]
        role_deletes.sort(key=lambda item: int(item[1].get("position") or 0))
        for row, payload in role_deletes:
            if bool(payload.get("managed")):
                handled_ids.add(int(row["id"]))
                continue
            restored = await self._restore_role(guild, payload, role_map)
            if restored is not None:
                result["roles_restored"] += 1
                handled_ids.add(int(row["id"]))
            else:
                result["failed"] += 1

        for row, payload in reversed(parsed):
            if row["action_type"] == "role_update":
                if await self._restore_role_state(guild, payload, role_map):
                    result["roles_reverted"] += 1
                    handled_ids.add(int(row["id"]))
                else:
                    result["failed"] += 1
            elif row["action_type"] == "channel_update":
                nom_audit = (noms_audit or {}).get(int(row["target_id"] or 0))
                if nom_audit:
                    payload = {**payload, "name": nom_audit}
                if await self._restore_channel_state(guild, payload, channel_map, role_map):
                    result["channels_reverted"] += 1
                    handled_ids.add(int(row["id"]))
                else:
                    result["failed"] += 1

        if handled_ids:
            ids = sorted(handled_ids)
            placeholders = ",".join("?" for _ in ids)
            await self.bot.db.execute(
                f"UPDATE {_TABLE} SET handled = 1 WHERE id IN ({placeholders})",
                tuple(ids),
            )
        return result

    async def _reconcile_restored_channels(
        self,
        guild: discord.Guild,
        channel_map: dict[int, discord.abc.GuildChannel],
        role_map: dict[int, discord.Role],
        channel_snapshots: dict[int, dict[str, Any]],
    ) -> None:
        # 12/12/2026 : « tiki brr n'a pas remis les salons dans leur catégorie ».
        # Supprimer une catégorie sort ses salons à la racine ; supprimés ensuite,
        # leur instantané dit « aucune catégorie » et ils revenaient à la racine.
        # La catégorie, elle, a noté ses enfants (child_ids) : c'est la référence.
        parents = {
            int(enfant): int(ancien_parent)
            for ancien_parent, instantane in channel_snapshots.items()
            if instantane.get("kind") == "category"
            for enfant in instantane.get("child_ids") or []
        }
        for old_id, snapshot in sorted(
            channel_snapshots.items(), key=lambda item: int(item[1].get("position") or 0)
        ):
            channel = channel_map.get(old_id)
            if channel is None:
                continue
            if not snapshot.get("category_id") and old_id in parents:
                snapshot = dict(snapshot, category_id=parents[old_id])
            await self._restore_channel_state(guild, snapshot, channel_map, role_map)
        # Enfants jamais supprimés, seulement sortis de leur catégorie par sa suppression.
        for enfant_id, parent_id in parents.items():
            if enfant_id in channel_snapshots:
                continue
            enfant = channel_map.get(enfant_id) or guild.get_channel(enfant_id)
            categorie = channel_map.get(parent_id) or guild.get_channel(parent_id)
            if (
                enfant is None
                or not isinstance(categorie, discord.CategoryChannel)
                or getattr(enfant, "category_id", None) is not None
            ):
                continue
            try:
                await enfant.edit(
                    category=categorie,
                    reason="SentriX anti-nuke V55 : salon remis dans sa catégorie restaurée",
                )
            except (discord.Forbidden, discord.HTTPException):
                logger.warning("Anti-nuke V55 : salon %s non remis dans sa catégorie.", enfant_id)

    async def _send_summary(
        self,
        guild: discord.Guild,
        actor_id: int,
        reason: str,
        result: dict[str, int],
    ) -> None:
        automod = self.bot.get_cog("Automod")
        if automod is None:
            return
        key = (guild.id, int(actor_id))
        now = time.monotonic()
        if now - self._last_summary.get(key, 0.0) < PUNISH_COOLDOWN_SECONDS:
            return
        self._last_summary[key] = now
        noter = getattr(automod, "noter_rapport_raid", None)
        if callable(noter):
            # 12/12/2026 : dans le rapport de raid unique, plus une carte par auteur.
            noter(
                guild,
                f"Restauration terminée ({reason}) : {result['channels_restored']} salon(s) et "
                f"{result['roles_restored']} rôle(s) recréés, {result['channels_deleted']} salon(s) du raid "
                f"retirés, {result['failed']} échec(s)",
                compte=int(actor_id), echec=bool(result["failed"]), bilan=result,
            )
            return
        try:
            e = embeds.log_entry(
                "ANTI-NUKE V55 — restauration terminée",
                discord.Color.orange(),
                cible=guild.get_member(actor_id) or actor_id,
                cible_label="Auteur détecté",
                raison=reason,
                extra={
                    "Salons recréés": str(result["channels_restored"]),
                    "Rôles recréés": str(result["roles_restored"]),
                    "Victimes débannies": str(result["unbanned"]),
                    "Salons malveillants retirés": str(result["channels_deleted"]),
                    "Rôles malveillants retirés": str(result["roles_deleted"]),
                    "Configurations restaurées": str(result["channels_reverted"] + result["roles_reverted"]),
                    "Échecs restant à retenter": str(result["failed"]),
                },
            )
            await automod.log_action(guild, e)
        except Exception:
            logger.exception("Anti-nuke V55: impossible d'envoyer le résumé de restauration.")

    async def _balayage_audit(
        self,
        guild: discord.Guild,
        actor_id: int,
        depuis: int,
        channel_map: dict[int, discord.abc.GuildChannel],
        noms_audit: dict[int, str] | None = None,
        ecrasements: dict[tuple[int, int], dict[str, tuple]] | None = None,
    ) -> dict[str, int]:
        """Après la sanction : salons créés ou renommés par l'auteur, lus dans l'audit log.

        04/12/2026 : pendant la rafale, Discord répond 429 aux lectures de
        l'audit log ; ces actions n'étaient jamais attribuées et les salons
        « saturn on top » restaient. Une fois l'auteur sanctionné, une seule
        lecture filtrée sur lui suffit.
        """
        bilan = {"channels_deleted": 0, "channels_reverted": 0, "failed": 0}
        recrees = {int(getattr(objet, "id", 0)) for objet in channel_map.values()}
        apres = datetime.fromtimestamp(depuis - 5, tz=timezone.utc)
        # Noms d'origine gardés pour tout l'incident : les passes de rollback
        # suivantes ne doivent pas remettre un nom intermédiaire (Codex, PR 755).
        noms = noms_audit if noms_audit is not None else {}
        raison = f"SentriX anti-nuke V55 : action du nuker {actor_id}"
        crees: list[discord.abc.GuildChannel] = []
        try:
            # Avec ``after``, du plus ancien au plus récent : le premier renommage porte le nom d'origine.
            async for entry in guild.audit_logs(limit=300, user=discord.Object(id=actor_id), after=apres):
                cible = int(getattr(entry.target, "id", 0) or 0)
                if not cible or cible in recrees:
                    continue
                if entry.action == discord.AuditLogAction.channel_create:
                    salon = guild.get_channel(cible)
                    if salon is not None:
                        crees.append(salon)
                elif entry.action == discord.AuditLogAction.channel_update:
                    nom = getattr(entry.before, "name", None)
                    if nom:
                        noms.setdefault(cible, str(nom))
                elif ecrasements is not None and entry.action in (
                    discord.AuditLogAction.overwrite_create,
                    discord.AuditLogAction.overwrite_update,
                    discord.AuditLogAction.overwrite_delete,
                ):
                    # Permissions d'un salon : l'état d'avant la PREMIÈRE modification
                    # de l'auteur (05/12/2026 : 3 salons gardaient celles du raid).
                    visee = int(getattr(entry.extra, "id", 0) or 0)
                    if not visee:
                        continue
                    # Chaque champ garde sa valeur d'avant sa PREMIÈRE modification,
                    # tous auteurs de l'incident confondus (Codex, PR 756) : une
                    # entrée d'audit ne porte que les champs changés.
                    quand = getattr(entry, "created_at", None) or datetime.max.replace(tzinfo=timezone.utc)
                    plan = ecrasements.setdefault((cible, visee), {})
                    if entry.action == discord.AuditLogAction.overwrite_create:
                        champs = {"absent": True}  # n'existait pas : à retirer
                    else:
                        champs = {
                            c: getattr(entry.before, c)
                            for c in ("allow", "deny")
                            if getattr(entry.before, c, None) is not None
                        }
                    for champ, valeur in champs.items():
                        if champ not in plan or quand < plan[champ][0]:
                            plan[champ] = (quand, valeur)
        except discord.HTTPException:
            logger.warning("Anti-nuke V55 : audit log illisible après sanction sur %s.", guild.id, exc_info=True)
        # 30/12/2026 : un par un, près de 30 s passaient avant de recréer les vrais salons.
        limite = asyncio.Semaphore(SUPPRESSIONS_PARALLELES)

        async def supprimer(salon):
            async with limite:
                try:
                    await salon.delete(reason=raison)
                    bilan["channels_deleted"] += 1
                except discord.HTTPException:
                    bilan["failed"] += 1

        await asyncio.gather(*map(supprimer, crees))
        for cible, nom in noms.items():
            salon = guild.get_channel(cible)
            if salon is None or salon.name == nom:
                continue
            try:
                await salon.edit(name=nom, reason=raison)
                bilan["channels_reverted"] += 1
            except discord.HTTPException:
                bilan["failed"] += 1
        return bilan

    async def _supprimer_evenements(self, guild: discord.Guild, actor_id: int, depuis: int) -> None:
        """30/12/2026 : l'événement « wrecked by… » du raideur restait affiché après le raid."""
        for evenement in list(guild.scheduled_events):
            if evenement.creator_id != actor_id:
                continue
            try:
                # Compte volé d'un vrai admin : ses événements d'avant l'attaque restent.
                cree = discord.utils.snowflake_time(evenement.id).timestamp()
                if not getattr(evenement.creator, "bot", False) and cree < depuis:
                    continue
                await evenement.delete(reason=f"SentriX anti-nuke V55 : événement du nuker {actor_id}")
            except Exception as exc:  # noqa: BLE001 — jamais au prix de la restauration des salons
                logger.warning("Anti-nuke V55 : événement %s non supprimé sur %s : %s", evenement.id, guild.id, exc)

    async def _appliquer_ecrasements(
        self, guild: discord.Guild, ecrasements: dict[tuple[int, int], dict[str, tuple]],
        channel_map: dict[int, discord.abc.GuildChannel] | None = None,
        role_map: dict[int, discord.Role] | None = None,
    ) -> dict[str, int]:
        """Remet les permissions de salon relues dans l'audit log, en dernier :
        rien ne repasse derrière avec un état intermédiaire."""
        bilan = {"channels_reverted": 0, "failed": 0}
        raison = "SentriX anti-nuke V55 : permissions du salon d'avant le raid"
        for (salon_id, visee_id), plan in ecrasements.items():
            # Salon ouvert par le raideur PUIS supprimé : son instantané de suppression porte
            # les permissions du raid ; on corrige aussi le salon recréé (revue de sécurité, 13/12/2026).
            salon = guild.get_channel(salon_id) or (channel_map or {}).get(salon_id)
            visee = guild.get_role(visee_id) or (role_map or {}).get(visee_id) or guild.get_member(visee_id)
            if salon is None or visee is None or not plan:
                continue
            premier = min(t for t, _v in plan.values())
            if "absent" in plan and plan["absent"][0] <= premier:
                ecrasement = None
            else:
                # Un champ jamais modifié garde sa valeur actuelle (sinon : vidé à tort).
                actuel = (None, None) if "allow" in plan and "deny" in plan else salon.overwrites_for(visee).pair()
                allow = plan["allow"][1] if "allow" in plan else actuel[0]
                deny = plan["deny"][1] if "deny" in plan else actuel[1]
                ecrasement = discord.PermissionOverwrite.from_pair(allow, deny)
            try:
                await salon.set_permissions(visee, overwrite=ecrasement, reason=raison)
                bilan["channels_reverted"] += 1
            except discord.HTTPException:
                bilan["failed"] += 1
        return bilan

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if payload.channel_id in self._etat_coffre or payload.message_id in self._etat_coffre:
            await coffre_messages.marquer_supprimes(self.bot.db, [payload.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        suivi = payload.channel_id in self._etat_coffre
        await coffre_messages.marquer_supprimes(
            self.bot.db, [m for m in payload.message_ids if suivi or m in self._etat_coffre]
        )

    async def _republier_messages(self, guild, salons, roles, avant: float, auteur: int) -> None:
        """Règlement, annonces et panneaux : repostés, réenregistrés, puis rebranchés."""
        nouveaux = await coffre_messages.republier(
            self.bot, guild, salons, roles=roles, avant=avant,
            # Tous les sanctionnés du moment, pas seulement celui de cette restauration.
            auteurs={auteur} | {a for (g, a), t in self._sanctionnes.items()
                                if g == guild.id and time.monotonic() - t < coffre_messages.SUSPECT_S},
        )
        if nouveaux:
            # Suivis dès maintenant : retirés par le staff avant la prochaine copie, ils ne reviennent pas.
            for ident in (*salons.values(), *nouveaux.values()):
                self._etat_coffre.setdefault(int(ident), (None, 0))
            await remapper_salons_config(self.bot.db, guild.id, nouveaux, suffixes=("message_id",))
            logger.info("Messages repostés sur %s : %s.", guild.id, len(nouveaux))
        if not nouveaux and not roles:
            return
        # Les vues liées à un message précis se rebranchent avec les fonctions du démarrage.
        from cogs import economy_panel_builder, rolepanel_notifications
        import sentrix_regression_runtime

        await rolepanel_notifications._restore_saved_views(self.bot, guild.id)
        await sentrix_regression_runtime._restore_dropdown_views(self.bot)
        await economy_panel_builder.restore_activity_panels(self.bot)
        plateforme = self.bot.get_cog("PlatformV4")
        if plateforme is not None:
            plateforme._ready_views = False
            await plateforme._restore_persistent_views()
        await coffre_messages.suivre_panneaux(self.bot, guild, {**roles, **salons}, set(nouveaux.values()))

    async def _reconfigurer_apres_raid(
        self, guild: discord.Guild, salons_recrees: dict[int, int], *,
        roles_recrees: dict[int, int] | None = None, avant: float = 0, auteur: int = 0,
    ) -> None:
        """Réglages vers les salons et rôles recréés, messages repostés, puis panels republiés."""
        # C'est SentriX qui écrit, même si un admin est à l'origine de l'appel.
        sentrix_trace.ACTOR.set(None)
        verrous = self.__dict__.setdefault("_verrous_reconfig", defaultdict(asyncio.Lock))
        # Deux bots sanctionnés ensemble : sans verrou, deux republications en parallèle
        # postaient chaque panel deux fois.
        async with verrous[guild.id]:
            try:
                await remapper_salons_config(self.bot.db, guild.id, salons_recrees)
            except Exception:
                logger.warning("Réglages non suivis après le raid sur %s.", guild.id, exc_info=True)
                return
            if roles_recrees:
                await remapper_roles_config(self.bot.db, guild.id, roles_recrees)
            # Avant les panels : ceux-là retrouvent leur message par son nouvel identifiant.
            try:
                await self._republier_messages(guild, salons_recrees, roles_recrees or {}, avant, auteur)
            except Exception:
                logger.warning("Messages non repostés sur %s.", guild.id, exc_info=True)
            # Les salons de logs gardés en mémoire pointeraient encore vers les anciens IDs.
            from utils import log_service
            log_service.invalidate_log_config(guild.id)
            tickets = self.bot.get_cog("PanelsRefresh")
            if tickets is not None:
                try:
                    await tickets.refresh_guild(guild, published_only=True)
                except Exception:
                    logger.warning("Panels tickets non republiés sur %s.", guild.id, exc_info=True)
            verification = self.bot.get_cog("HoneypotVerification")
            if verification is not None and hasattr(verification, "refresh_existing_panels"):
                try:
                    await verification.refresh_existing_panels(guild)
                except Exception:
                    logger.warning("Panel de vérification non republié sur %s.", guild.id, exc_info=True)

    async def restore_burst(
        self, guild: discord.Guild, actor_id: int, reason: str, *, depuis: int | None = None
    ) -> dict[str, int]:
        """``depuis`` (epoch) : début d'un incident dont la restauration a été différée."""
        # 04/12/2026 : un verrou PAR SERVEUR, plus par auteur. Deux bots de raid
        # sanctionnés ensemble lançaient deux restaurations en parallèle ; leurs
        # filets lisaient la même empreinte avant que l'un l'oublie, et chaque
        # salon manquant était recréé deux fois (« Salons vocaux » en double).
        # Fenêtre figée AVANT d'attendre le verrou (Codex, PR 754) : une
        # restauration en file derrière une longue autre gardait sinon une
        # fenêtre de 180 s recalculée trop tard, et perdait ses dégâts.
        if depuis is None:
            depuis = int(time.time()) - DAMAGE_WINDOW_SECONDS
        # Noté AVANT le verrou : deux raideurs ensemble, la première restauration connaît les deux.
        self.__dict__.setdefault("_sanctionnes", {})[(int(guild.id), int(actor_id))] = time.monotonic()
        lock = self._restore_locks[guild.id]
        async with lock:
            total = {
                "unbanned": 0,
                "channels_restored": 0,
                "channels_deleted": 0,
                "channels_reverted": 0,
                "roles_restored": 0,
                "roles_deleted": 0,
                "roles_reverted": 0,
                "failed": 0,
            }
            # Correspondances ancien ID → objet recréé, partagées par toutes les
            # restaurations d'un même incident (auteurs multiples, rattrapages) :
            # sans elles, le filet empreinte recréait une seconde fois ce qu'une
            # passe précédente avait déjà restauré (Codex, PR 754).
            carte = self._cartes_incident.get(guild.id)
            if carte is None or time.monotonic() - carte[0] > _CARTE_INCIDENT_S:
                carte = (time.monotonic(), {}, {}, {}, {}, {}, {})
            (debut_incident, channel_map, role_map, channel_snapshots, etats_initiaux, noms_audit,
             ecrasements) = carte
            # Un objet recréé puis supprimé depuis ne doit plus masquer l'ancien ID
            # au filet : sinon il ne serait jamais recréé.
            for ancien, objet in list(channel_map.items()):
                if guild.get_channel(getattr(objet, "id", 0)) is None:
                    channel_map.pop(ancien, None)
                    channel_snapshots.pop(ancien, None)
            for ancien, objet in list(role_map.items()):
                if guild.get_role(getattr(objet, "id", 0)) is None:
                    role_map.pop(ancien, None)

            logger.warning("Anti-nuke V55 : restauration commencée guild=%s actor=%s.", guild.id, actor_id)
            balayage = self._balayage_audit(guild, int(actor_id), depuis, channel_map, noms_audit, ecrasements)

            # 05/12/2026 (5e test) : un audit log en 429 privait les passes des
            # suppressions de salons ; seul le filet final les recréait, 2 min après
            # les permissions. L'empreinte ne dépend pas de l'audit log : salons d'abord.
            # Sans doublon : chaque passe consulte channel_map avant de recréer. La
            # réconciliation finale réapplique l'état d'avant le raid (empreinte, premier
            # « avant » de modification), pas celui de la suppression (13/12/2026).
            # Salons seulement : un rôle recréé depuis l'empreinte masquerait son
            # instantané de suppression, que rien ne réappliquerait (Codex, PR 759).
            recreation = self._restaurer_depuis_empreinte(
                guild, channel_map, role_map, channel_snapshots, roles_aussi=False
            )
            menage = self._supprimer_evenements(guild, int(actor_id), depuis)
            if len(guild.channels) < SALONS_AVANT_PLEIN:
                # 30/12/2026 : les vrais salons reviennent pendant que ceux du raid partent.
                bilans = await asyncio.gather(balayage, recreation, menage)
            else:
                # Discord refuse au-delà de 500 salons : il faut d'abord faire de la place.
                bilans = [await balayage, await recreation, await menage]
            for bilan in bilans:
                for champ, valeur in (bilan or {}).items():
                    total[champ] = total.get(champ, 0) + valeur

            for delay in RESTORE_DRAIN_DELAYS:
                await asyncio.sleep(delay)
                current = await self._rollback_once(
                    guild,
                    int(actor_id),
                    channel_map,
                    role_map,
                    channel_snapshots,
                    depuis=depuis,
                    etats_initiaux=etats_initiaux,
                    noms_audit=noms_audit,
                )
                for field in total:
                    total[field] += int(current.get(field, 0))

            await self._reconcile_restored_channels(guild, channel_map, role_map, channel_snapshots)

            filet = await self._restaurer_depuis_empreinte(
                guild, channel_map, role_map, channel_snapshots
            )
            for champ, valeur in filet.items():
                total[champ] = total.get(champ, 0) + valeur
            # Un événement publié juste avant le ban peut arriver pendant la restauration.
            await self._supprimer_evenements(guild, int(actor_id), depuis)
            # Après le filet, dont la réconciliation réapplique les instantanés de suppression.
            for champ, valeur in (await self._appliquer_ecrasements(
                guild, ecrasements, channel_map, role_map
            )).items():
                total[champ] += valeur

            cutoff = depuis if depuis is not None else int(time.time()) - DAMAGE_WINDOW_SECONDS
            try:
                row = await self.bot.db.fetchone(
                    f"SELECT COUNT(*) AS n FROM {_TABLE} "
                    "WHERE guild_id = ? AND actor_id = ? AND handled = 0 AND created_at >= ?",
                    (guild.id, int(actor_id), cutoff),
                )
                remaining = int(row["n"] if row else 0)
                total["failed"] = max(total["failed"], remaining)
            except Exception:
                logger.warning("Étape non critique ignorée dans restore_burst", exc_info=True)

            try:
                await empreinte_serveur.remplacer_ids(
                    self.bot.db,
                    guild.id,
                    {
                        ancien: int(objet.id)
                        for carte_ids in (channel_map, role_map)
                        for ancien, objet in carte_ids.items()
                    },
                )
            except Exception:
                logger.warning(
                    "Empreinte : IDs recréés non reportés sur %s, un second raid "
                    "pourrait ne pas les restaurer.", guild.id, exc_info=True,
                )
            salons_recrees = {
                int(ancien): int(objet.id) for ancien, objet in channel_map.items()
                if isinstance(getattr(objet, "id", None), int) and int(ancien) != objet.id
            }
            roles_recrees = {
                int(ancien): int(objet.id) for ancien, objet in role_map.items()
                if isinstance(getattr(objet, "id", None), int) and int(ancien) != objet.id
            }
            if salons_recrees or roles_recrees:
                # Hors du verrou : les panels se republient pendant que le raid suivant se restaure.
                taches = self.__dict__.setdefault("_taches_reconfig", set())
                tache = asyncio.create_task(self._reconfigurer_apres_raid(
                    guild, salons_recrees, roles_recrees=roles_recrees, avant=depuis, auteur=int(actor_id),
                ))
                taches.add(tache)
                tache.add_done_callback(taches.discard)
            await self._send_summary(guild, int(actor_id), reason, total)
            self._restaures_recemment[(int(guild.id), int(actor_id))] = time.monotonic()
            # Début d'incident conservé : la carte expire vraiment 10 min après.
            self._cartes_incident[guild.id] = (
                debut_incident, channel_map, role_map, channel_snapshots, etats_initiaux, noms_audit,
                ecrasements,
            )
            return total


#: Fin du nom des colonnes à faire suivre. ``_ids`` et ``_json`` : une liste rangée en texte.
SALONS = ("channel_id", "category_id", "_channel", "_category", "channel_ids", "channel_ids_json")
ROLES = ("role_id", "_role", "autorole", "role_ids", "role_ids_json", "roles_json", "mappings_json")


async def remapper_roles_config(db, guild_id: int, correspondances: dict[int, int]) -> None:
    """30/12/2026 : réglages et panneaux suivent aussi les RÔLES recréés après un raid."""
    await remapper_salons_config(db, guild_id, correspondances, suffixes=ROLES, sans_serveur=True)


async def remapper_salons_config(
    db, guild_id: int, correspondances: dict[int, int], *,
    suffixes: tuple[str, ...] = SALONS, sans_serveur: bool = False,
) -> int:
    """Fait suivre aux réglages SentriX les salons recréés après un raid (06/12/2026).

    Toute colonne ``*channel_id`` / ``*category_id`` (ou ``*_channel`` / ``*_category``,
    anciens réglages comme ``welcome_channel`` — Codex, PR 761) d'une table qui a ``guild_id``
    passe de l'ancien ID au nouveau : panels, logs, bienvenue, etc. retrouvent leur salon.
    shortcut: l'historique (anciens logs) suit aussi le nouveau salon, et un objet JSON de
    réglages (``config_json``) n'est pas suivi ; à affiner si un module y range ses salons.
    """
    corr = coffre_messages.destinations(correspondances)
    if not corr:
        return 0
    colonnes = 0
    for table in await db.fetchall("SELECT name FROM sqlite_master WHERE type='table'"):
        nom = str(table["name"])
        if nom in (_TABLE, empreinte_serveur.TABLE, coffre_messages.TABLE) or not nom.replace("_", "").isalnum():
            continue
        types = {str(c["name"]): str(c["type"] or "").upper() for c in await db.fetchall(f"PRAGMA table_info({nom})")}
        # ``sans_serveur`` : un ID Discord est unique, les choix d'un menu n'ont pas de guild_id.
        if "guild_id" not in types and not sans_serveur:
            continue
        def conv(colonne):
            return str if ("CHAR" in types[colonne] or "TEXT" in types[colonne]) else int
        for col in types:
            if not col.isidentifier() or not col.endswith(suffixes):
                continue
            c = conv(col)
            if col.endswith(("_ids", "_json")):
                if c is int:
                    continue
                filtre, serveur = ("guild_id = ? AND ", (conv("guild_id")(guild_id),)) if "guild_id" in types else ("", ())
                try:
                    for ancien, nouveau in corr.items():
                        await db.execute(
                            f"UPDATE {nom} SET {col} = REPLACE({col}, ?, ?) WHERE {filtre}{col} LIKE ?",
                            (str(ancien), str(nouveau), *serveur, f"%{ancien}%"),
                        )
                    colonnes += 1
                except Exception:
                    logger.warning("Liste %s.%s non suivie après le raid sur %s.", nom, col, guild_id, exc_info=True)
                continue
            cas = " ".join("WHEN ? THEN ?" for _ in corr)
            params = [v for a, b in corr.items() for v in (c(a), c(b))]
            filtre = ""
            if "guild_id" in types:
                filtre = "guild_id = ? AND "
                params.append(conv("guild_id")(guild_id))
            params += [c(a) for a in corr]
            try:
                await db.execute(
                    f"UPDATE {nom} SET {col} = CASE {col} {cas} ELSE {col} END "
                    f"WHERE {filtre}{col} IN ({', '.join('?' for _ in corr)})",
                    tuple(params),
                )
                colonnes += 1
            except Exception:
                # Une contrainte d'unicité ou un type inattendu ne bloque pas les autres réglages.
                logger.warning("Réglage %s.%s non suivi après le raid sur %s.", nom, col, guild_id, exc_info=True)
    return colonnes


# 22/11/2026 : _patch_punishment remplaçait AutoMod.punish_nuker (verrou et
# anti-doublon, ban par identifiant, restauration après confinement). Tout cela
# est écrit dans punish_nuker (cogs/automod.py), qui appelle restore_burst.


async def install(bot: commands.Bot) -> None:
    if getattr(bot, "_sentrix_antinuke_emergency_v55", False):
        return
    automod = bot.get_cog("Automod")
    if automod is None:
        return

    await _ensure_table(bot)
    try:
        await empreinte_serveur.installer(bot.db)
        await coffre_messages.installer(bot.db)
    except Exception:
        logger.exception("Empreinte : table indisponible, le filet préventif sera inactif.")
    _patch_audit_actor(bot)
    if bot.get_cog(_COG_NAME) is None:
        await bot.add_cog(AntiNukeEmergencyV55(bot))

    bot._sentrix_antinuke_emergency_v55 = True
    logger.info(
        "Anti-nuke V55 actif : audit robuste, auteur identifié, ban d'abord, restauration totale multi-passes."
    )
