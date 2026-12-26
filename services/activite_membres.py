"""Activité d'un membre par salon et par jour : messages et secondes de vocal.

25/12/2026 : la fiche ``+stats`` ne connaissait que des totaux. Ce journal garde
le détail de 30 jours — jamais le contenu d'un message — et tient aussi le temps
vocal total. Avant lui, les sessions vocales ouvertes étaient jetées à chaque
redémarrage : elles vivent maintenant en mémoire, sont soldées toutes les cinq
minutes et à la fermeture, puis reprises quand le bot est prêt.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta, timezone

import discord

from utils.compteur_groupe import CompteurGroupe

logger = logging.getLogger("bot.activite-membres")

try:
    from zoneinfo import ZoneInfo

    FUSEAU = ZoneInfo("Europe/Paris")
except Exception:  # base de fuseaux absente de l'image
    FUSEAU = timezone.utc

JOURS_CONSERVES = 30
JOURS_AFFICHES = 14
PERIODES = (1, 7, 14)
INTERVALLE_SOLDE = 300.0


def jour_de(ts: float) -> int:
    """Numéro du jour civil (heure de Paris)."""
    return datetime.fromtimestamp(ts, FUSEAU).toordinal()


def debut_du_jour(jour: int) -> float:
    d = date.fromordinal(jour)
    return datetime(d.year, d.month, d.day, tzinfo=FUSEAU).timestamp()


def decouper_par_jour(debut: float, fin: float) -> list[tuple[int, int]]:
    """[(jour, secondes)] : une nuit en vocal compte sur ses deux jours."""
    morceaux = []
    while int(fin) > int(debut):
        jour = jour_de(debut)
        borne = min(fin, debut_du_jour(jour + 1))
        morceaux.append((jour, int(borne) - int(debut)))
        debut = borne
    return morceaux


class JournalActivite:
    def __init__(self, bot) -> None:
        self.bot = bot
        # (serveur, membre) -> (salon, début non encore soldé). Toute modification est
        # synchrone : deux évènements proches ne peuvent pas compter deux fois.
        self._vocal: dict[tuple[int, int], tuple[int, float]] = {}
        self._jours = CompteurGroupe(self._ecrire_jour, intervalle=30.0, nom="activite-jour")
        self._totaux = CompteurGroupe(self._ecrire_total, intervalle=30.0, nom="vocal-total")
        self._tache: asyncio.Task | None = None
        self._purge_faite: int | None = None

    # ------------------------------------------------------------ écriture

    async def _ecrire_jour(self, cle, n: int) -> None:
        guild_id, user_id, channel_id, jour, mesure = cle
        messages, secondes = (n, 0) if mesure == "messages" else (0, n)
        await self.bot.db.execute(
            "INSERT INTO member_activity_daily (guild_id,user_id,channel_id,day,messages,voice_seconds) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(guild_id,user_id,channel_id,day) DO UPDATE SET "
            "messages = member_activity_daily.messages + excluded.messages, "
            "voice_seconds = member_activity_daily.voice_seconds + excluded.voice_seconds",
            (guild_id, user_id, channel_id, jour, messages, secondes),
        )

    async def _ecrire_total(self, cle, n: int) -> None:
        guild_id, user_id = cle
        await self.bot.db.execute(
            "INSERT INTO voice_totals (guild_id, user_id, seconds) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET seconds = voice_totals.seconds + excluded.seconds",
            (guild_id, user_id, n),
        )

    def message(self, guild_id: int, salon, user_id: int) -> None:
        # Un fil compte pour son salon parent.
        salon_id = getattr(salon, "parent_id", None) if isinstance(salon, discord.Thread) else None
        self._jours.ajouter((guild_id, user_id, salon_id or salon.id, jour_de(time.time()), "messages"))

    # ------------------------------------------------------------ vocal

    def _solder(self, cle: tuple[int, int], maintenant: float) -> None:
        salon_id, debut = self._vocal[cle]
        morceaux = decouper_par_jour(debut, maintenant)
        for jour, secondes in morceaux:
            self._jours.ajouter((*cle, salon_id, jour, "vocal"), secondes)
        self._totaux.ajouter(cle, sum(s for _, s in morceaux))
        self._vocal[cle] = (salon_id, maintenant)

    def _arreter(self, cle: tuple[int, int], maintenant: float) -> None:
        if cle in self._vocal:
            self._solder(cle, maintenant)
            del self._vocal[cle]

    @staticmethod
    def _presents(salon, settings: dict) -> set[int]:
        """Membres dont le temps compte dans ce salon, selon les réglages du serveur."""
        afk = salon.guild.afk_channel
        if (afk and salon.id == afk.id) or salon.id in settings.get("voice_ignored_channel_ids", []):
            return set()
        humains = {m.id for m in salon.members if not m.bot}
        return set() if settings.get("voice_ignore_solo") and len(humains) <= 1 else humains

    def suivre(self, salon, settings: dict) -> None:
        """Aligne le suivi sur les membres réellement présents dans ``salon``."""
        maintenant = time.time()
        guild_id = salon.guild.id
        presents = self._presents(salon, settings)
        for user_id in presents:
            cle = (guild_id, user_id)
            if self._vocal.get(cle, (None,))[0] != salon.id:
                self._arreter(cle, maintenant)
                self._vocal[cle] = (salon.id, maintenant)
        for cle, (salon_id, _) in list(self._vocal.items()):
            if salon_id == salon.id and cle[0] == guild_id and cle[1] not in presents:
                self._arreter(cle, maintenant)

    async def reprendre(self) -> None:
        """Bot prêt : repart de la présence réelle, y compris après une reconnexion."""
        for guild in self.bot.guilds:
            try:
                settings = await self.bot.db.get_stats_settings(guild.id)
            except Exception:
                logger.exception("Réglages vocaux illisibles guild=%s", guild.id)
                continue
            salons = [*guild.voice_channels, *guild.stage_channels]
            for salon in salons:
                if salon.members:
                    self.suivre(salon, settings)
            connectes = {m.id for salon in salons for m in salon.members}
            for cle in [c for c in self._vocal if c[0] == guild.id and c[1] not in connectes]:
                self._arreter(cle, time.time())
        logger.info("Suivi vocal repris : %s membre(s) en vocal.", len(self._vocal))
        if self._tache is None or self._tache.done():
            self._tache = asyncio.create_task(self._boucle(), name="sentrix:activite-membres")

    async def _boucle(self) -> None:
        while True:
            try:
                await self.purger()
            except Exception:
                logger.exception("Purge de l'activité impossible")
            await asyncio.sleep(INTERVALLE_SOLDE)
            self.solder_tout()

    def solder_tout(self) -> None:
        maintenant, servis = time.time(), {g.id for g in self.bot.guilds}
        for cle in list(self._vocal):
            # Serveur quitté : plus personne n'y est observé, le suivi s'arrête là.
            (self._solder if cle[0] in servis else self._arreter)(cle, maintenant)

    async def purger(self) -> None:
        jour = jour_de(time.time())
        if self._purge_faite != jour:
            await self.bot.db.execute("DELETE FROM member_activity_daily WHERE day <= ?", (jour - JOURS_CONSERVES,))
            await self.bot.db.execute("DELETE FROM voice_sessions")  # restes de l'ancien suivi, lus par personne
            self._purge_faite = jour

    async def fermer(self) -> None:
        if self._tache is not None:
            self._tache.cancel()
        maintenant, suivis = time.time(), len(self._vocal)
        for cle in list(self._vocal):
            self._arreter(cle, maintenant)
        await self._jours.fermer()
        await self._totaux.fermer()
        logger.info("Suivi vocal soldé à la fermeture : %s membre(s).", suivis)

    async def oublier(self, guild_id: int, user_id: int) -> None:
        """Effacement demandé par le membre, à appeler AVANT les DELETE."""
        cle = (guild_id, user_id)
        if cle in self._vocal:
            self._vocal[cle] = (self._vocal[cle][0], time.time())
        await self._jours.retirer(lambda c: c[:2] == cle)
        await self._totaux.retirer(lambda c: c == cle)
        # Compteurs de messages de Levels et EngagementSuite, regroupés eux aussi.
        for cog in getattr(self.bot, "cogs", {}).values():
            compteur = vars(cog).get("_sentrix_compteur_messages")
            if compteur is not None:
                await compteur.retirer(lambda c: c == cle)

    # ------------------------------------------------------------ lecture

    def vocal_non_ecrit(self, guild_id: int, user_id: int) -> int:
        """Secondes déjà passées en vocal mais pas encore dans ``voice_totals``."""
        cle = (guild_id, user_id)
        attente = self._totaux.en_attente().get(cle, 0)
        if cle in self._vocal:
            attente += max(0, int(time.time()) - int(self._vocal[cle][1]))
        return attente

    async def fiche(self, guild_id: int, user_id: int, periode: int) -> dict:
        """Tout ce que la fiche affiche, en trois lectures."""
        db = self.bot.db
        maintenant = time.time()
        aujourdhui = jour_de(maintenant)
        premier = aujourdhui - JOURS_AFFICHES + 1
        detail: dict[tuple[int, int], list[int]] = {}

        def ajouter(salon_id, jour, messages, secondes):
            if jour >= premier:
                case = detail.setdefault((int(salon_id), int(jour)), [0, 0])
                case[0] += int(messages)
                case[1] += int(secondes)

        for r in await db.fetchall(
            "SELECT channel_id, day, messages, voice_seconds FROM member_activity_daily "
            "WHERE guild_id=? AND user_id=? AND day>=?", (guild_id, user_id, premier),
        ):
            ajouter(r["channel_id"], r["day"], r["messages"], r["voice_seconds"])
        # Ce qui attend en mémoire : « Actualiser » montre l'état du moment.
        for (g, u, salon_id, jour, mesure), n in self._jours.en_attente().items():
            if (g, u) == (guild_id, user_id):
                ajouter(salon_id, jour, *((n, 0) if mesure == "messages" else (0, n)))
        if (guild_id, user_id) in self._vocal:
            salon_id, debut = self._vocal[(guild_id, user_id)]
            for jour, secondes in decouper_par_jour(debut, maintenant):
                ajouter(salon_id, jour, 0, secondes)

        totaux = {p: [0, 0] for p in PERIODES}
        jours = {j: [0, 0] for j in range(premier, aujourdhui + 1)}
        salons: dict[int, list[int]] = {}
        for (salon_id, jour), (messages, secondes) in detail.items():
            for i, n in enumerate((messages, secondes)):
                if jour in jours:
                    jours[jour][i] += n
                for p in PERIODES:
                    if jour > aujourdhui - p:
                        totaux[p][i] += n
                if jour > aujourdhui - periode:
                    salons.setdefault(salon_id, [0, 0])[i] += n

        # Classement : ce qui attend en mémoire compte pour tout le monde, pas seulement ici.
        depuis = aujourdhui - periode + 1
        scores: dict[int, list[int]] = {
            int(r["user_id"]): [int(r["m"] or 0), int(r["v"] or 0)]
            for r in await db.fetchall(
                "SELECT user_id, SUM(messages) AS m, SUM(voice_seconds) AS v FROM member_activity_daily "
                "WHERE guild_id=? AND day>=? GROUP BY user_id", (guild_id, depuis),
            )
        }
        for (g, u, _, jour, mesure), n in self._jours.en_attente().items():
            if g == guild_id and jour >= depuis:
                scores.setdefault(u, [0, 0])[0 if mesure == "messages" else 1] += n
        for (g, u), (_, arrivee) in self._vocal.items():
            if g == guild_id:
                scores.setdefault(u, [0, 0])[1] += sum(
                    s for jour, s in decouper_par_jour(arrivee, maintenant) if jour >= depuis)

        def rang(i: int) -> int | None:
            mien = totaux[periode][i]
            return 1 + sum(s[i] > mien for u, s in scores.items() if u != user_id) if mien else None

        debut = await db.fetchone("SELECT MIN(day) AS d FROM member_activity_daily WHERE guild_id=?", (guild_id,))
        return {
            "periode": periode,
            "totaux": totaux,
            "jours": [(date.fromordinal(j), *v) for j, v in sorted(jours.items())],
            "salons": salons,
            "rang_messages": rang(0),
            "rang_vocal": rang(1),
            "suivi_depuis": date.fromordinal(int(debut["d"]) if debut and debut["d"] else aujourdhui),
            "complet": bool(debut and debut["d"] and int(debut["d"]) <= premier),
        }


def salon_montrable(salon, ou) -> bool:
    """Vrai si tous ceux qui lisent ``ou`` voient aussi ``salon``.

    La fiche est publique : nommer un salon privé en révélerait l'existence.
    """
    if isinstance(ou, discord.Thread):
        ou = ou.parent or ou
    if salon.id == ou.id:
        return True
    guild = salon.guild
    lecture = ou.overwrites
    if salon.overwrites == lecture:
        return True
    # Un refus visant un rôle ou un membre dépend du cumul des rôles de chacun : dans le
    # doute, on tait. Sans lui, voir par UN de ses rôles suffit, d'où le test rôle par rôle.
    if any(r.view_channel is False for c, r in salon.overwrites.items() if c != guild.default_role):
        return False
    for role in guild.roles:  # @everyone compris
        if ou.permissions_for(role).view_channel and not salon.permissions_for(role).view_channel:
            return False
    return all(  # accès donné nommément ici ; membre hors cache : on tait
        isinstance(cible, discord.Member) and salon.permissions_for(cible).view_channel
        for cible, regle in lecture.items()
        if regle.view_channel and cible not in guild.roles
    )


__all__ = ["JournalActivite", "PERIODES", "decouper_par_jour", "jour_de", "salon_montrable"]
