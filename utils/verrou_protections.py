"""« Sanctionner aussi les admins » activé = seul le propriétaire touche aux protections.

29/12/2026 (Jayden) : « quand on met sanctionner les admins, les protections restent
pour eux, ils n'ont pas le droit de désactiver ». Une trentaine d'écrans, commandes et
pages du dashboard écrivent ces réglages : le verrou est posé dans ``Database.execute``,
leur seul passage commun, et lit l'auteur dans ``sentrix_trace.ACTOR``. Sans auteur
(SentriX lui-même, démarrage, restauration), rien n'est bloqué.
"""
from __future__ import annotations

import re

from utils import sentrix_trace
from utils.checks import BotPermissionError

MESSAGE = "Protections verrouillées : propriétaire du serveur uniquement"

TABLES = (
    "automod_settings", "automod_exempt_roles", "automod_bot_allowlist", "automod_scope_rules",
    "antinuke_policy", "antinuke_whitelist", "v17_antinuke_whitelist", "trusted_members",
    "security_filter_bypass_roles", "security_filter_bypass_members", "security_filter_strict_channels",
    "antispam_exempt_roles", "antispam_protected_channels", "ignored_channels", "whitelist_domains",
    "user_immunity_settings", "sentrix_strict_epargnes", "sentrix_automod_strict",
    "honeypot_verification", "automatic_verification_v4", "raid_protect_settings", "sentrix_spam_thresholds",
    "v17_protected_members",
)
_ECRITURE = re.compile(
    r"\s*(?:insert(?:\s+or\s+(?!ignore\b)\w+)?\s+into|insert\s+or\s+ignore\s+into(?!\s+automod_settings\b)"
    rf"|replace\s+into|update|delete\s+from)\s+(?:{'|'.join(TABLES)})\b"
    # Ajouter un mot interdit reste libre : seul le retrait affaiblit la protection.
    r"|\s*delete\s+from\s+blacklist_words\b"
    # Son INSERT ne crée qu'une ligne par défaut, à la simple lecture des réglages.
    r"|\s*update\s+sentrix_security_v71\b"
    # Le reste de guild_config (bienvenue, niveaux, tickets) n'est pas une protection.
    r"|\s*update\s+guild_config\s+set\s+(?:verify_|verification_|security_level\b)",
    re.IGNORECASE,
)
_MODULE = re.compile(r"\s*(?:insert(?!\s+or\s+ignore\b)|replace|update|delete)\b.*\bmodule_settings\b", re.IGNORECASE | re.DOTALL)


def concerne(query: str, params=()) -> bool:
    """Une écriture de réglage de protection (la ligne vide créée par ensure_guild n'en est pas une)."""
    if sentrix_trace.ACTOR.get() is None:
        return False
    # Couper le module Sécurité entier couperait toutes les protections d'un coup.
    return _ECRITURE.match(str(query)) is not None or (
        any(p in ("security", "moderation") for p in params or ()) and _MODULE.match(str(query)) is not None
    )


async def verifier(automod, params) -> None:
    acteur = (sentrix_trace.ACTOR.get() or (None, ""))[0]
    if not acteur:
        return
    for valeur in params or ():
        guild = automod.bot.get_guild(int(valeur)) if isinstance(valeur, int) or str(valeur).isdecimal() else None
        if guild is None or automod.peut_changer_mode_strict(acteur, guild):
            continue
        if await automod.admins_soumis(guild.id):
            refus = sentrix_trace.REFUS.get()
            if refus is not None:
                refus.append(MESSAGE)
            raise BotPermissionError(MESSAGE)


async def controler(automod, query: str, params) -> None:
    if concerne(query, params):
        await verifier(automod, params)
