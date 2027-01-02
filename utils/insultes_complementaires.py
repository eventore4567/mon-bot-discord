"""Insultes absentes du dataset d'origine (27/12/2026), mesurées une par une.

Trois règles pour en ajouter :
- un MOT seul seulement s'il n'est ordinaire dans aucune langue (« كلب » = chien, « hora » = heure) ;
- sinon une EXPRESSION, qui vise forcément quelqu'un ;
- ``tests/test_insultes_langues_et_formes.py`` vérifie chaque entrée et les phrases banales.
"""
from __future__ import annotations

import re

MOTS = (
    # français, verlan, fautes
    "connard", "connards", "connasse", "connasses", "conasse", "batard", "batarde", "batards",
    "encule", "encules", "enculee", "salope", "salopes", "tepu", "tepus", "tassepe", "pouffiasse",
    "poufiasse", "tarlouze", "tafiole", "enfoire", "enfoires", "bougnoule", "bougnoules", "bougnoul", "youpin",
    # anglais
    "motherfucker", "motherfuckers", "mothafucka", "dickhead", "cocksucker", "kys",
    # espagnol, portugais, italien, roumain
    "malparido", "malparida", "mamahuevo", "hijueputa", "arrombado", "desgracado", "coglione",
    "coglioni", "stronzo", "stronza", "bagascia",
    # allemand, néerlandais
    "arschloch", "hurensohn", "hurensohne", "missgeburt", "wichser", "fotze", "kankerlijer",
    "klootzak", "kutwijf", "kankerhoer",
    # polonais, tchèque, serbo-croate
    "spierdalaj", "wypierdalaj", "skurwysyn", "skurwiel", "zkurvysyn", "zmrd",
    # russe, ukrainien
    "сука", "суки", "пидор", "пидорас", "пидарас", "уебок", "ублюдок", "шлюха", "мудак", "долбоеб",
    "далбаеб", "гнида", "нахуй", "blyat", "pidoras", "dolboeb",
    # turc
    "amk", "aminakoyim", "aminakoyayim", "orospu", "yarrak", "gavat",
    # arabe, darija, persan
    "شرموطة", "شرموط", "قحبة", "منيوك", "منيك", "متناك", "زامل", "کسکش", "مادرجنده",
    "sharmouta", "charmouta", "sharmuta", "kahba", "qahba", "nikomok", "nikmok",
    "dinmok", "kosomak", "kousomak", "zamel",
    # hindi, ourdou
    "bhenchod", "behenchod", "bhosdike", "chutiya", "chutiye", "gandu",
    # grec, coréen, japonais (le mot seul dans le message)
    "μαλακα", "μαλακας", "πουτανα", "γαμησου", "개새끼", "시발", "씨발놈", "死ね", "くたばれ",
    # indonésien
    "ngentot", "bangsat",
)

#: Mots blessants seulement quand on en traite quelqu'un : « t'es un déchet », pas « sors les déchets ».
_TRAITER_DE = ("sale", "espece de", "t es un", "t es une", "tu es un", "tu es une")
_NOMS = (
    "abruti", "abrutie", "attarde", "attardee", "cassos", "clochard", "clocharde", "triso", "dechet",
    "raclure", "fiotte", "suceur", "suceuse", "tass", "truie", "bicot", "debile", "trainee",
)

_FAMILLE = (
    "ta mere", "ta daronne", "ta reum", "ta maman", "ta mamie", "ta soeur", "ta race", "ta famille", "ta lignee",
    "ta grand mere", "ton pere", "ton daron", "ton reup", "ton frere", "tes morts", "tes parents", "tes ancetres",
    "tes darons", "vos meres", "vos daronnes", "vos races", "vos morts",
)

EXPRESSIONS = (
    *(f"{debut} {nom}" for debut in _TRAITER_DE for nom in _NOMS),
    *(f"{verbe} {qui}" for verbe in ("nique", "niquer", "niquez", "baise", "baiser", "encule") for qui in _FAMILLE),
    # 01/01/2027
    "gros abruti", "grosse abrutie", "pauvre abruti", "debile mental", "creve sale chien",
    "mange tes morts", "ta mere la p", "ta mere la pt", "ta mere la tass", "ferme ta bouche",
    "ta gle", "ta gl", "grosse pt", "sale pt", "sal pt", "bande de putes", "grosse truie",
    "sale autiste", "sale trisomique", "sale mongole", "sale porc", "sale chienne", "sale race",
    "sale renoi", "sale rebeu", "sale babtou", "fck u", "fck you", "fk u", "fk you", "fuk u", "fuk you",
    # français
    "nique ta mere", "niquer ta mere", "nike ta mere", "nique t mere", "nique ta daronne",
    "nique ta reum", "nique toi", "niquez vous", "fils de chien", "fils de chienne", "sale chien va",
    "espece de chien", "espece de merde", "sac a merde", "sous merde", "pauvre merde", "tas de merde",
    "trou du cul", "pauvre con", "sale con", "sale conne", "petit con", "gros con", "suicide toi",
    "va te suicider", "va te pendre", "sale enc", "espece d enc", "bande d enc", "t es un enc",
    "sale arabe", "sale juif", "sale negre", "sale noir", "sale gitan", "sale feuj", "sale gogol",
    "sale mongol", "espece de mongol", "ta mere la tchoin", "suce moi", "suce ma bite",
    "mange mes morts",
    # anglais
    "shut the fuck up", "you dick", "you cock", "you nazi", "go kill yourself", "go kill urself", "neck yourself", "fucking retard",
    "you retard", "you re a retard", "you are a retard", "ur a retard", "piece of shit",
    "your mom is a whore", "son of a bitch", "suck my dick", "fuck off", "fuck u",
    # espagnol, portugais, italien, roumain
    "hijo de puta", "hija de puta", "hijo de perra", "chinga tu madre", "tu puta madre", "vete a la mierda",
    "vai se foder", "vai tomar no cu", "filho da puta", "figlio di troia", "testa di cazzo",
    "pezzo di merda", "futu ti mortii", "futu ti morti", "du te n pula mea",
    # allemand, néerlandais, polonais, serbo-croate, albanais, hongrois
    "fick dich", "fick deine mutter", "halt die fresse", "halt die schnauze", "verpiss dich",
    "krijg kanker", "kanker op", "rot op", "pierdol sie", "jebac cie", "jebem ti mater",
    "jebem ti majku", "picka ti materina", "te qifsha nonen", "te qifsha motren",
    # russe, ukrainien
    "иди нахуй", "пошел нахуй", "пошла нахуй", "иди на хуй", "пошел на хуй", "йди нахуй",
    "cyka blyat", "suka blyat", "idi nahui", "idi nahuy",
    # turc
    "siktir git", "siktir lan", "amina koyim", "amina koyayim", "ananı sikeyim",
    # arabe, hébreu
    "كس امك", "كس اختك", "ابن الشرموطة", "ابن شرموطة", "ابن القحبة", "ابن الكلب", "ابن المتناكة",
    "يا كلب", "يا ابن الكلب", "نيك امك", "انيك امك", "بنت القحبة", "ولد القحبة", "الله يلعن امك",
    "בן זונה", "בת זונה", "כוס אמק", "כוס אמא שלך", "לך תזדיין",
    # arabe et darija en lettres latines
    "nik mok", "nik mouk", "nik omok", "nik yemak", "nik yemmak", "nik rebek", "nik din mok",
    "din mok", "dine mok", "in3al mok", "yn3al mok", "yn3al bouk", "kos omak", "kos omk", "koss omak",
    "kess omak", "kos ommak", "kess ommek", "ya kelb", "ya 9ahba", "ya kahba", "ya sharmouta",
    "wld l9ahba", "weld l9ahba", "ould l9ahba", "wled l9ahba", "ben l9ahba", "weld el kahba",
    "ould el kahba", "ya zamel", "suce mon zebi", "mange mon zebi", "sir t9awed", "sir tqawed",
    "ibn el sharmouta", "ibn sharmouta",
    # hindi, ourdou, vietnamien
    "मादरचोद", "बहनचोद", "teri maa ki chut", "teri maa ka bhosda", "teri maa ka bhosra", "địt mẹ", "đụ má", "dit me may", "du ma may",
    # grec, japonais, coréen, chinois
    "γαμω τη μανα σου", "αντε γαμησου", "死ねよ", "お前死ね", "クソ野郎", "니 애미", "니애미", "꺼져 병신",
    "你妈死了", "去死吧", "他妈的傻", "狗娘养的",
    # créole, wolof, indonésien, tagalog
    "langet manman w", "langet manmanw", "kounia manman w", "kounya manman w", "koukoun manman w",
    "katt sa ndeye", "domou haram", "doomu haraam", "putang ina mo", "tang ina mo",
)

#: Bloqués même sans viser personne ; l'IA peut annuler selon le contexte (Jayden, 28-29/12/2026).
MOTS_VULGAIRES = ("bite", "bites", "teub", "teubs", "zgeg", "zgegs", "zguegue", "zgueg", "zboub", "zob", "chibre", "baise")
#: Reconnus même coupés en morceaux : « ta gueu le », « co nnard », « b a i s e ».
MOTS_COUPES = frozenset((
    "gueule", "tagueule", "connard", "connards", "connasse", "encule", "encules", "enculer", "batard", "batards",
    "salope", "salopes", "pute", "putes", "nique", "niquer", "foutre", "bite", "zgeg", "zboub", "baise", "baiser",
    "bouffon", "pedale", "fdp", "ntm",
))
#: Deux vrais mots qui, collés, en donnent un autre : « j'ai pu te voir ».
COUPES_ORDINAIRES = frozenset((("pu", "te"), ("bi", "te"), ("bi", "tes")))
#: Après l'un d'eux, « ni que » est de la grammaire ; seul, c'est l'insulte coupée en deux.
NEGATIONS = {"ne", "n", "pas", "sans", "rien", "jamais", "aucun", "aucune"}
#: « bite » est aussi anglais (mordre) : jamais bloqué à côté d'un de ces mots.
ANGLAIS = frozenset(
    "the and of to in it is was are be he she they you your i my his her their this that "
    "dont don will would can could did does just not dog dogs snake bug bugs spider mosquito tick shark "
    "vampire zombie food size sized sound love first take took last little every quick grab have has had "
    "if when who one more another back".split()
)
#: Un mot anglais glissé dans une phrase française n'excuse rien : « ma bite dog ».
AUTOUR_FRANCAIS = {
    "ma", "ta", "sa", "mon", "ton", "son", "la", "le", "les", "une", "un", "des", "de", "du",
    "je", "tu", "il", "suce", "grosse", "petite",
}

#: Familles d'abréviations (01/01/2027, « nktmr » passait) : chacun écrit la sienne, une liste
#: ne suffit pas. « tmr » (demain), « f2p » et « nkt » seuls n'y entrent jamais.
_NIQUE = r"(?:je?|va)?(?:n[iy]?(?:qu?|k)e?r?|bz)"
_MERE = r"m(?:e?re?)?"
_FAMILLES = (
    (rf"{_NIQUE}ta?{_MERE}", "nique ta mere"),
    (rf"{_NIQUE}ta?{_MERE}la?p(?:u?te?)?", "nique ta mere la pute"),
    (rf"{_NIQUE}ta?gr?(?:and)?{_MERE}", "nique ta grand mere"),
    (rf"{_NIQUE}ta?ra?ce?", "nique ta race"),
    (rf"{_NIQUE}(?:te?s?)?mo?rts?", "nique tes morts"),
    (r"(?:je?|va)ntmr?|j?bstmr", "nique ta mere"),
    (r"ta?m(?:e?re?)?la?p(?:u?te?)?", "ta mere la pute"),
    (r"f(?:il?s?)?(?:de?|2)p(?:u?te?|u)s?", "fils de pute"),
)
FAMILLES = tuple((re.compile(motif), sens) for motif, sens in _FAMILLES)
#: Les mêmes, écrites en plusieurs mots : « nik tmr », « fils 2 pute ». « On les nique tmr » est un match.
FAMILLES_EN_MORCEAUX = (
    (re.compile(r"(?<!\bles )(?<!\ble )(?<!\bla )(?<!\bvous )\b(?:(?:nique|nk|nq) (?:tmr?|ta mr?|ta mere)|nkta? mr)\b"),
     "nique ta mere"),
    (re.compile(r"\b(?:jnique|jnik|jniq|nikes?|niques|niker) (?=(?:ta|ton|tes|vos) )"), "nique "),
    (re.compile(r"\bfils (?:2|d) ?(?=pute|chien)"), "fils de "),
    # Le message entier seulement : « le boss va mourir » est une phrase de jeu, et
    # « please don't kill yourself » un message d'aide.
    (re.compile(r"^(?:(?:allez )?va (?:mourir|crever)(?: toi)?|(?:just |pls |please )?kill (?:your ?self|urself))$"),
     "suicide toi"),
)


def sens_abrege(mot: str) -> str | None:
    """« nktmr », « jnqtm » -> « nique ta mere »."""
    return next((sens for motif, sens in FAMILLES if motif.fullmatch(mot)), None)


#: Mots lus même quand un symbole REMPLACE une lettre : « p*te », « c@nn@rd », « enc#lé ».
#: « bite » et « con » n'y sont pas : « b*te » (bête) et « c*n » sont trop courts pour trancher.
MOTS_MASQUES = (
    "connard", "connards", "connasse", "encule", "encules", "enculer", "batard", "batards", "salope", "salopes",
    "pute", "putes", "nique", "niquer", "gueule", "foutre", "mere", "daronne", "merde", "race", "suicide",
    "fuck", "fucking", "motherfucker", "bitch", "asshole", "nigger", "nigga",
)

#: Formes courtes et fautes, remplacées avant l'analyse.
ABREVIATIONS = {
    "vatefairefoutre": "va te faire foutre", "fuckyou": "fuck you", "vtfe": "va te faire encule", "tgle": "ta gueule", "ftgl": "ferme ta gueule",
    "enkl": "encule", "enclr": "encule", "connrd": "connard", "salpe": "salope",
    "hdp": "hijo de puta", "hpta": "hijueputa", "stfu": "shut the fuck up",
    "vsf": "vai se foder", "vtnc": "vai tomar no cu",
    "conar": "connard", "connar": "connard", "conard": "connard", "conars": "connards", "konar": "connard",
    "konnard": "connard", "batar": "batard", "salop": "salope",
    "enkule": "encule", "enkuler": "encule", "anculer": "encule", "ancule": "encule",
    "tgl": "ta gueule", "tagueule": "ta gueule", "tageule": "ta gueule", "taguele": "ta gueule",
    "geule": "gueule", "guele": "gueule", "geul": "gueule", "gueul": "gueule",
    "niquetamere": "nique ta mere", "niktamere": "nique ta mere", "niktamer": "nique ta mere",
    "9ahba": "kahba", "9a7ba": "kahba", "l9ahba": "kahba",
    "nictamere": "nique ta mere", "filsdepute": "fils de pute", "fisdepute": "fils de pute",
}

#: Cherchées À L'INTÉRIEUR d'un mot (« grosconnard », « connardos »). Longues et sans
#: équivalent ordinaire : « con » ou « pute » feraient tomber connexion et computer.
RACINES = (
    "connard", "connasse", "enculer", "encule", "batard", "niquetamere", "filsdepute", "motherfuck", "vatefairefoutre",
    "hurensohn", "arschloch", "hijodeputa", "fuckyou", "grossepute", "salepute", "tagueule",
    "nahui", "пидор", "нахуй",
)
#: Mots ordinaires qui contiennent une racine.
RACINES_EXCEPTIONS = ("abatard",)
