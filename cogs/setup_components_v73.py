"""SentriX V73 — interface Setup Components V2.

Cette couche remplace uniquement le rendu de +setup et /setup. Les réglages, callbacks,
permissions, migrations et moteurs métier restent ceux du Setup final déjà installé
(V66 -> V72). Les contrôles existants sont réutilisés au lieu d'être dupliqués.
"""
from __future__ import annotations

import logging
import types
from typing import Iterable

import discord
from discord.ext import commands

from utils import embeds
from utils import sentrix_panels as panels
from . import setup_control_center as setup_ui
from . import setup_ticket_autoconfig_v72 as v72

# Un panneau de configuration AFFICHE des rôles — « Avertissement → @En prison »,
# « Vérification → @HABITANT ». Sans allowed_mentions explicite, c'est le défaut
# du bot qui s'applique (main.py : roles=True), et chaque rafraîchissement du
# panneau notifiait réellement tous les membres portant ces rôles.
#
# Les pastilles bleues restent : elles sont lisibles et utiles. Seule la
# notification part.
_SANS_PING = discord.AllowedMentions.none()


logger = logging.getLogger("bot.setup-components-v73")

RUNTIME_MARKER = "SentriX Setup Components V2 V73"
# Liseré des conteneurs de +setup et +help, et de dix-neuf autres écrans.
#
# Il valait 0x6D5DFB — le violet. Jayden : « enlève le style bleu violet, je
# veux une couleur simple, pas IA ». Le violet-vers-bleu est le cliché visuel
# qu'on reconnaît au premier coup d'œil, et il tirait toute la surface de
# configuration avec lui.
#
# Même valeur que la structure de la carte de niveau (utils/visual_v5), pour
# que le bot ait UNE palette et non une par module. Un gris très clair se lit
# comme un trait dessiné, pas comme une couleur qui veut dire quelque chose —
# et c'est bien le rôle d'un liseré.
ACCENT = discord.Colour(0xE6E8EC)

CATEGORY_META: dict[str, tuple[str, str, str]] = {
    "moderation": (
        "🛡️",
        "Modération",
        "Rôles staff, sanctions et outils de modération.",
    ),
    "security": (
        "🔒",
        "Sécurité",
        "Anti-spam, anti-raid, anti-liens et protections du serveur.",
    ),
    "tickets": (
        "🎫",
        "Tickets",
        "Panels, types de tickets, support, catégories et journaux.",
    ),
    "welcome": (
        "👋",
        "Bienvenue",
        "Message d’arrivée, salon et rôle d’arrivée choisi.",
    ),
    "goodbye": (
        "🚪",
        "Départs",
        "Message envoyé quand un membre quitte le serveur.",
    ),
    "roles": (
        "🏷️",
        "Rôles",
        "Autorôles, vérification, rôles membres et récompenses.",
    ),
    "logs": (
        "📜",
        "Logs du serveur",
        "Messages, membres, rôles, salons, vocal, tickets et sécurité.",
    ),
    "levels": (
        "🪙",
        "Niveaux & économie",
        "XP, activité, argent, banque, récompenses et boutique.",
    ),
    "notifications": (
        "🔔",
        "Notifications",
        "YouTube, Twitch, TikTok, salons et rôles de notification.",
    ),
    "music": (
        "🎵",
        "Musique",
        "Activer le lecteur, choisir le vocal musique et afficher le panneau dans le chat vocal.",
    ),
    "ai": (
        "🧠",
        "Intelligence artificielle",
        "Assistant SentriX, limites, permissions et génération d’images.",
    ),
    "permissions": (
        "👥",
        "Permissions",
        "Restrictions SentriX sans contourner les permissions Discord.",
    ),
}

# Ordre SentriX : protection -> communauté -> services.
CATEGORY_ORDER = (
    "moderation",
    "security",
    "tickets",
    "welcome",
    "goodbye",
    "roles",
    "logs",
    "levels",
    "notifications",
    "music",
    "ai",
    "permissions",
)

_NAV_LABELS = {"accueil", "actualiser", "fermer", "retour"}


def _plain(value: object) -> str:
    return str(value or "").strip()


def _status_button_text(state: str) -> tuple[str, discord.ButtonStyle]:
    state = _plain(state)
    if "CORRIGER" in state:
        return "À corriger", discord.ButtonStyle.danger
    if "CONFIGURER" in state or "NON CONFIG" in state:
        return "À configurer", discord.ButtonStyle.secondary
    if "INACTIF" in state:
        return "Inactif", discord.ButtonStyle.secondary
    if "ACTIF" in state:
        return "Activé", discord.ButtonStyle.success
    return "État", discord.ButtonStyle.secondary


def _short_state(state: str) -> str:
    # Libellés uniformes du brief V6 (point 7) : Actif, Inactif, Non configuré,
    # En attente, Erreur, Permissions manquantes — la pastille porte la couleur.
    if "PERMISSION" in state:
        return "🟠 Permissions manquantes"
    if "CORRIGER" in state or "ERREUR" in state:
        return "🔴 Erreur"
    if "ATTENTE" in state:
        return "🟡 En attente"
    if "CONFIGURER" in state or "NON CONFIG" in state:
        return "🟠 Non configuré"
    if "INACTIF" in state:
        return "⚪ Inactif"
    if "ACTIF" in state:
        return "🟢 Actif"
    return state or "—"


#: Famille de bannière de ces écrans. « config » est le violet clair de
#: utils/log_banners.COLORS — un domaine, pas un état, comme pour les tickets
#: et la sécurité.
BANNIERE = "config"


def fichier_banniere() -> "discord.File | None":
    """Un fichier NEUF à chaque appel, jamais réutilisé.

    C'est le piège de ce lot : un ``discord.File`` porte un curseur de lecture.
    Une fois envoyé, il est consommé — le réutiliser pour l'édition suivante
    produit une pièce jointe VIDE, donc une bannière cassée, sans la moindre
    erreur pour le signaler. Et ces vues se réaffichent à chaque clic de
    navigation, en vidant leurs pièces jointes (``attachments=[]``) : il faut
    donc en refabriquer une à chaque fois.
    """
    # fichier_de_famille et NON fichier_banniere : le second re-décide la
    # famille à partir du contexte de commande en cours. Hors commande — et une
    # édition de navigation en est hors — il retombe sur « info » et joint
    # banner_info.webp, alors que la galerie référence banner_config.webp. La
    # pièce jointe est alors absente et Discord affiche une image cassée, sans
    # la moindre erreur. Le docstring de fichier_de_famille prévient exactement
    # de ce piège ; mesuré ici avant de le commettre.
    from utils.sentrix_panels import fichier_de_famille

    try:
        return fichier_de_famille(BANNIERE)
    except Exception:
        logger.debug("Bannière %s indisponible pour cet écran.", BANNIERE, exc_info=True)
        return None


def banniere_disponible() -> bool:
    from utils.sentrix_panels import famille_joignable
    return famille_joignable(BANNIERE)


def entete_banniere() -> "discord.ui.MediaGallery | None":
    """La galerie d'en-tête, ou ``None`` si la bannière n'est pas joignable.

    Préférer ``poser_banniere(container)``, qui ne peut pas poser ``None``.
    """
    from utils.premium_log_banners import BANNER_FILENAME

    if not banniere_disponible():
        # Pas d'avertissement quand les bandeaux sont DÉSACTIVÉS : c'est l'état
        # voulu, pas une anomalie. Ne garder l'alerte que pour le cas qui en
        # est une — un bandeau attendu mais introuvable.
        from utils.sentrix_panels import BANDEAUX_ACTIFS

        if BANDEAUX_ACTIFS:
            logger.warning(
                "Bannière %s indisponible : écran servi sans bandeau plutôt que refusé.",
                BANNIERE,
            )
        return None
    galerie = discord.ui.MediaGallery()
    galerie.add_item(media=f"attachment://{BANNER_FILENAME}")
    return galerie


def poser_banniere(container: "discord.ui.Container") -> None:
    """Pose le bandeau en tête de conteneur — ou ne pose rien.

    À utiliser au lieu de ``poser_banniere(container)`` : ce
    dernier poserait ``None`` quand la bannière manque.
    """
    entete = entete_banniere()
    if entete is not None:
        container.add_item(entete)


def pieces_jointes_banniere() -> list:
    """Pour ``attachments=...`` lors d'une réédition de navigation.

    Ces vues se réaffichent à chaque clic en vidant leurs pièces jointes : il
    faut en refabriquer une à chaque fois, parce qu'un ``discord.File`` déjà
    envoyé est consommé et arriverait VIDE.
    """
    if not banniere_disponible():
        return []
    fichier = fichier_banniere()
    return [fichier] if fichier is not None else []


def _banniere_locale(vue) -> bool:
    """La vue affiche-t-elle la bannière jointe ? Sans galerie, joindre le
    fichier quand même l'afficherait en pièce jointe."""
    return any(str(item.media.url).startswith("attachment://") for child in vue.walk_children()
               if isinstance(child, discord.ui.MediaGallery) for item in child.items)


def _banniere_distante(vue) -> bool:
    if not isinstance(vue, discord.ui.LayoutView):
        return False
    medias = [str(item.media.url) for child in vue.walk_children()
              if isinstance(child, discord.ui.MediaGallery) for item in child.items]
    return bool(medias) and all(url.startswith("https://") for url in medias)


def joindre_banniere(kwargs: dict) -> dict:
    """Ajoute ``file=`` aux arguments d'envoi — ou les laisse intacts.

    Tout envoi d'une vue portant un bandeau DOIT passer par ici, sinon la
    galerie référence une pièce jointe absente et Discord refuse le message.
    """
    if not banniere_disponible() or _banniere_distante(kwargs.get("view")):
        return kwargs
    fichier = fichier_banniere()
    if fichier is not None:
        kwargs["file"] = fichier
    return kwargs


def _thumbnail(bot: commands.Bot) -> discord.ui.Thumbnail:
    # display_avatar possède toujours une URL, même si le bot utilise l'avatar Discord par défaut.
    return discord.ui.Thumbnail(str(bot.user.display_avatar.url))


def _summary_from_embed(panel: discord.Embed) -> str:
    """Transforme le dernier rendu V72 en texte Components V2 sans perdre ses informations.

    Minimalisme (Jayden, 28/10/2026) : une ligne « Libellé · valeur » par champ
    court, libellés en casse normale (plus de « **ÉTAT** » en capitales), et
    sans le champ « État » : le bouton d'état de la page le montre déjà.
    """
    lignes: list[str] = []
    # 15/12/2026 : la description de l'ancien panneau répétait celle de l'en-tête
    # (« YouTube, Twitch et TikTok. » sous « YouTube, Twitch, TikTok… ») : retirée.

    def propre(ligne: str) -> str:
        """« ● TOUT EST PRÊT » / « **ACTIF** » → « Tout est prêt » / « Actif »."""
        brut = ligne.strip().removeprefix("● ").strip()
        nu = brut.strip("*")
        if nu.isupper():
            return nu[:1] + nu[1:].lower()
        return brut

    # 15/12/2026 : « Sources indépendantes » et « Navigation des sources » étaient
    # des explications techniques, pas un état : elles chargeaient la page.
    ignored = {"navigation", "état", "etat", "configuration", "sources indépendantes", "navigation des sources"}
    for field in panel.fields:
        name = _plain(field.name)
        value = _plain(field.value)
        if not name or not value or name.casefold() in ignored:
            continue
        libelle = name[:1].upper() + name[1:].lower() if name.isupper() else name
        # Même présentation que l'accueil à onglets : nom en gras, valeur dessous.
        valeur = "\n".join(f"-# {propre(l)}" for l in value.splitlines() if l.strip())
        lignes.append(f"**{libelle}**\n{valeur}")
        if len("\n".join(lignes)) >= 3000:
            break

    text = "\n".join(lignes).strip()
    return text[:3600] if text else "Les réglages de cette catégorie sont disponibles ci-dessous."


def _is_legacy_navigation(item: discord.ui.Item) -> bool:
    # Les couches V69/V70 réservent la ligne 0 au sélecteur de page.
    if getattr(item, "row", None) == 0:
        return True
    if isinstance(item, discord.ui.Button):
        return _plain(item.label).casefold() in _NAV_LABELS
    options = getattr(item, "options", None)
    if options:
        values = {str(option.value) for option in options}
        if "__home__" in values:
            return True
    return False


def _can_move_to_action_row(item: discord.ui.Item) -> bool:
    return isinstance(
        item,
        (
            discord.ui.Button,
            discord.ui.Select,
            discord.ui.ChannelSelect,
            discord.ui.RoleSelect,
            discord.ui.UserSelect,
            discord.ui.MentionableSelect,
        ),
    )


class V73AiLimitsModal(discord.ui.Modal, title="Limites de l’IA"):
    """Remplace le seul modal legacy qui rééditait directement l'ancien embed."""

    def __init__(self, shell: "SentriXSetupV73", values):
        super().__init__(timeout=300)
        self.shell = shell
        get = setup_ui._get
        self.cooldown = discord.ui.TextInput(
            label="Cooldown (secondes)",
            default=str(get(values, "cooldown_seconds", 8)),
            min_length=1,
            max_length=4,
        )
        self.per_minute = discord.ui.TextInput(
            label="Limite par minute",
            default=str(get(values, "per_minute_limit", 5)),
            min_length=1,
            max_length=4,
        )
        self.daily = discord.ui.TextInput(
            label="Limite par jour",
            default=str(get(values, "daily_limit", 50)),
            min_length=1,
            max_length=6,
        )
        self.add_item(self.cooldown)
        self.add_item(self.per_minute)
        self.add_item(self.daily)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            values = [
                max(0, int(self.cooldown.value)),
                max(1, int(self.per_minute.value)),
                max(1, int(self.daily.value)),
            ]
        except ValueError:
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error('Les limites doivent être des nombres entiers.')), ephemere=True)

        backend = self.shell.backend
        await backend.ensure_ai()
        await backend.bot.db.execute(
            "UPDATE ai_settings SET cooldown_seconds = ?, per_minute_limit = ?, daily_limit = ?, "
            "updated_at = strftime('%s','now') WHERE guild_id = ?",
            (*values, backend.guild.id),
        )
        try:
            await backend.audit(interaction.user.id, "ai_limits", "/".join(map(str, values)))
        except Exception:
            logger.debug("Audit ai_limits indisponible", exc_info=True)
        await self.shell.refresh(interaction)


def _proprietaire_de_sentrix(user_id) -> bool:
    try:
        identifiant = int(user_id)
    except (TypeError, ValueError):
        return False
    import config
    from database.db import PRIMARY_CREATOR_ID
    from utils.owner_access import is_bot_owner_id

    return (
        identifiant == PRIMARY_CREATOR_ID
        or identifiant in set(getattr(config, "OWNER_IDS", []) or [])
        or is_bot_owner_id(identifiant)
    )


def peut_configurer(user, guild) -> bool:
    """Propriétaire, administrateur ou « Gérer le serveur » : peut modifier /setup.

    25/11/2026 Jayden : « comme c'est mon bot, je peux configurer SentriX même
    si j'ai pas de perm, mais que les membres ne puissent pas ». Les
    propriétaires de SentriX passent aussi (même liste que le contrôle d'accès
    des commandes, utils/access_matrix : créateur principal et OWNER_IDS).
    """
    if _proprietaire_de_sentrix(getattr(user, "id", None)):
        return True
    if guild is not None and int(getattr(user, "id", 0) or 0) == int(getattr(guild, "owner_id", 0) or 0):
        return True
    perms = getattr(user, "guild_permissions", None)
    return bool(perms is not None and (getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False)))


class SentriXSetupV73(discord.ui.LayoutView):
    """Façade Components V2 au-dessus du Setup final V72."""

    def __init__(self, bot: commands.Bot, guild: discord.Guild, author_id: int):
        super().__init__(timeout=900)
        self.bot = bot
        self.guild = guild
        self.author_id = int(author_id)
        self.page: str | None = None
        self.backend = self._new_backend(None)

    def _new_backend(self, page: str | None):
        backend = setup_ui.SetupView(self.bot, self.guild, self.author_id)
        backend.category = page

        async def refresh_proxy(_backend, interaction: discord.Interaction):
            await self.refresh(interaction)

        # Tous les contrôles hérités appellent owner.refresh(). On les redirige vers
        # la façade V73 pour qu'aucun clic ne ressorte l'ancien embed.
        backend.refresh = types.MethodType(refresh_proxy, backend)
        return backend

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if int(interaction.user.id) != self.author_id:
            await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error('Ce panneau appartient à une autre personne.')), ephemere=True)
            return False
        # 05/11/2026 : /setup s'ouvre pour tout le monde (consultation) ; chaque
        # clic qui configurerait quelque chose exige la permission du staff.
        if not peut_configurer(interaction.user, self.guild):
            await panels.envoyer(
                interaction.response,
                panels.carte_refus(
                    "Vous pouvez consulter la configuration, mais pas la modifier.\n\n"
                    "**Permission Discord requise :** Administrateur ou Gérer le serveur."
                ),
                ephemere=True,
            )
            return False
        return True

    async def prepare(self) -> None:
        await self.rebuild()

    def fichiers(self) -> list[discord.File]:
        """Pièces jointes correspondant exactement à la galerie de cette vue.

        Un fichier neuf est créé à chaque appel : discord.File est consommé après
        un envoi et ne doit jamais être réutilisé.
        """
        return [] if _banniere_distante(self) or not _banniere_locale(self) else pieces_jointes_banniere()

    async def refresh(self, interaction: discord.Interaction) -> None:
        # Les opérations Setup peuvent inclure SQL/API Discord. ACK immédiat pour éviter
        # « L'application ne répond plus », puis réédition du message d'origine.
        if not interaction.response.is_done():
            await interaction.response.defer()
        await self.rebuild()
        # pieces_jointes_banniere consulte la MÊME condition que poser_banniere.
        # Si le bandeau n'a pas été posé, la liste est vide et le message reste
        # valide ; s'il l'a été, le fichier est là. Les deux ne peuvent plus
        # diverger — et une galerie sans sa pièce jointe ne « casse » pas
        # l'image, elle fait REFUSER le message entier par Discord.
        await interaction.edit_original_response(content=None,
            embed=None,
            attachments=[] if _banniere_distante(self) or not _banniere_locale(self) else pieces_jointes_banniere(),
            view=self, allowed_mentions=_SANS_PING)

    async def rebuild(self) -> None:
        self.clear_items()
        if self.page is None:
            await self._build_home()
        else:
            await self._build_page(self.page)
            # 15/12/2026 : pages intérieures sobres (une ligne par réglage, menus
            # derrière « Modifier », ni bannière ni explications). Avant les icônes :
            # elles remplacent le ⚠️ qui signale les phrases à garder. Les sections
            # sont des mini-accueils : elles gardent leur présentation.
            if not str(self.page).startswith("section:"):
                from . import setup_lignes

                for conteneur in [c for c in self.children if isinstance(c, discord.ui.Container)]:
                    setup_lignes.appliquer(self, conteneur)
        # Les écrans de /setup posent leurs TextDisplay et leurs Button
        # directement : la traduction côté Panneau ne les atteignait pas et ils
        # gardaient les emojis Unicode d'origine. Un seul passage ici les couvre
        # tous. Sans pack téléversé, la fonction rend la vue inchangée.
        try:
            from utils import sentrix_emojis

            sentrix_emojis.appliquer_a_la_vue(self)
        except Exception:
            logger.debug("Icônes SentriX non posées sur /setup.", exc_info=True)

    async def _effective_states(self) -> dict[str, str]:
        effective, _statuses = await v72._effective_states(self.backend)
        if effective.get("tickets") != "! À CORRIGER":
            try:
                enabled = "ACTIF" in effective.get("tickets", "")
                if enabled and not await v72.ticket_configuration_ready(self.bot, self.guild):
                    effective["tickets"] = "— À CONFIGURER"
            except Exception:
                logger.debug("État de préparation Tickets V73 indisponible", exc_info=True)
        return effective

    async def _build_home(self) -> None:
        # Le backend final reste la source de vérité pour les états V72.
        self.backend.category = None
        states = await self._effective_states()
        active = sum("ACTIF" in value and "INACTIF" not in value for value in states.values())
        problems = sum("CORRIGER" in value for value in states.values())

        container = discord.ui.Container()
        poser_banniere(container)
        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(
                    "# Configuration de SentriX\n"
                    f"**Bienvenue dans le panneau de configuration de SentriX !** "
                    f"Sélectionnez une catégorie pour configurer les fonctionnalités du bot sur **{self.guild.name}**.\n"
                    f"{active}/{len(CATEGORY_ORDER)} modules actifs"
                    + (f" · {problems} à corriger" if problems else "")
                ),
                accessory=_thumbnail(self.bot),
            )
        )
        for index, key in enumerate(CATEGORY_ORDER):
            emoji, label, description = CATEGORY_META[key]
            state = _short_state(states.get(key, "—"))
            button = discord.ui.Button(label="Configurer", style=discord.ButtonStyle.secondary)

            async def open_page(interaction: discord.Interaction, category=key):
                self.page = category
                self.backend = self._new_backend(category)
                await self.refresh(interaction)

            button.callback = open_page
            container.add_item(
                discord.ui.Section(
                    discord.ui.TextDisplay(
                        f"## {emoji} {label}\n{description}\n**{state}**"
                    ),
                    accessory=button,
                )
            )

            # Deux séparateurs structurants : le rendu reste proche de la référence sans
            # dépasser la limite globale des composants imbriqués.
            if index in {1, 4}:
                container.add_item(discord.ui.Separator())

        refresh = discord.ui.Button(label="Actualiser", style=discord.ButtonStyle.secondary, emoji="🔄")
        close = discord.ui.Button(label="Fermer", style=discord.ButtonStyle.danger)

        async def refresh_home(interaction: discord.Interaction):
            await self.refresh(interaction)

        async def close_home(interaction: discord.Interaction):
            await self._close(interaction)

        refresh.callback = refresh_home
        close.callback = close_home
        container.add_item(discord.ui.ActionRow(refresh, close))
        self.add_item(container)

    async def _build_page(self, page: str) -> None:
        self.backend.category = page
        self.backend.render()
        legacy_panel = await self.backend.build_embed()
        if page == "levels" and getattr(self,"_separate_economy",False):
            for index in reversed(range(len(legacy_panel.fields))):
                if any(word in str(legacy_panel.fields[index].name).casefold() for word in ("économie","monnaie","boutique")):
                    legacy_panel.remove_field(index)
        states = await self._effective_states()
        emoji, label, description = getattr(self,"_category_meta",CATEGORY_META).get(
            page,
            ("⚙️", setup_ui.CATEGORIES.get(page, (page.title(), ""))[0], "Configuration SentriX."),
        )
        state = states.get(page, "—")
        status_label, _style = _status_button_text(state)
        # 15/12/2026 : même présentation que l'accueil à onglets : l'état écrit
        # sous le titre (plus de faux bouton grisé), puis les réglages en lignes.
        container = discord.ui.Container()
        poser_banniere(container)
        container.add_item(discord.ui.TextDisplay(f"# {emoji} {label}\n{description}\n-# {status_label}"))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(_summary_from_embed(legacy_panel)))

        controls = list(self.backend.children)
        movable: list[discord.ui.Item] = []
        for item in controls:
            if page == "levels" and getattr(self,"_separate_economy",False) and any(word in str(getattr(item,"label","")).casefold() for word in ("économie","argent","monnaie")):
                continue
            if _is_legacy_navigation(item):
                continue
            if not _can_move_to_action_row(item):
                logger.warning("Contrôle Setup V73 ignoré car incompatible: %r", item)
                continue
            self.backend.remove_item(item)
            self._normalise_control(page, item)
            movable.append(item)

        if movable:
            container.add_item(discord.ui.Separator())
            self._append_controls(container, movable)
        else:
            container.add_item(discord.ui.Separator())
            container.add_item(discord.ui.TextDisplay("Aucun réglage supplémentaire n’est nécessaire sur cette page."))

        if page == "levels":
            from . import import_data, language_runtime
            english = (await language_runtime.get_language(self.bot, self.guild.id)
                       == language_runtime.LANG_EN)
            import_button = discord.ui.Button(
                label="Import data" if english else "Importer des données",
                style=discord.ButtonStyle.primary,
            )

            async def open_import(interaction: discord.Interaction):
                if not await setup_ui._can_setup(self.bot, interaction.user, interaction.guild):
                    return await interaction.response.send_message(
                        "Manage Server required." if english else "Permission Gérer le serveur requise.",
                        ephemeral=True,
                    )
                await interaction.response.send_modal(
                    import_data.ImportFileModal(self.bot, self.guild.id, interaction.user.id, english)
                )

            import_button.callback = open_import
            await self._annonces_niveau(container, english)
            container.add_item(discord.ui.Separator())
            container.add_item(discord.ui.Section(
                discord.ui.TextDisplay(
                    "**Import from another bot**" if english else "**Importer depuis un autre bot**"
                ),
                accessory=import_button,
            ))

        # La navigation partagée (V74) sait aussi afficher la configuration
        # guidée ; sans elle, l'étape Bienvenue du guide perdait ses boutons.
        partagee = getattr(self, "_add_navigation", None)
        if partagee is not None:
            partagee(container)
            self.add_item(container)
            return

        back = discord.ui.Button(label="Retour", style=discord.ButtonStyle.primary, emoji="↩️")
        refresh = discord.ui.Button(label="Actualiser", style=discord.ButtonStyle.secondary, emoji="🔄")
        close = discord.ui.Button(label="Fermer", style=discord.ButtonStyle.danger)

        async def go_back(interaction: discord.Interaction):
            self.page = None
            self.backend = self._new_backend(None)
            await self.refresh(interaction)

        async def do_refresh(interaction: discord.Interaction):
            await self.refresh(interaction)

        async def do_close(interaction: discord.Interaction):
            await self._close(interaction)

        back.callback = go_back
        refresh.callback = do_refresh
        close.callback = do_close
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.ActionRow(back, refresh, close))
        self.add_item(container)

    async def _annonces_niveau(self, container: discord.ui.Container, english: bool) -> None:
        """Activer la carte de passage de niveau et choisir son fond, comme pour la bienvenue."""
        from utils import event_backgrounds
        from .complete_welcome_setup import FondPersonnaliseModal

        stats = await self.bot.db.get_stats_settings(self.guild.id)
        actif = bool(stats.get("level_announce_enabled") and stats.get("level_announce_opt_in"))
        conf = await self.bot.db.get_guild_config(self.guild.id)
        fond = str((conf["level_image_url"] if conf else None) or "preset:sentrix")

        bouton = discord.ui.Button(
            label=("Turn off" if actif else "Turn on") if english else ("Désactiver" if actif else "Activer"),
            style=discord.ButtonStyle.secondary if actif else discord.ButtonStyle.primary,
        )
        menu = discord.ui.Select(
            # Votre image n'est jamais cochée : Discord n'envoie rien quand on rechoisit l'option cochée.
            placeholder=("Card background: your image" if english else "Fond de la carte : votre image")
            if fond == event_backgrounds.PERSONNALISE else ("Card background" if english else "Fond de la carte"),
            options=[
                discord.SelectOption(label=en if english else fr, value=cle, default=cle == fond)
                for cle, fr, en in (("preset:sentrix", "Fond SentriX", "SentriX background"),
                                    ("preset:dark", "Fond sombre", "Dark background"),
                                    ("preset:gray", "Fond gris", "Gray background"),
                                    ("preset:light", "Fond clair", "Light background"))
            ] + [discord.SelectOption(label="Your image…" if english else "Votre image…",
                                      value=event_backgrounds.PERSONNALISE)],
        )

        async def basculer(interaction: discord.Interaction):
            await self.bot.db.set_stats_settings(
                self.guild.id, {"level_announce_enabled": not actif, "level_announce_opt_in": not actif})
            await self.refresh(interaction)

        async def choisir(interaction: discord.Interaction):
            if menu.values[0] == event_backgrounds.PERSONNALISE:
                self.kind = "level"  # lu par la fenêtre d'envoi
                return await interaction.response.send_modal(FondPersonnaliseModal(self))
            await self.bot.db.set_guild_config(self.guild.id, "level_image_url", menu.values[0])
            await self.refresh(interaction)

        bouton.callback, menu.callback = basculer, choisir
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.Section(
            discord.ui.TextDisplay(
                "**Level-up card**\n-# A message and the member's card at each new level." if english else
                "**Carte de passage de niveau**\n-# Un message et la carte du membre à chaque nouveau niveau."
            ),
            accessory=bouton,
        ))
        container.add_item(discord.ui.ActionRow(menu))

    def _normalise_control(self, page: str, item: discord.ui.Item) -> None:
        if isinstance(item, discord.ui.Button):
            label = _plain(item.label)
            folded = label.casefold()
            if "activer / désactiver" in folded or "activer / desactiver" in folded:
                item.label = "Activer / Désactiver"
            elif folded == "modifier les limites":
                item.label = "Modifier les limites"

            # Le modal IA historique éditait directement un embed ; V73 le remplace afin
            # de rester en Components V2 après validation.
            if page == "ai" and "limite" in folded:
                async def open_ai_limits(interaction: discord.Interaction):
                    await self.backend.ensure_ai()
                    row = await self.bot.db.fetchone(
                        "SELECT cooldown_seconds, per_minute_limit, daily_limit "
                        "FROM ai_settings WHERE guild_id = ?",
                        (self.guild.id,),
                    )
                    await interaction.response.send_modal(V73AiLimitsModal(self, row))

                item.callback = open_ai_limits

    @staticmethod
    def _append_controls(container: discord.ui.Container, items: Iterable[discord.ui.Item]) -> None:
        button_buffer: list[discord.ui.Button] = []

        def flush_buttons() -> None:
            nonlocal button_buffer
            if button_buffer:
                container.add_item(discord.ui.ActionRow(*button_buffer[:5]))
                button_buffer = button_buffer[5:]
                while button_buffer:
                    container.add_item(discord.ui.ActionRow(*button_buffer[:5]))
                    button_buffer = button_buffer[5:]

        for item in items:
            if isinstance(item, discord.ui.Button):
                button_buffer.append(item)
                if len(button_buffer) == 5:
                    flush_buttons()
                continue
            flush_buttons()
            container.add_item(discord.ui.ActionRow(item))
        flush_buttons()

    async def _close(self, interaction: discord.Interaction) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()
        self.clear_items()
        closed = discord.ui.Container(
            discord.ui.TextDisplay(
                "# Configuration fermée\nLe panneau SentriX a été fermé. Relancez `+setup` ou `/setup` pour le rouvrir."
            ),
        )
        self.add_item(closed)
        # pieces_jointes_banniere consulte la MÊME condition que poser_banniere.
        # Si le bandeau n'a pas été posé, la liste est vide et le message reste
        # valide ; s'il l'a été, le fichier est là. Les deux ne peuvent plus
        # diverger — et une galerie sans sa pièce jointe ne « casse » pas
        # l'image, elle fait REFUSER le message entier par Discord.
        await interaction.edit_original_response(content=None,
            embed=None,
            attachments=pieces_jointes_banniere(),
            view=self, allowed_mentions=_SANS_PING)
        self.stop()

    async def on_error(self, interaction: discord.Interaction, error: Exception, item=None) -> None:
        from cogs.final_error_embed_v5 import module_setup_message

        refus = module_setup_message(error)
        if refus is not None:
            # « Activer les tickets » sans catégorie, etc. : dire quoi configurer.
            panel = embeds.warning(refus)
            try:
                if interaction.response.is_done():
                    await panels.envoyer(interaction.followup, panels.depuis_embed(panel), ephemere=True)
                else:
                    await panels.envoyer(interaction.response, panels.depuis_embed(panel), ephemere=True)
            except discord.HTTPException:
                pass
            return
        logger.error("Erreur SentriX Setup V73", exc_info=(type(error), error, error.__traceback__))
        try:
            panel = embeds.error("Une erreur est survenue dans le panneau de configuration SentriX.")
            if interaction.response.is_done():
                await panels.envoyer(interaction.followup, panels.depuis_embed(panel), ephemere=True)
            else:
                await panels.envoyer(interaction.response, panels.depuis_embed(panel), ephemere=True)
        except discord.HTTPException:
            pass


async def _send_setup_v73(self, target):
    guild = getattr(target, "guild", None)
    member = getattr(target, "author", None) or getattr(target, "user", None)
    if guild is None or member is None:  # /setup s'ouvre pour tous (lecture seule)
        return await setup_ui._permission_error(target)

    view = SentriXSetupV73(self.bot, guild, member.id)
    await view.prepare()

    # Un seul transport : panels.envoyer() appelle view.fichiers() et joint
    # banner_config.webp dans le même payload que la galerie.
    return await panels.envoyer(target, view)


def install(bot: commands.Bot) -> None:
    """Installe V73 après V72, sans toucher aux données ni aux callbacks métier."""
    if getattr(bot, "_sentrix_setup_components_v73", False):
        return
    if not hasattr(discord.ui, "LayoutView"):
        raise RuntimeError("SentriX V73 exige discord.py 2.6+ (Components V2).")

    current = setup_ui.OfficialSetup.send_setup
    if not getattr(current, "_sentrix_components_v73", False):
        _send_setup_v73._sentrix_components_v73 = True
        _send_setup_v73._sentrix_previous = current
        setup_ui.OfficialSetup.send_setup = _send_setup_v73

    bot._sentrix_setup_components_v73 = True
    logger.info("%s installé : +setup et /setup utilisent désormais Components V2.", RUNTIME_MARKER)


__all__ = ["SentriXSetupV73", "install"]
