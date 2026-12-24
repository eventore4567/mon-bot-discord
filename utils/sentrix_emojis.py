"""Bibliothèque d'icônes SentriX — résolution centrale et synchronisation.

**Pourquoi des emojis d'APPLICATION et non des emojis de serveur.** SentriX
tourne sur 28 serveurs. Téléverser 119 icônes sur chacun consommerait leurs
emplacements d'emojis, demanderait une permission intrusive, et laisserait les
nouveaux serveurs sans icônes jusqu'à ce que quelqu'un y pense. Un emoji
d'application appartient au bot : il est téléversé UNE fois et s'affiche
partout où SentriX écrit, y compris en message privé.

**Pourquoi un point de résolution unique.** Un emoji personnalisé s'écrit
``<:nom:identifiant>``, et cet identifiant n'existe qu'après le téléversement.
Le coder en dur dans chaque cog le rendrait impossible à régénérer. Ici, le
code appelle ``emoji("ticket_claim")`` et ne connaît jamais d'identifiant.

**Le repli n'est pas optionnel.** Entre le premier démarrage et la fin de la
synchronisation, aucune icône n'existe. Si la résolution échouait, chaque
panneau afficherait ``<:sentrix_ticket:None>``. Toute fonction de ce module
rend donc quelque chose d'affichable, toujours.
"""
from __future__ import annotations

import asyncio
import logging
import pathlib
import re

import discord

logger = logging.getLogger("bot.sentrix-emojis")

RACINE = pathlib.Path(__file__).resolve().parent.parent
DOSSIER = RACINE / "assets" / "sentrix_emojis"

#: Préfixe obligatoire. Il sert de frontière : la politique visuelle interdit
#: les emojis Unicode décoratifs sur les boutons, mais autorise les icônes
#: SentriX. C'est ce préfixe qui permet de distinguer les deux sans ambiguïté.
PREFIXE = "sentrix_"

#: Les seuls noms autorisés à être animés. Jayden : « ne mets pas des
#: animations partout » — une interface qui bouge en permanence fatigue.
#: Une animation ne se justifie que pour un état VIVANT : quelque chose est en
#: cours, ou vient de changer.
from tools.generer_emojis_application_v2 import ANIMES as _ANIMES_VARIANTES

ANIMES_AUTORISES = frozenset({
    "sentrix_loading", "sentrix_scan", "sentrix_live", "sentrix_success",
    "sentrix_alert", "sentrix_lock", "sentrix_unlock", "sentrix_upload",
    "sentrix_download", "sentrix_sync", "sentrix_typing", "sentrix_processing",
    "sentrix_ai", "sentrix_musique", "sentrix_notification",
    # Dessinés par tools/generer_emojis_animes.py plutôt que téléchargés : le
    # trait, la palette et le poids sont maîtrisés, et rien ne dépend d'un CDN.
    # Chaque image est tracée à 4× puis réduite en LANCZOS — sans ce
    # sur-échantillonnage les diagonales sortent crénelées à 128 px, et c'est
    # exactement ce qui faisait « émoji moche ».
    "sentrix_bouclier", "sentrix_valide", "sentrix_croix",
    "sentrix_fleche", "sentrix_chargement", "sentrix_alerte",
}) | _ANIMES_VARIANTES

#: Repli affiché tant que l'icône n'est pas disponible. Volontairement sobre :
#: ce sont des caractères typographiques, pas des emojis colorés, pour que le
#: repli ne contredise pas l'identité qu'il remplace. Un nom absent de cette
#: table rend une chaîne vide, ce qui est toujours préférable à un marqueur
#: cassé.
REPLIS: dict[str, str] = {
    "sentrix_success": "✓",
    "sentrix_verified": "✓",
    "sentrix_error": "✕",
    "sentrix_close": "✕",
    "sentrix_warning": "!",
    "sentrix_alert": "!",
    "sentrix_info": "·",
    "sentrix_loading": "…",
    "sentrix_more": "…",
    "sentrix_return": "←",
    "sentrix_priority": "▲",
}

#: Emojis Unicode que le pack sait remplacer. Construit sur une mesure : ce
#: sont ceux qui reviennent le plus dans les titres, libellés et descriptions
#: du bot. Un emoji absent de cette table garde sa forme Unicode — le
#: remplacement est progressif, et rien ne disparaît faute d'équivalent.
#:
#: Ne s'applique QU'À l'habillage SentriX : un journal qui cite un message
#: supprimé contenant « 🎁 » doit le montrer tel quel, pas le réécrire.
EQUIVALENCES: dict[str, str] = {
    # ------------------------------------------------------------ 23/10/2026
    # Marqueurs d'en-tête des journaux (log_categories.EVENT_EMOJI). Vingt-huit
    # d'entre eux n'avaient AUCUN équivalent déclaré : c'est pour ça que les
    # cartes de journaux gardaient leurs emojis Unicode alors que titres et
    # noms de champs portaient déjà les icônes. Chaque cible existe dans le
    # pack — les emojis sans correspondance honnête (🔗, ➕, ➖) restent en
    # Unicode plutôt que de recevoir une icône qui dit autre chose.
    "📘": "sentrix_channel",     # salon modifié
    "📗": "sentrix_channel",     # salon créé
    "📕": "sentrix_trash",       # salon supprimé
    "🐢": "sentrix_clock",       # mode lent
    "🎙️": "sentrix_voice",
    "🎚️": "sentrix_tools",
    "🎭": "sentrix_role",
    "🗳️": "sentrix_chart",       # sondage
    "😀": "sentrix_image",       # émojis du serveur
    "🙋": "sentrix_user",
    "🚨": "sentrix_alerte",
    "🚫": "sentrix_ban",
    "🛑": "sentrix_error",
    "🧩": "sentrix_tools",
    "🧹": "sentrix_trash",
    "📌": "sentrix_priority",
    "📎": "sentrix_file",
    "📣": "sentrix_notification",
    "💡": "sentrix_info",
    "✨": "sentrix_success",
    "⛔": "sentrix_close",
    "▶️": "sentrix_live",
    "↩️": "sentrix_return",
    "↔️": "sentrix_sync",
    "🔀": "sentrix_sync",
    # Vus sur la carte Configuration de /setup, sans équivalent jusqu'ici.
    "🎵": "sentrix_musique",
    "🎶": "sentrix_musique",
    "🎼": "sentrix_musique",
    "🔔": "sentrix_notification",
    "🔕": "sentrix_notification",
    "🎫": "ticket", "🎟": "ticket", "🎟️": "ticket",
    "🛡": "security", "🛡️": "security",
    "🔨": "ban", "👢": "kick", "🔇": "mute", "🔊": "voice",
    "⚠": "warning", "⚠️": "warning",
    "✅": "success", "☑": "success", "☑️": "success",
    "❌": "error", "✖": "error", "✖️": "error",
    "📝": "note", "✏": "message_edit", "✏️": "message_edit",
    "🗑": "trash", "🗑️": "trash",
    "🔎": "search", "🔍": "search",
    "👁": "eye", "👁️": "eye",
    "👤": "user", "👥": "users",
    "🏆": "trophy", "🎉": "party", "🎁": "gift",
    "💰": "wallet", "🪙": "coin", "💳": "bank",
    "📈": "chart", "📊": "chart",
    "🔄": "sync", "🔁": "sync",
    "💾": "backup", "🗄": "database", "🗄️": "database",
    "🛠": "tools", "🛠️": "tools", "⚙": "settings", "⚙️": "settings",
    "📋": "logs", "📁": "file", "📂": "file", "📄": "file",
    "🔒": "lock", "🔓": "unlock",
    "⏱": "clock", "⏱️": "clock", "🕐": "clock",
    "🎮": "gamepad", "🎲": "dice", "🎰": "slot",
    "🤖": "bot", "🧠": "ai",
    "📬": "ticket_open", "📭": "ticket_close",
    "⭐": "level", "🌟": "level",
    "ℹ": "info", "ℹ️": "info",
    "📥": "member_join", "📤": "member_leave",
    # 28/10/2026 : habillage encore en Unicode, relevé sur le bot booté
    # (+help, +daily, +stats, +remind, +music, +pay). Les pièces de jeu
    # (fruits des machines à sous, cartes, mains du pierre-feuille-ciseaux)
    # restent volontairement en Unicode : ce sont des pièces, pas un décor.
    "👋": "member_join", "📜": "note", "🔥": "level", "🏦": "bank",
    "⏰": "reminder", "⏰️": "reminder", "🎧": "voice", "➕": "more", "💸": "dollar",
    # 28/10/2026 (Jayden : « des emojis simples, pas des emojis normaux ») : les
    # pastilles d'état du setup et des journaux prennent les icônes ANIMÉES
    # dessinées pour SentriX — un état est exactement ce qui justifie une animation.
    "🟢": "valide", "🔴": "croix", "🟠": "alerte", "🟡": "chargement", "⚪": "away",
    "🧭": "fleche", "📨": "message", "🪪": "user",
    # 28/10/2026, balayage des 355 commandes + : habillage hors jeux. Les pièces
    # de jeu (fruits, cartes, barres de vie 🟥🟩, 🚀, ⚡ d'emojiorder…) restent en
    # Unicode : les remplacer changerait le jeu lui-même.
    "🟧": "alerte", "🟨": "chargement", "😴": "away", "🔧": "tools",
    "🏅": "trophy", "🥇": "trophy", "💬": "message", "✍️": "note", "✍": "note",
    "🖥️": "laptop", "🖥": "laptop",
}

#: Version du pack. À incrémenter dès que les FICHIERS changent d'apparence.
#:
#: Sans ce numéro, la synchronisation voit les anciennes icônes « déjà en
#: place » et garde indéfiniment la version précédente : un emoji
#: d'application ne porte ni date ni empreinte, donc rien ne permet de savoir
#: que le fichier local a changé.
VERSION_PACK = 2

#: Icône témoin. Sa présence signifie « ce compte porte déjà cette version ».
#: Elle occupe un emplacement sur 2000 et n'est jamais affichée — c'est le
#: prix d'une migration qui ne se rejoue pas à chaque démarrage.
TEMOIN = f"sentrix_pack_v{VERSION_PACK}"

#: nom -> marquage « <:nom:id> », rempli par synchroniser().
_RESOLUS: dict[str, str] = {}
_SYNCHRONISE = False

# Discord custom/application emoji markup. Generic string slicing inside one
# of these tokens exposes broken text instead of rendering an emoji.
_EMOJI_MARKUP_RE = re.compile(r"<a?:[A-Za-z0-9_]{2,32}:[0-9]{5,}>")

def tronquer(texte: object, limite: int, *, suffixe: str = "…") -> str:
    """Truncate text without splitting a Discord custom emoji markup."""
    valeur = str(texte if texte is not None else "")
    limite = max(0, int(limite))
    if len(valeur) <= limite:
        return valeur
    if limite <= 0:
        return ""

    suffixe = str(suffixe or "")
    if len(suffixe) >= limite:
        return suffixe[:limite]

    cible = limite - len(suffixe)
    coupure = cible
    for match in _EMOJI_MARKUP_RE.finditer(valeur):
        if match.start() < coupure < match.end():
            coupure = match.start()
            break

    rendu = valeur[:coupure].rstrip()
    return (rendu + suffixe)[:limite]


# ---------------------------------------------------------------------------
# Lecture du pack sur disque
# ---------------------------------------------------------------------------

def _normaliser(nom: str) -> str:
    """Accepte « ticket_claim » comme « sentrix_ticket_claim »."""
    nom = str(nom or "").strip().lower()
    if not nom:
        return ""
    return nom if nom.startswith(PREFIXE) else PREFIXE + nom


def fichier(nom: str) -> pathlib.Path | None:
    """Fichier source de l'icône, ou ``None`` si le pack ne la contient pas.

    Le GIF n'est préféré que pour les noms de ``ANIMES_AUTORISES``. Huit
    icônes existent dans les deux formats, et toutes sont des états vivants —
    mais s'en remettre à cette coïncidence rendrait n'importe quel GIF ajouté
    plus tard animé par accident, alors que la consigne est de n'animer que ce
    qui bouge vraiment. La règle est donc écrite, pas déduite.

    Un nom animé sans version statique garde son GIF ; un nom animé AVEC une
    version statique peut y retomber par ``statique()``.
    """
    nom = _normaliser(nom)
    if not nom:
        return None
    ordre = (".gif", ".png") if nom in ANIMES_AUTORISES else (".png", ".gif")
    for extension in ordre:
        chemin = DOSSIER / f"{nom}{extension}"
        if chemin.is_file():
            return chemin
    return None


def statique(nom: str) -> pathlib.Path | None:
    """Version non animée, quand elle existe.

    Sert de repli propre là où une animation serait déplacée — une liste
    longue, un récapitulatif imprimé, un contexte qui n'accepte pas le GIF.
    """
    nom = _normaliser(nom)
    chemin = DOSSIER / f"{nom}.png"
    return chemin if chemin.is_file() else None


def noms_disponibles() -> list[str]:
    """Tous les noms présents dans le pack, triés."""
    if not DOSSIER.is_dir():
        return []
    return sorted({
        p.stem for p in DOSSIER.iterdir()
        if p.suffix.lower() in (".png", ".gif") and p.stem.startswith(PREFIXE)
    })


# ---------------------------------------------------------------------------
# Résolution — ce que le reste du bot utilise
# ---------------------------------------------------------------------------

#: 03/11/2026 (Jayden : « rends tous les emojis animés et colorés ») : chaque icône
#: a une version colorée et animée ``sentrix_c_<nom>`` (tools/generer_emojis_couleur.py),
#: téléversée à côté de l'originale. L'originale garde son nom, donc les anciens
#: messages gardent leurs icônes ; tout nouvel affichage prend la version animée.
PREFIXE_ANIME = "sentrix_c_"


def _resolu(nom: str) -> str | None:
    """Marquage connu pour ``nom`` : la version animée d'abord, sinon l'originale."""
    if nom.startswith(PREFIXE) and not nom.startswith(PREFIXE_ANIME):
        anime = _RESOLUS.get((PREFIXE_ANIME + nom[len(PREFIXE):])[:32])
        if anime:
            return anime
    return _RESOLUS.get(nom)


def emoji(nom: str) -> str:
    """Marquage de l'icône SentriX, ou un repli sobre.

    Rend toujours une chaîne affichable : jamais ``None``, jamais un marqueur
    à moitié formé. Tant que la synchronisation n'a pas eu lieu, c'est le
    repli de ``REPLIS`` — ou une chaîne vide, ce qui ne casse aucun affichage.
    """
    nom = _normaliser(nom)
    resolu = _resolu(nom)
    if resolu:
        return resolu
    return REPLIS.get(nom, "")


def partiel(nom: str) -> discord.PartialEmoji | None:
    """Icône pour un bouton ou une option de menu.

    Discord n'accepte pas de marquage texte à cet endroit : il lui faut un
    objet. Rend ``None`` si l'icône n'est pas disponible, et un bouton sans
    emoji reste parfaitement valide — c'est le repli correct ici.
    """
    nom = _normaliser(nom)
    resolu = _resolu(nom)
    if not resolu:
        return None
    try:
        partiel = discord.PartialEmoji.from_str(resolu)
    except Exception:
        logger.debug("Icône %s non convertible en PartialEmoji.", nom, exc_info=True)
        return None
    # from_str n'échoue PAS sur un marquage malformé : il rend un emoji dont
    # le nom est la chaîne entière et dont l'identifiant est None. Discord
    # refuserait ce bouton, et la cause serait introuvable. Un emoji
    # personnalisé a forcément un identifiant.
    if partiel.id is None:
        logger.debug("Marquage d'icône malformé pour %s : %r", nom, resolu)
        return None
    return partiel


def titre(nom: str, texte: str) -> str:
    """« icône texte », ou « texte » seul quand l'icône manque.

    Évite le défaut classique du repli vide : ``f"{emoji(x)} {t}"`` laisse une
    espace en tête quand l'icône est absente, et tous les titres du panneau se
    retrouvent décalés d'un cran.
    """
    icone = emoji(nom)
    texte = str(texte or "")
    return f"{icone} {texte}".strip() if icone else texte


def traduire(texte: str) -> str:
    """Remplace les emojis Unicode connus par leur icône SentriX.

    À n'appliquer QU'À l'habillage du bot — titres de panneau, titres de
    section, libellés. Jamais au contenu rapporté : un journal qui cite un
    message supprimé doit le montrer tel qu'il était.

    Un emoji sans équivalent, ou dont l'icône n'est pas encore téléversée,
    reste intact. Le texte n'est donc jamais dégradé, seulement enrichi.
    """
    valeur = str(texte or "")
    if not valeur or not _RESOLUS:
        return valeur
    # Les clés les plus longues d'abord : « ⚠️ » contient « ⚠ » suivi d'un
    # sélecteur de variante invisible. Traiter la version courte en premier
    # remplaçait l'emoji et laissait le sélecteur orphelin derrière l'icône.
    for unicode_, nom in sorted(EQUIVALENCES.items(), key=lambda kv: -len(kv[0])):
        if unicode_ not in valeur:
            continue
        icone = _resolu(_normaliser(nom))
        if icone:
            valeur = valeur.replace(unicode_, icone)
    return valeur


def appliquer_a_la_vue(vue: object) -> object:
    """Pose les icônes SentriX sur une vue Components V2 déjà construite.

    Les écrans de /setup construisent leurs `TextDisplay` et leurs `Button`
    directement, sans passer par `Panneau` : la traduction posée côté panneaux
    ne les atteignait donc jamais, et ils gardaient les emojis Unicode d'origine.
    Ce parcours les rattrape en un seul endroit.

    Un libellé de bouton ne peut PAS porter de marquage `<:nom:id>` — Discord
    l'afficherait tel quel. L'emoji de tête quitte donc le libellé pour le
    paramètre `emoji=`, et seulement si l'icône existe vraiment.
    """
    if not _RESOLUS:
        return vue
    vus: set[int] = set()

    def parcourir(item: object) -> None:
        if item is None or id(item) in vus:
            return
        vus.add(id(item))
        contenu = getattr(item, "content", None)
        if isinstance(contenu, str) and contenu:
            try:
                item.content = traduire(contenu)
            except Exception:
                pass
        libelle = getattr(item, "label", None)
        if isinstance(libelle, str) and libelle and getattr(item, "emoji", None) is None:
            for unicode_ in sorted(EQUIVALENCES, key=len, reverse=True):
                if not libelle.startswith(unicode_):
                    continue
                reste = libelle[len(unicode_):].strip()
                icone = partiel(EQUIVALENCES[unicode_]) if reste else None
                if icone is not None:
                    try:
                        item.label, item.emoji = reste, icone
                    except Exception:
                        pass
                break
        for enfant in list(getattr(item, "children", ()) or ()):
            parcourir(enfant)
        for nom in ("accessory", "item"):
            interne = getattr(item, nom, None)
            if interne is not None and interne is not item:
                parcourir(interne)

    parcourir(vue)
    return vue


def est_sentrix(valeur: object) -> bool:
    """Ce marquage est-il une icône SentriX ?

    Sert à la politique visuelle : les emojis Unicode décoratifs restent
    interdits sur les boutons, les icônes SentriX sont autorisées. Sans cette
    distinction, la règle devrait choisir entre tout interdire et tout
    permettre. Un emoji choisi par le serveur (``EmojiChoisi``) est gardé aussi.
    """
    if isinstance(valeur, EmojiChoisi):
        return True
    if isinstance(valeur, discord.PartialEmoji | discord.Emoji):
        return str(getattr(valeur, "name", "") or "").startswith(PREFIXE)
    return PREFIXE in str(valeur or "")


class EmojiChoisi(discord.PartialEmoji):
    """Emoji réglé par le serveur : un contenu, pas une décoration, jamais retiré.

    24/12/2026 : les emojis choisis pour les types de tickets étaient effacés de
    tous les menus et boutons par le nettoyage visuel.
    """


_SYMBOLES = (
    "\u203c\u2049\u2122\u2139\u2194-\u2199\u21a9\u21aa\u231a\u231b\u2328\u23cf\u23e9-\u23f3\u23f8-\u23fa"
    "\u24c2\u25aa\u25ab\u25b6\u25c0\u25fb-\u25fe\u2600-\u2604\u260e\u2611\u2614\u2615\u2618\u261d\u2620"
    "\u2622\u2623\u2626\u262a\u262e\u262f\u2638-\u263a\u2640\u2642\u2648-\u2653\u265f\u2660\u2663\u2665"
    "\u2666\u2668\u267b\u267e\u267f\u2692-\u2697\u2699\u269b\u269c\u26a0\u26a1\u26a7\u26aa\u26ab\u26b0"
    "\u26b1\u26bd\u26be\u26c4\u26c5\u26c8\u26ce\u26cf\u26d1\u26d3\u26d4\u26e9\u26ea\u26f0-\u26f5\u26f7-\u26fa"
    "\u26fd\u2702\u2705\u2708-\u270d\u270f\u2712\u2714\u2716\u271d\u2721\u2728\u2733\u2734\u2744\u2747\u274c"
    "\u274e\u2753-\u2755\u2757\u2763\u2764\u2795-\u2797\u27a1\u27b0\u27bf\u2934\u2935\u2b05-\u2b07\u2b1b"
    "\u2b1c\u2b50\u2b55\u3030\u303d\u3297\u3299\U0001f004\U0001f0cf\U0001f170\U0001f171\U0001f17e\U0001f17f"
    "\U0001f18e\U0001f191-\U0001f19a\U0001f201\U0001f202\U0001f21a\U0001f22f\U0001f232-\U0001f23a\U0001f250"
    "\U0001f251\U0001f300-\U0001f3fa\U0001f400-\U0001f64f\U0001f680-\U0001f6ff\U0001f7e0-\U0001f7f0"
    "\U0001f90c-\U0001f9ff\U0001fa70-\U0001faff"
)
_UN = f"[{_SYMBOLES}]\ufe0f?[\U0001f3fb-\U0001f3ff]?"
_UN_SEUL_EMOJI = re.compile(
    f"{_UN}(?:\u200d{_UN})*[\U000e0020-\U000e007f]*|[\U0001f1e6-\U0001f1ff]{{2}}|[0-9#*]\ufe0f?\u20e3"
)


def emoji_choisi(valeur: object, bot: object = None) -> EmojiChoisi | None:
    """L'emoji réglé par le serveur, ou None si Discord risquerait de le refuser.

    Un seul emoji invalide fait refuser tout le message : un emoji personnalisé doit
    donc être connu du bot, et un emoji Unicode être un emoji et rien d'autre.
    """
    brut = str(valeur or "").strip()
    if re.fullmatch(r"<a?:\w{2,32}:\d{15,20}>", brut):
        emoji = EmojiChoisi.from_str(brut)
        connu = bot.get_emoji(emoji.id) if bot is not None else None
        return emoji if connu is not None and connu.available else None
    return EmojiChoisi(name=brut) if _UN_SEUL_EMOJI.fullmatch(brut) else None


# ---------------------------------------------------------------------------
# Synchronisation — téléversement idempotent
# ---------------------------------------------------------------------------

#: Pause entre deux téléversements. Le premier démarrage en pousse 119 : sans
#: ce délai, Discord répond 429 et la moitié du pack manque, en silence.
DELAI_ENTRE_ENVOIS = 0.6


async def synchroniser(bot, *, forcer: bool = False) -> dict[str, int]:
    """Téléverse les icônes manquantes comme emojis d'application.

    Idempotent : relit d'abord ce que l'application possède déjà et ne
    téléverse que la différence. Un redémarrage ne renvoie donc rien.

    N'interrompt JAMAIS le démarrage. Un échec réseau, un jeton sans la portée
    nécessaire ou une limite atteinte laissent simplement les replis en place,
    et le bot démarre normalement — un panneau sans icône reste utilisable,
    un bot qui ne démarre pas ne l'est pas.
    """
    global _SYNCHRONISE
    if _SYNCHRONISE and not forcer:
        return {"deja_fait": 1}

    bilan = {"existants": 0, "envoyes": 0, "echecs": 0, "absents_du_pack": 0, "remplaces": 0}
    # Le nouveau pack est fabriqué localement en 128 px : 96 variantes fixes
    # et 16 animations légères. Les icônes déjà présentes ne sont jamais
    # recréées : même nom = même emoji Discord = mêmes ID dans les vieux logs.
    try:
        from tools.generer_emojis_application_v2 import generer

        # 12/11/2026 : cet appel était le seul des deux générateurs à rester sur
        # la boucle d'événements. Le détecteur de blocage l'a nommé au premier
        # démarrage où il surveillait enfin le boot :
        #
        #   Boucle bloquée depuis 0.5 s — tools/generer_emojis_application_v2.py:96
        #     generer ← utils/sentrix_emojis.py:460 synchroniser ← ...
        #
        # Une demi-seconde d'encodage d'images pendant laquelle aucune commande
        # n'avance. Le générateur de variantes colorées, juste en dessous, passait
        # déjà par un fil : la leçon avait été tirée pour l'un et oubliée pour l'autre.
        resultat = await asyncio.to_thread(generer, DOSSIER)
        logger.info("Variantes SentriX : %s nouveau(x) fichier(s), %s prévus.",
                    resultat["crees"], resultat["total_planifies"])
    except Exception:
        logger.warning("Pack complémentaire indisponible, les emojis existants restent actifs.", exc_info=True)
    try:
        from tools.generer_emojis_couleur import generer as generer_couleur

        resultat = await asyncio.to_thread(generer_couleur, DOSSIER)
        logger.info("Icônes colorées animées : %s nouvelle(s).", resultat["crees"])
    except Exception:
        logger.warning("Icônes animées indisponibles, les icônes fixes restent actives.", exc_info=True)
    try:
        existants = await bot.fetch_application_emojis()
    except Exception:
        logger.warning(
            "Icônes SentriX : lecture impossible, les replis restent actifs.",
            exc_info=True,
        )
        return bilan

    deja = {str(getattr(i, "name", "") or ""): i for i in existants}

    from utils import cluster as _cluster

    if not _cluster.is_primary_cluster():
        # Les émojis d'application sont communs à tous les processus : seul le cluster 0
        # les crée ou les remplace, les autres les lisent pour les afficher.
        for nom, item in deja.items():
            if nom.startswith(PREFIXE):
                _RESOLUS[nom] = str(item)
                bilan["existants"] += 1
        _SYNCHRONISE = True
        return bilan

    # Ne jamais purger tout le pack si le témoin de version manque.
    # Les emojis existants ont des IDs utilisés par les panneaux déjà publiés ;
    # un déploiement ne doit ni les casser ni les téléverser à nouveau.
    # On ajoute seulement les noms manquants, de façon idempotente.
    for nom, item in deja.items():
        if nom.startswith(PREFIXE):
            _RESOLUS[nom] = str(item)
            bilan["existants"] += 1

    manquants = [n for n in noms_disponibles() if n not in _RESOLUS]
    for nom in manquants:
        chemin = fichier(nom)
        if chemin is None:
            bilan["absents_du_pack"] += 1
            continue
        try:
            cree = await bot.create_application_emoji(
                name=nom, image=chemin.read_bytes()
            )
            _RESOLUS[nom] = str(cree)
            bilan["envoyes"] += 1
        except Exception:
            bilan["echecs"] += 1
            logger.warning("Icône %s non téléversée.", nom, exc_info=True)
        await asyncio.sleep(DELAI_ENTRE_ENVOIS)

    # Le témoin EN DERNIER : s'il était posé avant et qu'un téléversement
    # échouait, le prochain démarrage croirait la migration finie et laisserait
    # le pack incomplet.
    if bilan["envoyes"] and TEMOIN not in _RESOLUS:
        try:
            marque = fichier("home")
            if marque is not None:
                cree = await bot.create_application_emoji(
                    name=TEMOIN, image=marque.read_bytes()
                )
                _RESOLUS[TEMOIN] = str(cree)
        except Exception:
            logger.debug("Témoin de version non posé.", exc_info=True)

    _SYNCHRONISE = True
    logger.info(
        "Icônes SentriX v%s : %s déjà en place, %s remplacées, %s téléversées, %s échecs.",
        VERSION_PACK, bilan["existants"], bilan["remplaces"], bilan["envoyes"], bilan["echecs"],
    )
    return bilan


def amorcer(resolus: dict[str, str]) -> None:
    """Pose un cache déjà connu — pour les tests, sans appel réseau."""
    _RESOLUS.update({_normaliser(k): v for k, v in resolus.items()})


def reinitialiser() -> None:
    """Vide le cache. Réservé aux tests."""
    global _SYNCHRONISE
    _RESOLUS.clear()
    _SYNCHRONISE = False


__all__ = [
    "ANIMES_AUTORISES",
    "DOSSIER",
    "PREFIXE",
    "PREFIXE_ANIME",
    "REPLIS",
    "appliquer_a_la_vue",
    "amorcer",
    "emoji",
    "est_sentrix",
    "fichier",
    "noms_disponibles",
    "statique",
    "partiel",
    "reinitialiser",
    "synchroniser",
    "titre",
    "traduire",
    "tronquer",
]
