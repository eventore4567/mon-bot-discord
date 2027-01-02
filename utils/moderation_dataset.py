"""Détection multilingue locale pour l'AutoMod SentriX.

Le fichier de données compact conserve les 2 663 termes, 1 200 phrases et 120 groupes
du dataset fourni. Il est chargé une seule fois au démarrage du cog : aucun appel réseau
et aucune requête SQLite ne sont effectués pour analyser un message.
"""

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from utils import insultes_complementaires as complements

logger = logging.getLogger("bot")

DATASET_PATH = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "sentrix_multilingual_moderation_dataset.json"
)
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_DISCORD_MARKUP_RE = re.compile(r"<(?:@!?|@&|#)\d+>|<a?:[A-Za-z0-9_]+:\d+>")
# Découpe par balisage Discord : « co||nnard » et « co**nnard** » s'affichent
# comme un seul mot pour le lecteur, mais la ponctuation devenant un espace
# plus bas, ils arrivaient en DEUX tokens que rien ne recollait — le recollage
# ne traite que les suites de caractères isolés (« c o n »). Mesuré le
# 2026-10-14 : 76 évasions sur ces deux familles seules. On retire donc les
# marqueurs avant la passe de ponctuation, ce qui reconstitue le mot vu.
_MARQUEURS_DISCORD_RE = re.compile(r"\|\||\*\*|__|~~|`")
_NO_SPACE_SCRIPT_RE = re.compile(r"[\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff]")

# Termes pouvant être vulgaires, sexuels ou familiers sans constituer à eux seuls
# une insulte envers quelqu'un. L'anti-insulte ne doit pas supprimer un message
# simplement parce qu'il contient l'un de ces mots isolés. Les PHRASES/groupes du
# dataset restent analysés : par exemple un terme ambigu intégré à une attaque
# explicite peut toujours être détecté par le moteur contextuel.
_AMBIGUOUS_STANDALONE_TERMS = frozenset({
    "anal", "anus", "bdsm", "bite", "bobo", "boob", "butt", "caca", "cul",
    "fan", "guro", "meuf", "milf", "mama", "nsfw", "nude", "orgy", "pipi",
    "porn", "porno", "pot", "scat", "sex", "sexo", "sexy", "sm", "smut",
    "trio", "xx", "xxx", "yaoi", "zizi",
    # 24/11/2026 : « ami » a fait supprimer une candidature staff (« si un ami
    # à toi enfreint une règle ? »). Mots courants mesurés le même jour sur une
    # liste de tchat français/espagnol/anglais : ami(e)(s), hard, del (« el
    # coche del amigo »), got.
    "ami", "amie", "amis", "amies", "hard", "del", "got",
})

# 01/01/2027 : relecture des 1 544 mots latins de la liste. Ceux-ci sont des mots, prénoms,
# villes, jeux ou marques ordinaires ici : « tant pis », « chut », « râpé », « p'tit », « Pau »,
# « Brad Pitt », « Sega ». Ils ne comptent que dits DE quelqu'un : « tu es un … », « espèce de … ».
_MOTS_ORDINAIRES = frozenset({
    "pis", "chut", "tit", "tits", "bordel", "rape", "perse", "pau", "franc", "bourre", "bourree", "gerbe", "gerber", "monta",
    "montare", "calice", "rosette", "sas", "satan", "trique", "bonze", "voyeur", "domination", "intercourse",
    "tanga", "tette", "topless", "pano", "panna", "pina", "pinto", "pico", "pesce", "vacca", "burro", "concha",
    "olla", "orina", "saco", "martillo", "comer", "inferno", "infierno", "cocaina", "heroina", "drogas",
    "peter", "johny", "pitt", "mona", "moona", "anita", "randi", "amador", "lolita", "sega", "playboy",
    "octopussy", "stake", "gotten", "gol", "nicht", "nackt", "naakt", "mutta", "muts", "mose", "mufti", "maal",
    "hol", "kur", "bur", "gat", "gote", "gotu", "griet", "lund", "muna", "pik", "pok", "poot", "poep", "poppen", "rov",
    "saala", "sulin", "topa", "troia", "xana", "fava", "hawas", "aso", "asbak", "balen", "biga", "beurt", "cyc",
    "dodel", "fing", "kun", "loffa", "mopse", "pallo", "palle", "palli", "pataka", "pippa", "piru", "potta", "reika",
    "sike", "subba", "tavara", "tasak", "tirare", "toeter", "twinkie", "vogeln", "watje", "zinne", "aranha", "ariano",
    "cadavere", "casci", "camisinha", "escort", "jutsku", "strapon", "viagra", "cialis", "vibrator", "penis", "vagina",
    "vulva", "rectum", "clitoris", "semen", "genitals", "pubes", "nudity", "sexual", "sexually", "sexuality",
    "homosexual", "heterosexual", "erotic", "erotism", "orgasm", "eunuch", "swastika",
})

# Mots parfaitement ordinaires en français que le dataset multilingue contient
# comme insultes. Mesuré le 2026-10-14 sur 151 mots français courants : ces
# trois-là, et eux seuls, faisaient supprimer des phrases banales —
# « il a attrapé la balle au vol », « cette idée est folle mais géniale »,
# « je mets une pelle dans le coffre » — avec une confiance de 0,70, soit
# au-dessus du seuil de suppression de cogs/automod.
#
# Les retirer du dataset laisserait passer « tu es une folle ». Ils ne sont
# donc pas supprimés : ils exigent une cible explicite (tu, toi, vous…).
# « pele » mérite une mention : ce n'est pas « pelle » qui est dans le dataset,
# c'est « pele ». C'est donc le compactage des lettres étirées, ajouté le même
# jour pour fermer 38 évasions, qui rendait « pelle » détectable. Scan de
# vérification sur les 12 760 mots du dépôt : la compaction ne crée que deux
# détections nouvelles, « pelle »->« pele » et « conn »->« con » — la seconde
# étant une abréviation de code, et « con » une vraie insulte.
# 01/01/2027 : « ma chatte a 3 ans », « un film sur les nazis »…
_TERMES_ORDINAIRES_SAUF_SI_CIBLE = frozenset({
    "balle", "folle", "pelle", "pele", "chatte", "tanche", "nazi", "cock", "dick", "cum", "hooker", "twink",
    "bander", "emmerder",
})
#: « quel bordel » est dans la liste des phrases, mais ne vise personne.
_PHRASES_ORDINAIRES = frozenset({("quel", "bordel")})
#: Mots ordinaires qu'un symbole coupe sur une insulte : « con-tact », « dis*pute », « tg_bot ».
#: Une liste, et non une règle : « con_kevin » et « kevin-con » restent des insultes.
_MOTS_COUPES = frozenset(
    "dispute disputes disputer compute computer computed depute deputee deputes repute reputation impute amputer "
    "ampute puter puteaux pdf tgbot tgid tgv "
    "contact contacts contacte contacter contexte contextes concours config configs configuration "
    "configurer conseil conseils conseiller contenu contenus content contents contente contrat contre contraire "
    "control controle controler controller convoi connexion connexions connection connect connecte connecter "
    "connecteur connaitre connais connait connaissance conduire conduite confiance confiant confirme confirmer "
    "confirmation conflit confort conge congrats connu conquete conscience consigne consignes console consoles "
    "constant construire construction consulter conte container continent continue continuer convention "
    "conversation conversion convertir concert concerts concept conception concerne condition conditions "
    "conclure conclusion concret concurrent seconde secondes second secondaire deconnecte deconnecter deconnexion "
    "balcon faucon flacon bacon falcon icon icone silicone reconnaitre rencontre rencontrer "
    "calcul calculer reculer culture cultures cultiver articuler vehicule ridicule particule "
    "assassin assets asset assemble assembler assez assiette assurance classe class password passer "
    "pedale pedaler petit petite petits petites titre titres".split()
)
#: « p@te à pizza » est une pâte ; « t'es une p@te » et « fils de p@te », non.
_PATE_RE = re.compile(r"(?i)\bp@tes?(?=\s+(?:(?:[àa] )?(?:pizza|tarte|tartiner|cr[eê]pe)|au (?:beurre|pesto|saumon)|carbo|bolo|feuillet|bris[ée]))")
_EXPRESSIONS_ORDINAIRES_RE = re.compile(r"\b(?:gueule de bois|maine coons?)\b")
_MOT_COUPE_RE = re.compile(r"(?<![^\W_])[^\W_]++(?:[^\w\s.,;:/?!'’\"()\[\]«»…]+[^\W_]+|_+[^\W_]+)+")

# Les tokens de 1–2 caractères sont beaucoup trop ambigus dans un dataset
# multilingue pour justifier une suppression de message à eux seuls.
_MIN_STANDALONE_LENGTH = 3


# Contexte explicatif ou cité (« ça veut dire quoi le mot … »). Venait de la
# couche sentrix_ops_features_v112, qui enveloppait match() au démarrage ;
# réintégré ici le 24/11/2026 (refactorisation, étape 1).
_CONTEXT_MARKERS = (
    "ça veut dire", "ca veut dire", "signifie", "définition", "definition",
    "exemple", "citation", "je cite", "le mot", "la phrase", "comment dire",
    "comment écrire", "comment ecrire", "traduction", "translate", "quote",
)


def should_downgrade_dataset_match(text: str, kind: str) -> bool:
    """Un mot isolé dans un contexte manifestement explicatif ou cité.

    Les phrases et groupes précis ne sont jamais rétrogradés. La détection
    devient « mot_contextuel » à 0,30 de confiance : sous le seuil d'action.
    """
    if kind != "mot":
        return False
    raw = str(text or "").casefold()
    tokens = normalize_message(text).split()
    if not tokens:
        return False
    quoted = any(marker in raw for marker in _CONTEXT_MARKERS)
    code_like = "```" in raw or ("`" in raw and len(tokens) >= 4)
    return (quoted or code_like) and len(tokens) >= 3


@dataclass(frozen=True)
class ModerationMatch:
    kind: str
    confidence: float = 0.0
    targeted: bool = False
    reason: str = "contexte indéterminé"


_TARGET_MARKERS = frozenset({
    "tu", "toi", "ton", "ta", "tes", "vous", "votre", "vos",
    "you", "your", "youre", "u", "ur",
    "eres", "usted", "ustedes", "te", "tus",
})
# La normalisation casse l'apostrophe : « t'es » devient « t es ». Sans ces
# bigrammes, « t'es qu'une folle » n'était pas vu comme adressé alors que
# « tu es une folle » l'était — or c'est la forme la plus courante en tchat
# français. Un « t » isolé ne vient que d'une contraction de deuxième personne.
_MARQUEURS_CIBLE_CONTRACTES = ("t es", "t as", "t etais", "t avais", "t seras", "t etais")

_REPORTING_MARKERS = (
    "il m a dit", "elle m a dit", "on m a dit", "m a traite", "m a insult",
    "exemple", "citation", "je cite", "quote", "quoted", "he said", "she said",
    "they said", "called me", "lyrics", "paroles", "definition", "définition",
)


# Pour les mots ordinaires en français, un simple « ton » ne suffit pas :
# « la balle est dans ton camp » est une expression figée, pas une insulte. Il
# faut une attribution explicite — quelqu'un EST traité de ce mot.
_ATTRIBUTIONS = (
    "tu es", "t es", "tu n es", "vous etes", "t as", "tu as",
    "espece de", "bande de", "sale", "quelle", "quel", "t etais", "tu etais",
    "you are", "you re", "ur a", "such a", "you fucking",
)


#: Juste avant le mot : « tu es un », « t'es qu'une », « espèce de », « sale ».
_DIT_DE_QUELQU_UN_RE = re.compile(
    r"\b(?:(?:es|etes|etais|as|you are|you re|ur)(?: qu| que| vraiment| trop)? (?:un|une|des|a|an)"
    r"(?: gros| grosse| sale| petit| petite)?|espece de|bande de|sale|sales)(?: |$)"
)


#: Mots autour d'un terme isolé pris en compte pour juger sa cible.
_RAYON_CONTEXTE = 8
#: Jusqu'à ce nombre de mots, tout le message sert de contexte.
_MESSAGE_COURT = 40
_BLAGUES = ("je rigole", "jrigole", "jrg", "jdec", "je deconne", "mdr", "ptdr", "lol", "jk", "just kidding")


def _voisinage(tokens: tuple[str, ...], terme: str) -> str:
    """Les mots autour de la première occurrence du terme (tout le texte à défaut)."""
    for index, token in enumerate(tokens):
        if token == terme or _compacter_repetitions(token) == terme or token.translate(_LEET_TOKEN) == terme:
            debut = max(0, index - _RAYON_CONTEXTE)
            return " ".join(tokens[debut:index + _RAYON_CONTEXTE + 1])
    return " ".join(tokens)


def _blague_annoncee(texte: str) -> bool:
    return any(f" {b} " in f" {texte} " for b in _BLAGUES)


def _attribue_a_quelquun(normalized: str) -> bool:
    """Le mot est-il attribué à une personne, et pas seulement voisin d'un « ton » ?"""
    return any(f" {motif} " in f" {normalized} " for motif in _ATTRIBUTIONS)


def _context_confidence(normalized: str, kind: str) -> tuple[float, bool, str]:
    """Estime prudemment si le motif est une attaque, pas une citation ou un cours."""
    tokens = tuple(normalized.split())
    targeted = bool(set(tokens) & _TARGET_MARKERS) or any(
        marqueur in normalized for marqueur in _MARQUEURS_CIBLE_CONTRACTES
    )
    reporting = any(marker in normalized for marker in _REPORTING_MARKERS)
    base = {
        "phrase": 0.94,
        "groupe_de_mots": 0.93,
        "mot_ou_phrase_sans_espace": 0.88,
        "mot": 0.70,
    }.get(kind, 0.50)
    if targeted:
        base += 0.24 if kind == "mot" else 0.08
    if reporting:
        base -= 0.42
    confidence = max(0.0, min(0.99, base))
    reason = "attaque adressée" if targeted else "motif offensant sans cible certaine"
    if reporting:
        reason = "citation, signalement ou contexte pédagogique possible"
    return confidence, targeted, reason


def normalize_message(text: str) -> str:
    """Forme comparable d'un message : confusables, invisibles, ponctuation.

    La normalisation NFKC seule laissait passer presque tout : sur 200 termes du
    dataset, le cyrillique en attrapait 5, le leet 2, les petites capitales
    aucune. Le texte passe donc d'abord par utils.text_normalization, qui ramène
    « ᴄᴏɴ », « сon » (с cyrillique) et le gras mathématique à des lettres ASCII.
    """
    from utils.text_normalization import normaliser

    value = normaliser(text)
    value = _ZERO_WIDTH_RE.sub("", value)
    value = _URL_RE.sub(" ", value)
    value = _DISCORD_MARKUP_RE.sub(" ", value)
    value = _MARQUEURS_DISCORD_RE.sub("", value)
    value = "".join(char if (char.isalnum() or char.isspace()) else " " for char in value)
    return " ".join(value.split())


# Substitutions leet, appliquées comme variante SUPPLÉMENTAIRE d'un token — jamais
# en remplacement : « a1 » ne doit pas cesser d'être « a1 » sous prétexte qu'il
# pourrait se lire « ai ».
_LEET_TOKEN = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})


#: « s@lope », « put€ », « n!que » : avant que la ponctuation ne devienne un espace.
_SYMBOLES = str.maketrans({"@": "a", "€": "e", "$": "s", "!": "i"})
#: Un mot et ses symboles. La ponctuation ordinaire sépare : « t'es », « peut-être », « a/b ».
_MOT_A_SYMBOLES_RE = re.compile(r"[^\s'’\-_./,:;()\[\]\"«»…`]+")
_SYMBOLE_RE = re.compile(r"[^\w\s]|_")
_LETTRES_LEET = {"o": "o0", "i": "i1", "e": "e3", "a": "a4", "s": "s5", "t": "t7"}


def _recoller_mot_coupe(trouve: re.Match[str]) -> str:
    """« con-tact » → « contact », « dis*pute » → « dispute ». Tout autre mot reste tel quel."""
    colle = normalize_message(re.sub(r"[\W_]+", "", trouve.group(0)))
    return colle if colle in _MOTS_COUPES else trouve.group(0)


def _motif_masque(mot: str) -> re.Pattern[str]:
    """« c*nn#ard » pour « connard » : un symbole (#) s'ajoute ou remplace une lettre."""
    return re.compile("#*" + "#*".join(f"[{_LETTRES_LEET.get(lettre, lettre)}#]" for lettre in mot) + "#*")


_MASQUES = tuple((mot, _motif_masque(mot)) for mot in complements.MOTS_MASQUES)


_REPETITIONS_RE = re.compile(r"(.)\1+")


def _compacter_repetitions(token: str) -> str:
    """« aaaanduu » -> « andu ». Une seule lettre par série identique."""
    return _REPETITIONS_RE.sub(r"\1", token)


def _tokens_candidats(tokens: tuple[str, ...]) -> tuple[str, ...]:
    """Tous les tokens à tester : les vrais, les recollés et les dé-leetés.

    Deux contournements triviaux, mesurés à 100 % de réussite avant ce correctif :
    « c o n » et « c.o.n ». La ponctuation ayant déjà été remplacée par des
    espaces, les deux arrivent ici comme une suite de tokens d'un seul caractère.
    On recolle donc ces suites — et SEULEMENT elles. Chercher le terme en
    sous-chaîne du message entier, la solution évidente, ferait correspondre
    « con » dans « connexion » : c'est précisément ce que la comparaison par
    token exact évitait, et il n'est pas question de le perdre.
    """
    candidats = list(tokens)

    suite: list[str] = []
    for token in (*tokens, ""):
        if len(token) == 1 and token.isalnum():
            suite.append(token)
            continue
        if len(suite) >= 3:
            candidats.append("".join(suite))
        suite = []

    # Lettres étirées : « coonnaard » se lit comme le terme nominal. On ajoute
    # la forme compactée en CANDIDAT, jamais en remplacement — « bonne » reste
    # « bonne » et ne devient pas « bone ». Mesuré le 2026-10-14 : 38 évasions
    # sur cette seule famille.
    for token in list(candidats):
        compacte = _compacter_repetitions(token)
        if compacte != token and len(compacte) >= 3:
            candidats.append(compacte)

    for token in list(candidats):
        deleete = token.translate(_LEET_TOKEN)
        if deleete != token:
            candidats.append(deleete)
    return tuple(candidats)


def _uses_no_space_script(value: str) -> bool:
    return bool(_NO_SPACE_SCRIPT_RE.search(value))


# 06/11/2026 : « les gens contournent la sécurité des bots avec des mots courts ».
# Abréviations françaises courantes, développées AVANT l'analyse : le moteur de
# contexte décide ensuite (« ntm » visant quelqu'un = attaque ; « nsm ce jeu »,
# frustration sans cible, ne l'est pas). Les exclamations (« ptn ») restent intactes.
ABREVIATIONS = {
    "ntm": "nique ta mere", "ntmr": "nique ta mere", "ntr": "nique ta race",
    "ntgm": "nique ta grand mere", "nsm": "nique sa mere", "nsr": "nique sa race",
    "fdp": "fils de pute", "tg": "ta gueule", "ftg": "ferme ta gueule",
    "fmtg": "ferme ta gueule", "vtff": "va te faire foutre", "vtf": "va te faire foutre",
    "btmr": "baise ta mere", "bztmr": "baise ta mere", "bztm": "baise ta mere",
    "jtbz": "je te baise", "jtb": "je te baise", "tamer": "ta mere", "tamere": "ta mere",
    "nik": "nique", "niq": "nique", "bz": "baise", "pd": "pede", "encul": "encule",
    # 07/11/2026 : « slp » (salope) passait.
    "slp": "salope", "slpe": "salope", "cnrd": "connard", "btrd": "batard",
    "tmlp": "ta mere la pute", "ntmlp": "nique ta mere la pute", "fdpp": "fils de pute",
    # 07/11/2026 : « fpd » et « vas te fair enculer » passaient (faute de frappe).
    "fpd": "fils de pute", "fdep": "fils de pute", "vas": "va", "fair": "faire",
    "fer": "faire", "enculer": "encule", "enculé": "encule",
    **complements.ABREVIATIONS,
}


#: Formes développées absentes du dataset d'origine (toujours analysées en contexte).
#: Insulte « famille » avec des mots intercalés : « ta grand mère c'est ma chienne ».
GROUPES_COMPLEMENTAIRES = (
    (4, ("ta", "mere", "chienne")), (4, ("ta", "mere", "pute")), (4, ("ta", "mere", "salope")),
    (4, ("ta", "soeur", "chienne")), (4, ("ta", "soeur", "pute")), (4, ("ta", "soeur", "salope")),
    (4, ("ta", "daronne", "pute")), (4, ("ta", "daronne", "chienne")),
    (1, ("nique", "ta", "mere")),
)

PHRASES_COMPLEMENTAIRES = (
    "baise ta mere", "baise ta race", "je te baise", "nique ta grand mere",
    "nique tes morts", "nique ta famille", "ferme ta gueule", "ta mere la pute",
    "va te faire encule", "va te faire foutre", "va te faire niquer", "va te faire baiser",
    "je vais t encule",
)

#: « je te baise au foot / à FIFA / en 1v1 » = je te bats : pas une insulte (07/11/2026).
_BAISE_JEU_RE = re.compile(r"\b(?:(?:je|j|on)\s+(?:te|t|vous|v)|jte|jt)\s+(?:baise|bz|nique|ez)\s+(?:au|a|aux|en|sur|dans)\b")


def developper_abreviations(normalized: str) -> str:
    """« ntm » -> « nique ta mere » (texte déjà normalisé, en minuscules)."""
    if not normalized:
        return normalized
    mots = normalized.split()
    developpes = [
        ABREVIATIONS.get(_compacter_repetitions(mot), ABREVIATIONS.get(mot))
        or complements.sens_abrege(_compacter_repetitions(mot)) or mot
        for mot in mots
    ]
    texte = " ".join(developpes)
    for motif, sens in complements.FAMILLES_EN_MORCEAUX:
        texte = motif.sub(sens, texte)
    return texte


def est_expression_de_jeu(texte: str) -> bool:
    """« je te baise au foot » : expression de victoire, pas une insulte."""
    normalise = developper_abreviations(normalize_message(texte))
    return bool(_BAISE_JEU_RE.search(normalise)) and not re.search(
        r"\b(?:mere|race|soeur|daronne|famille|morts|pere|grand)\b", normalise
    )


_ETIREMENTS_MAX = 6


def _formes_etirees(token: str) -> list[str]:
    """« connaaaard » -> « connard » : chaque série de lettres lue simple ET double.

    ``_compacter_repetitions`` réduit TOUTES les séries : elle détruisait le « nn »
    et rendait « conard ». Seulement si l'étirement est manifeste (une série de trois
    lettres, ou trois séries) : « tête », « pelle » et « bonne » ne bougent pas.
    """
    series = list(_REPETITIONS_RE.finditer(token))
    if not series or len(series) > _ETIREMENTS_MAX or (
        len(series) < 3 and max(len(s.group(0)) for s in series) < 3
    ):
        return []
    formes, curseur = [""], 0
    for serie in series:
        avant, curseur = token[curseur:serie.start()], serie.end()
        formes = [f + avant + serie.group(1) * n for f in formes for n in (1, 2)]
    return [f + token[curseur:] for f in formes]


class MultilingualModerationDataset:
    """Index en mémoire optimisé pour les messages Discord courts."""

    def __init__(self, path: Path | str = DATASET_PATH):
        self.path = Path(path)
        self.loaded = False
        self.version = 0
        self.languages: tuple[str, ...] = ()
        self.source_counts = {"terms": 0, "phrases": 0, "groups": 0}
        self._terms: set[str] = set()
        self._phrases_by_first: dict[str, set[tuple[str, ...]]] = {}
        self._substrings_by_first: dict[str, set[str]] = {}
        self._groups: list[tuple[int, tuple[str, ...], bool]] = []
        self._vocabulaire: set[str] = set()
        self._load()

    def _add_phrase(self, value: str):
        normalized = normalize_message(value)
        if not normalized:
            return
        if _uses_no_space_script(normalized):
            compact = normalized.replace(" ", "")
            self._substrings_by_first.setdefault(compact[0], set()).add(compact)
            return
        parts = tuple(normalized.split())
        if len(parts) == 1:
            self._terms.add(parts[0])
            return
        self._phrases_by_first.setdefault(parts[0], set()).add(parts)

    def _load(self):
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            terms = payload["terms"]
            term_modes = payload["term_modes"]
            phrases = payload["phrases"]
            groups = payload["groups"]
            if len(terms) != len(term_modes):
                raise ValueError("terms et term_modes ont des longueurs différentes")

            self.version = int(payload.get("version", 1))
            self.languages = tuple(payload.get("languages", ()))
            self.source_counts = {
                "terms": len(terms),
                "phrases": len(phrases),
                "groups": len(groups),
            }

            for term, mode in zip(terms, term_modes):
                if mode == "exact_phrase":
                    self._add_phrase(term)
                    continue
                normalized = normalize_message(term)
                if not normalized:
                    continue
                if _uses_no_space_script(normalized):
                    compact = normalized.replace(" ", "")
                    self._substrings_by_first.setdefault(compact[0], set()).add(compact)
                elif " " in normalized:
                    self._add_phrase(normalized)
                else:
                    self._terms.add(normalized)

            for phrase in phrases:
                self._add_phrase(phrase)
            for phrase in PHRASES_COMPLEMENTAIRES:
                self._add_phrase(phrase)
            for mot in complements.MOTS:
                self._terms.add(normalize_message(mot))
            for phrase in complements.EXPRESSIONS:
                # Le message est développé avant l'analyse (« nik » -> « nique ») : l'index aussi.
                self._add_phrase(developper_abreviations(normalize_message(phrase)))
            for ecart, mots in GROUPES_COMPLEMENTAIRES:
                self._groups.append((ecart, tuple(mots), False))

            for raw_gap, raw_tokens in groups:
                tokens = tuple(
                    part
                    for token in raw_tokens
                    for part in normalize_message(token).split()
                    if part
                )
                if tokens:
                    self._groups.append((
                        max(0, int(raw_gap)),
                        tokens,
                        any(_uses_no_space_script(token) for token in tokens),
                    ))

            self._vocabulaire = set(self._terms) | set(ABREVIATIONS) | {
                mot for phrases_ in self._phrases_by_first.values() for phrase in phrases_ for mot in phrase
            }
            self.loaded = True
            logger.info(
                "Dataset AutoMod chargé : %s termes, %s phrases, %s groupes, %s langues",
                self.source_counts["terms"],
                self.source_counts["phrases"],
                self.source_counts["groups"],
                len(self.languages),
            )
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            logger.exception("Impossible de charger le dataset multilingue AutoMod : %s", self.path)

    def _lire_symboles(self, text: str) -> str:
        """« n@ùk#t*m£r », « c*nnard » : un mot truffé de symboles n'est relu que s'il devient un mot connu."""
        text = _DISCORD_MARKUP_RE.sub(" ", _URL_RE.sub(" ", text))
        text = _PATE_RE.sub("pate", text)
        text = _MOT_COUPE_RE.sub(_recoller_mot_coupe, text)
        return _MOT_A_SYMBOLES_RE.sub(lambda trouve: self._lire_mot(trouve.group(0)), text)

    def _lire_mot(self, mot: str) -> str:
        # « où » est le seul mot français avec un « ù » : ailleurs, c'est une touche tapée au hasard.
        marque = mot if mot.casefold() == "où" else re.sub("[ùÙ]", "#", mot)
        if len(mot) > 60 or not _SYMBOLE_RE.search(marque):
            return mot
        masque = re.sub("#{3,}", "##", "".join(
            "#" if _SYMBOLE_RE.fullmatch(c) else normalize_message(c) for c in marque.rstrip("!?")
        ))
        lettres = len(masque.replace("#", ""))
        for cible, motif in _MASQUES:
            # Assez de vraies lettres pour reconnaître le mot : « p*te » oui, « p**e » non.
            if lettres * 5 >= len(cible) * 3 and motif.fullmatch(masque):
                return cible
        sans_bruit = re.sub(r"[^\w@€$!]", "", marque.rstrip("!?*#"))
        for lu in (normalize_message(sans_bruit.translate(_SYMBOLES)), normalize_message(_SYMBOLE_RE.sub("", marque))):
            if len(lu) >= 2 and any(
                f in self._vocabulaire or complements.sens_abrege(f) for f in (lu, *_formes_etirees(lu))
            ):
                return lu
        return mot

    def _corriger(self, normalized: str) -> str:
        """Ramène les mots étirés, collés ou épelés à la forme que l'index connaît."""
        mots: list[str] = []
        suite: list[str] = []
        for mot in (*normalized.split(), ""):
            if len(mot) == 1:
                suite.append(mot)
                continue
            if suite:
                # « f.d.p », « n t m », « t g » : recollé seulement si le tout est connu.
                colle = "".join(suite)
                connu = colle == "tg" or (len(suite) >= 3 and (
                    colle in self._vocabulaire or colle in complements.RACINES or complements.sens_abrege(colle) is not None
                ))
                mots.extend([colle] if connu else suite)
                suite = []
            if not mot:
                break
            if mot not in self._vocabulaire:
                mot = next((f for f in _formes_etirees(mot) if f in self._vocabulaire), mot)
            if mot not in self._vocabulaire and len(mot) >= 4 and not mot.isalpha() and not mot.isdigit():
                lu = mot.translate(_LEET_TOKEN)  # « m3re », « n1ktmr »
                if lu in self._vocabulaire or complements.sens_abrege(lu):
                    mot = lu
            if mot not in self._vocabulaire and len(mot) > 5:
                lu = mot.translate(_LEET_TOKEN)
                if not any(e in lu for e in complements.RACINES_EXCEPTIONS):
                    mot = next((r for r in complements.RACINES if r in lu), mot)
            mots.append(mot)
        return " ".join(self._recoller(mots))

    @staticmethod
    def _recoller(mots: list[str]) -> list[str]:
        """« ta gueu le » -> « ta gueule » : un mot coupé par des espaces reste le même mot."""
        sortie: list[str] = []
        i = 0
        while i < len(mots):
            for n in range(min(8, len(mots) - i), 1, -1):
                morceaux = tuple(mots[i:i + n])
                if morceaux == ("ni", "que") and (
                    mots.count("ni") > 1 or not complements.NEGATIONS.isdisjoint(mots[:i])
                ):
                    continue  # « je ne dis pas ça, ni que ta mère a tort »
                if "".join(morceaux) in complements.MOTS_COUPES and morceaux not in complements.COUPES_ORDINAIRES:
                    sortie.append("".join(morceaux))
                    i += n
                    break
            else:
                sortie.append(mots[i])
                i += 1
        return sortie

    @staticmethod
    def _ordered_token_group(
        message_tokens: tuple[str, ...],
        group_tokens: tuple[str, ...],
        max_gap: int,
    ) -> bool:
        first = group_tokens[0]
        for start, token in enumerate(message_tokens):
            if token != first:
                continue
            cursor = start
            matched = True
            for wanted in group_tokens[1:]:
                stop = min(len(message_tokens), cursor + max_gap + 2)
                next_position = next(
                    (index for index in range(cursor + 1, stop) if message_tokens[index] == wanted),
                    None,
                )
                if next_position is None:
                    matched = False
                    break
                cursor = next_position
            if matched:
                return True
        return False

    @staticmethod
    def _ordered_substring_group(compact: str, group_tokens: tuple[str, ...]) -> bool:
        cursor = 0
        for token in group_tokens:
            wanted = token.replace(" ", "")
            position = compact.find(wanted, cursor)
            if position < 0:
                return False
            cursor = position + len(wanted)
        return True

    def match(self, text: str) -> ModerationMatch | None:
        if not self.loaded or not isinstance(text, str) or not text.strip():
            return None

        normalized = normalize_message(self._lire_symboles(text))
        if not normalized:
            return None
        normalized = developper_abreviations(self._corriger(_EXPRESSIONS_ORDINAIRES_RE.sub("…", normalized)))
        if est_expression_de_jeu(text):
            # Seule l'expression est excusée : « je te baise au foot sale fdp » reste une insulte.
            normalized = " ".join(_BAISE_JEU_RE.sub(" ", normalized).split())
        tokens = tuple(normalized.split())

        analyse = self._analyser(text, normalized, tokens)
        if analyse is not None and analyse.confidence > 0.70:
            return analyse
        return self._mot_vulgaire(text, tokens) or analyse

    @staticmethod
    def _mot_vulgaire(text: str, tokens: tuple[str, ...]) -> ModerationMatch | None:
        if should_downgrade_dataset_match(text, "mot"):
            return None
        for index, token in enumerate(tokens):
            # Lettres étirées seulement : « bitte » est « s'il vous plaît » en allemand.
            formes = {token, token.translate(_LEET_TOKEN), *_formes_etirees(token)}
            if formes.isdisjoint(complements.MOTS_VULGAIRES):
                continue
            autour = tokens[max(0, index - 3):index] + tokens[index + 1:index + 4]
            anglais = (
                token in ("bite", "bites") and set(autour) & complements.ANGLAIS
                and not set(autour) & complements.AUTOUR_FRANCAIS
            )
            if not anglais:
                return ModerationMatch("mot_vulgaire", 0.70, False, "mot vulgaire")
        return None

    def _analyser(self, text: str, normalized: str, tokens: tuple[str, ...]) -> ModerationMatch | None:
        # Les motifs les plus précis passent avant le mot isolé. Cela permet aux logs
        # de distinguer réellement une phrase ou un groupe avec des mots intercalés.
        # 01/01/2027 : dans un long texte, le contexte se lit AUTOUR de la phrase. « exemple »
        # à l'autre bout, ou une citation au début, excusait tout le reste. Un message court
        # se lit en entier : « je signale que … il m'a dit … » reste un signalement.
        long = len(tokens) > _MESSAGE_COURT
        citee: ModerationMatch | None = None
        reste = list(tokens)
        for index, token in enumerate(tokens):
            for phrase in self._phrases_by_first.get(token, ()):
                fin = index + len(phrase)
                if tokens[index:fin] == phrase and phrase not in _PHRASES_ORDINAIRES:
                    autour = normalized if not long else " ".join(
                        tokens[max(0, index - _RAYON_CONTEXTE):fin + _RAYON_CONTEXTE]
                    )
                    trouvee = ModerationMatch("phrase", *_context_confidence(autour, "phrase"))
                    if trouvee.confidence >= 0.70:
                        return trouvee
                    citee = citee or trouvee
                    reste[index:fin] = ["…"] * len(phrase)
        if citee is not None:
            # La citation mise de côté, une autre insulte du message garde son propre verdict.
            autre = self._analyser(text, " ".join(reste), tuple(reste))
            return autre if autre is not None and autre.confidence > citee.confidence else citee

        compact = normalized.replace(" ", "")
        for first_character in set(compact):
            for candidate in self._substrings_by_first.get(first_character, ()):
                if candidate in compact:
                    kind = "mot_ou_phrase_sans_espace"
                    confidence, targeted, reason = _context_confidence(normalized, kind)
                    return ModerationMatch(kind, confidence, targeted, reason)

        for max_gap, group_tokens, uses_no_space_script in self._groups:
            if uses_no_space_script:
                if self._ordered_substring_group(compact, group_tokens):
                    kind = "groupe_de_mots"
                    confidence, targeted, reason = _context_confidence(normalized, kind)
                    return ModerationMatch(kind, confidence, targeted, reason)
            elif self._ordered_token_group(tokens, group_tokens, max_gap):
                kind = "groupe_de_mots"
                confidence, targeted, reason = _context_confidence(normalized, kind)
                return ModerationMatch(kind, confidence, targeted, reason)

        # 26/11/2026 : le contexte d'un mot isolé se lit autour de CHAQUE
        # occurrence (8 mots), pas dans tout le texte — une candidature contenant
        # « fermer sa gueule (jrigole) » était jugée « attaque adressée » à cause
        # d'un « tu » d'une autre ligne. Revue Codex (PR #731) : on garde la
        # correspondance la PLUS forte du message ; une plaisanterie annoncée à
        # un endroit n'excuse pas une vraie insulte plus loin.
        meilleure: ModerationMatch | None = None
        # Revue Codex (PR #731) : calculé UNE fois (il relit tout le message) ;
        # dans la boucle, un message de 4000 caractères bloquait la boucle ~1,7 s.
        reduit_message = should_downgrade_dataset_match(text, "mot")
        recolles = set(_tokens_candidats(tokens)) - set(tokens)
        positions = list(enumerate(tokens)) + [(None, t) for t in recolles]
        for index, brut in positions:
            variantes = {brut}
            if index is not None:
                compacte = _compacter_repetitions(brut)
                variantes |= {compacte, brut.translate(_LEET_TOKEN), compacte.translate(_LEET_TOKEN)}
            for token in variantes:
                if token not in self._terms or (
                    len(token) < _MIN_STANDALONE_LENGTH and not _uses_no_space_script(token)
                ):
                    continue
                if token in _AMBIGUOUS_STANDALONE_TERMS:
                    continue
                if token in _MOTS_ORDINAIRES and not _DIT_DE_QUELQU_UN_RE.search(
                    " ".join(tokens[max(0, index - 4):index]) if index is not None else normalized
                ):
                    continue
                if index is None:
                    voisinage = normalized
                else:
                    debut = max(0, index - _RAYON_CONTEXTE)
                    voisinage = " ".join(tokens[debut:index + _RAYON_CONTEXTE + 1])
                confidence, targeted, reason = _context_confidence(voisinage, "mot")
                if _blague_annoncee(voisinage):
                    confidence = min(confidence, 0.30)
                    targeted, reason = False, "plaisanterie annoncée (« je rigole », « mdr »…)"
                if token in _TERMES_ORDINAIRES_SAUF_SI_CIBLE and not _attribue_a_quelquun(voisinage):
                    continue
                # Dans un long texte sans code, seul un « exemple » ou « je cite » PROCHE excuse.
                if reduit_message and (not long or "`" in text or any(
                    marqueur in voisinage for marqueur in _CONTEXT_MARKERS
                )):
                    candidat = ModerationMatch(
                        "mot_contextuel", min(confidence, 0.30), targeted,
                        "contexte explicatif ou citation probable",
                    )
                else:
                    candidat = ModerationMatch("mot", confidence, targeted, reason)
                if meilleure is None or candidat.confidence > meilleure.confidence:
                    meilleure = candidat
                    if meilleure.confidence >= 0.94:
                        return meilleure  # rien ne peut dépasser une attaque adressée
        return meilleure
