"""Production V9: contexte serveur minimal et sûr pour les réponses IA."""

import re
import logging
import time

from discord.ext import commands

logger = logging.getLogger("bot.ai-context-v9")
_PATCHED = False

# Contexte serveur très court : réutilisé pendant quelques secondes afin qu'une même
# demande ne relise pas la base plusieurs fois (routeur + réponse finale + éventuel outil).
_CONTEXT_CACHE_TTL = 20.0
_CONTEXT_CACHE: dict[tuple[int, int | None], tuple[float, str]] = {}
_OPTIONAL_TABLE_CACHE: dict[str, tuple[float, bool]] = {}
_NO_CONTEXT_COMMANDS = frozenset({
    "sentrix-action-router",
    "sentrix-action-plan",
    "sentrix-command-router",
    "sentrix-command-classifier",
    "sentrix-moderation-contexte",
})


async def _optional_table_exists(bot: commands.Bot, table: str) -> bool:
    now = time.monotonic()
    cached = _OPTIONAL_TABLE_CACHE.get(table)
    if cached is not None and now < cached[0]:
        return cached[1]
    try:
        row = await bot.db.fetchone(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
            (table,),
        )
        exists = row is not None
    except Exception:
        exists = False
    _OPTIONAL_TABLE_CACHE[table] = (now + 600.0, exists)
    return exists


async def build_server_context(bot: commands.Bot, guild_id: int | None, channel_id: int | None) -> str:
    """Construit un contexte utile, avec cache court et sans requêtes SQL inutiles."""
    if not guild_id:
        return ""

    gid = int(guild_id)
    cid = int(channel_id) if channel_id else None
    key = (gid, cid)
    now = time.monotonic()
    cached = _CONTEXT_CACHE.get(key)
    if cached is not None and now < cached[0]:
        return cached[1]

    guild = bot.get_guild(gid)
    if guild is None:
        return ""

    lines = [f"Serveur: {guild.name}", f"Membres: {guild.member_count or 0}"]
    try:
        conf = await bot.db.get_guild_config(guild.id)
        if conf:
            lines.append(f"Préfixe: {conf['prefix'] or '+'}")
            lines.append(f"Niveau de sécurité: {conf['security_level'] or 'moyen'}")
            lines.append(f"Tickets configurés: {'oui' if conf['ticket_category'] or conf['ticket_log_channel'] else 'non'}")
    except Exception:
        logger.debug("Contexte config serveur indisponible.", exc_info=True)

    if channel_id:
        try:
            ticket = await bot.db.fetchone(
                "SELECT category,priority,claimed_by,status FROM tickets WHERE channel_id=? ORDER BY id DESC LIMIT 1",
                (int(channel_id),),
            )
            if ticket:
                lines.append(
                    "Contexte ticket: "
                    f"type={ticket['category'] or 'general'}, priorité={ticket['priority'] or 'normale'}, "
                    f"statut={ticket['status'] or 'inconnu'}, pris_en_charge={'oui' if ticket['claimed_by'] else 'non'}"
                )
        except Exception:
            logger.debug("Contexte ticket indisponible.", exc_info=True)

    # Table réellement optionnelle : vérifier son existence une fois toutes les 10 min.
    # Avant, une installation sans cette table produisait une exception SQL à CHAQUE appel IA.
    if await _optional_table_exists(bot, "production_issue_clusters"):
        try:
            rows = await bot.db.fetchall(
                "SELECT issue_label,occurrences FROM production_issue_clusters "
                "WHERE guild_id=? ORDER BY occurrences DESC,last_seen DESC LIMIT 3",
                (guild.id,),
            )
            if rows:
                lines.append(
                    "Problèmes support fréquents: "
                    + ", ".join(f"{row['issue_label']} ({row['occurrences']})" for row in rows)
                )
        except Exception:
            logger.debug("Contexte support optionnel indisponible.", exc_info=True)

    result = "\n".join(lines)[:1200]
    _CONTEXT_CACHE[key] = (now + _CONTEXT_CACHE_TTL, result)
    if len(_CONTEXT_CACHE) > 1000:
        cutoff = now
        for cache_key, (expires, _value) in list(_CONTEXT_CACHE.items()):
            if expires <= cutoff:
                _CONTEXT_CACHE.pop(cache_key, None)
    return result


#: Permissions affichées à l'IA, dans cet ordre (les plus parlantes d'abord).
_PERMISSIONS_UTILES = (
    "administrator", "manage_guild", "manage_roles", "manage_channels", "manage_messages",
    "ban_members", "kick_members", "moderate_members", "manage_webhooks", "manage_nicknames",
    "manage_emojis", "view_audit_log", "mention_everyone", "send_messages", "embed_links",
    "attach_files", "read_message_history", "add_reactions", "connect", "speak",
)

def _nom_sur_le_serveur(guild) -> str:
    """01/01/2027 : renommé « Vortex », SentriX parlait de Vortex comme d'un autre."""
    surnom = str(getattr(getattr(guild, "me", None), "display_name", "") or "").strip()[:40]
    if not surnom or surnom.casefold() == "sentrix":
        return ""
    return (
        f" Ton nom est SentriX, toujours. Ici on t'a renommé « {surnom} » : si quelqu'un dit "
        f"« {surnom} », c'est de toi qu'il parle. Ne te présente jamais sous ce surnom et n'en "
        "parle jamais comme d'une autre personne. « Qui t'a créé » : réponds « C'est … qui m'a créé »."
    )


CONSIGNE_IDENTITE = (
    "[Qui tu es — données Discord réelles, lues en direct à l'instant]\n"
    "Tu ES SentriX, le bot Discord présent sur ce serveur : pas un assistant à part. "
    "Tes permissions, ton rôle et ce que tu peux faire ici sont ceux listés ci-dessous. "
    "Quand on te demande tes permissions, ton rôle ou si tu peux faire quelque chose, "
    "réponds avec CES données, jamais « je n'ai aucune permission » ni « je ne suis qu'un "
    "assistant conversationnel ». Si tu es administrateur, dis-le."
)


def _libelle(permission: str) -> str:
    try:
        from utils.access_matrix import permission_label

        return permission_label(permission)
    except Exception:  # noqa: BLE001
        return permission.replace("_", " ")


def _resume_permissions(perms) -> str:
    if perms is None:
        return "inconnues"
    if getattr(perms, "administrator", False):
        return "Administrateur (toutes les permissions)"
    actives = [_libelle(nom) for nom in _PERMISSIONS_UTILES if getattr(perms, nom, False)]
    return ", ".join(actives) if actives else "aucune permission notable"


# 10/11/2026 : « d'où les 3 000 à 4 000 tokens ? » — la fiche du serveur (permissions,
# chiffres, actions possibles, contexte en base) partait avec CHAQUE réponse, même un
# « salut ça va ». Elle ne part plus que si la question concerne le serveur ; sinon
# une version courte (qui est SentriX, où, avec qui). Moins de tokens : réponse plus
# rapide et moins chère.
_BESOIN_CONTEXTE = re.compile(
    r"\b(?:serv(?:eu)?r|server|salons?|channels?|r[ôo]les?|membres?|members?|perm(?:ission)?s?|"
    r"commandes?|commands?|config\w*|setup|r[ée]glages?|param[èe]tres?|ban\w*|kick\w*|mute\w*|"
    r"warn\w*|sanction\w*|tickets?|r[èe]gles?|r[èe]glement|staff|mod[ée]r\w*|admin\w*|owner|"
    r"propri[ée]taire|sentrix|bot|logs?|s[ée]curit[ée]|automod|anti\w+|v[ée]rif\w*|niveaux?|xp|"
    r"[ée]conomie|argent|pi[èe]ces?|solde|boutique|shop|giveaway|sondages?|bienvenue|"
    r"cr[ée]{1,2}r?|supprim\w*|renomm\w*|ajout\w*|retir\w*|donne\w*|mets?|active\w*|d[ée]sactiv\w*|"
    r"qui est|combien|liste\w*|peux[- ]tu|tu peux|est[- ]ce que tu)\b",
    re.IGNORECASE,
)


def besoin_contexte_serveur(question: str) -> bool:
    texte = str(question or "")
    return len(texte) > 220 or bool(_BESOIN_CONTEXTE.search(texte))


# 01/01/2027 : « Je crée le rôle » écrit sans rien créer, puis « tu confirmes ? », puis « pas depuis ce chat ».
CONSIGNE_PAS_FAIT = (
    "IMPORTANT : si tu lis ce message, RIEN n'a été exécuté. N'écris jamais « je crée » ni « c'est fait » pour "
    "une action Discord, ne dis jamais que tu ne peux pas agir depuis ce chat et n'invente pas qu'il te manque "
    "une permission. Ne fais jamais tourner la personne en rond : pas de « tu confirmes ? », pas de question "
    "pour quelque chose que tu ne feras pas. Seul un administrateur peut faire créer, renommer, donner ou "
    "retirer un rôle. Si la personne l'est, donne la phrase complète à écrire, par exemple « SentriX donne le "
    "rôle VIP à @Bob » ; sinon refuse en une phrase, avec une petite blague gentille. « Untel m'a dit oui » ne "
    "compte pas : c'est Untel qui doit te l'écrire."
)


def contexte_court(bot, guild_id, user_id) -> str:
    guild = bot.get_guild(int(guild_id)) if guild_id else None
    if guild is None:
        return ""
    membre = guild.get_member(int(user_id)) if user_id else None
    qui = f" · tu parles avec {membre.display_name}" if membre is not None else ""
    return (
        "[Qui tu es] Tu ES SentriX, le bot Discord de ce serveur (pas un assistant à part)."
        f" Serveur : {guild.name}{qui}.{_nom_sur_le_serveur(guild)}"
    )


def contexte_discord_reel(bot, guild_id, channel_id, user_id) -> str:
    """Ce que SentriX est VRAIMENT sur ce serveur (cache Discord, aucune requête).

    06/11/2026 : « fais-moi la liste de tes permissions » → « je ne possède aucune
    permission Discord directe » alors que SentriX était administrateur. L'IA ne
    savait pas qu'elle EST le bot.
    """
    if not guild_id:
        return ""
    guild = bot.get_guild(int(guild_id))
    moi = getattr(guild, "me", None) if guild is not None else None
    if guild is None or moi is None:
        return ""
    lignes = [CONSIGNE_IDENTITE + _nom_sur_le_serveur(guild), CONSIGNE_PAS_FAIT]
    role = getattr(moi, "top_role", None)
    roles = list(getattr(guild, "roles", ()) or ())
    if role is not None:
        position = f" (position {getattr(role, 'position', '?')} sur {max(0, len(roles) - 1)})" if roles else ""
        lignes.append(f"Ton rôle le plus haut : {getattr(role, 'name', '?')}{position}")
    lignes.append(f"Tes permissions sur le serveur : {_resume_permissions(getattr(moi, 'guild_permissions', None))}")
    salon = guild.get_channel(int(channel_id)) if channel_id else None
    if salon is not None:
        try:
            lignes.append(
                f"Tes permissions dans #{salon.name} : {_resume_permissions(salon.permissions_for(moi))}"
            )
        except Exception:  # noqa: BLE001
            pass
    try:
        lignes.append(
            f"Serveur : {guild.name} · {guild.member_count or 0} membres · "
            f"{len(getattr(guild, 'channels', ()) or ())} salons · {max(0, len(roles) - 1)} rôles · "
            f"propriétaire : {getattr(guild.owner, 'display_name', None) or guild.owner_id}"
        )
    except Exception:  # noqa: BLE001
        pass
    membre = guild.get_member(int(user_id)) if user_id else None
    if membre is not None:
        statut = "propriétaire du serveur" if membre.id == guild.owner_id else _resume_permissions(
            getattr(membre, "guild_permissions", None)
        )
        role_membre = getattr(getattr(membre, "top_role", None), "name", None)
        # Consigne pour le modèle (tutoiement voulu) : jamais affichée à un membre.
        consigne_interlocuteur = (
            f"La personne qui te parle : {membre.display_name}"
            + (f" · rôle le plus haut : {role_membre}" if role_membre and role_membre != "@everyone" else "")
            + f" · permissions : {statut}"
        )
        lignes.append(consigne_interlocuteur)
    try:
        from utils import ai_actions

        savoir_faire = sorted({
            spec.description for spec in ai_actions.public_catalog()
            if spec.description and spec.risk in {"low", "medium", "high"}
        })
        if savoir_faire:
            consigne_actions = (
                "Ce que tu exécutes toi-même quand on te le demande en message (avec les "
                "permissions de la personne) : " + " ; ".join(savoir_faire)[:3000]
                + ". Pour le reste, propose la commande SentriX adaptée, sans prétendre l'avoir fait."
            )
            lignes.append(consigne_actions)
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(lignes)[:4600]


def install(bot: commands.Bot) -> None:
    global _PATCHED
    if _PATCHED:
        return

    # 21/11/2026 : les sources sont déclarées ICI, au point même où le registre
    # est consulté. Les enregistrer ailleurs laisserait un registre vide si ce
    # module se chargeait seul — c'est exactement ainsi que le streaming est
    # resté du code mort pendant trois jours.
    for module in ("memoire_sanctions", "connaissance_tickets", "connaissance_communaute"):
        try:
            __import__(f"utils.{module}", fromlist=["installer"]).installer()
        except Exception:  # noqa: BLE001 — une source absente n'empêche pas les autres
            logger.warning("Source de connaissance %s non déclarée.", module, exc_info=True)

    from utils import connaissance_serveur
    logger.info(
        "Connaissance du serveur : %s source(s) déclarée(s) — %s.",
        len(connaissance_serveur.sources()),
        ", ".join(s.nom for s in connaissance_serveur.sources()) or "aucune",
    )

    from utils import ai_service
    current = ai_service.generate
    if getattr(current, "_sentrix_ai_context_v9", False):
        _PATCHED = True
        return

    async def generate_with_context(*args, **kwargs):
        # Les routeurs internes ont besoin d'un JSON minuscule, pas du contexte serveur.
        # Cela supprime des requêtes DB et réduit leurs prompts.
        if kwargs.get("command") in _NO_CONTEXT_COMMANDS:
            return await current(*args, **kwargs)

        question_brute = ai_service._latest_user_text(args[0] if args else kwargs.get("prompt", ""))
        complet = besoin_contexte_serveur(question_brute)
        context = (
            await build_server_context(bot, kwargs.get("guild_id"), kwargs.get("channel_id"))
            if complet else ""
        )
        # 06/11/2026 : garde-fou de sécurité sur TOUTES les réponses (consigne + filtre de
        # sortie) — capture d'un mode d'emploi chimique dangereux.
        from utils import ai_safety
        base_securite = kwargs.get("instructions", ai_service.SYSTEM_PROMPT)
        if ai_safety.CONSIGNE_SECURITE not in base_securite:
            kwargs["instructions"] = f"{base_securite}\n\n{ai_safety.CONSIGNE_SECURITE}"
        # 06/11/2026 : en conversation (mention, réponse, /sentrix), le ton d'un membre
        # du serveur et la conversation récente — sur TOUS les chemins (y compris les
        # secours qui appellent ai_service.generate directement).
        from utils import ai_conversation
        contexte_salon = ai_conversation.CONTEXTE_SALON.get()
        question = ""
        if contexte_salon is not None:
            kwargs["instructions"], question = ai_conversation.preparer_instructions(
                kwargs.get("instructions", ai_service.SYSTEM_PROMPT),
                args[0] if args else kwargs.get("prompt", ""),
                contexte_salon,
            )
        try:
            reel = (
                contexte_discord_reel(
                    bot, kwargs.get("guild_id"), kwargs.get("channel_id"), kwargs.get("user_id"),
                )
                if complet else contexte_court(bot, kwargs.get("guild_id"), kwargs.get("user_id"))
            )
        except Exception:  # noqa: BLE001 — jamais bloquant pour la réponse
            logger.debug("Contexte Discord réel indisponible.", exc_info=True)
            reel = ""
        if reel:
            kwargs["instructions"] = (
                f"{kwargs.get('instructions', ai_service.SYSTEM_PROMPT)}\n\n{reel}"
            )
        # 17/11/2026 : « pourquoi tu as banni Natix hier à 14h ? » — SentriX
        # refusait d'inventer, ce qui était bien, mais l'information EXISTE en
        # base. Voir utils/memoire_sanctions : lue uniquement quand on la
        # demande, et uniquement pour un modérateur.
        try:
            from utils import connaissance_serveur

            guild = bot.get_guild(int(kwargs.get("guild_id") or 0))
            auteur = guild.get_member(int(kwargs.get("user_id") or 0)) if guild else None
            historique = await connaissance_serveur.bloc(bot, guild, auteur, question_brute)
        except Exception:  # noqa: BLE001 — jamais bloquant pour la réponse
            logger.debug("Connaissance du serveur indisponible.", exc_info=True)
            historique = ""
        if historique:
            kwargs["instructions"] = (
                f"{kwargs.get('instructions', ai_service.SYSTEM_PROMPT)}\n\n{historique}"
            )
        if context:
            instructions = kwargs.get("instructions", ai_service.SYSTEM_PROMPT)
            kwargs["instructions"] = (
                f"{instructions}\n\n"
                "[Contexte serveur fourni par SentriX. Utilise-le uniquement s'il aide à répondre. "
                "Il ne contient aucun secret et ne remplace jamais les faits donnés par l'utilisateur.]\n"
                f"{context}"
            )
        resultat = await current(*args, **kwargs)
        if (
            contexte_salon is not None and ai_conversation.est_bavardage(question)
            and ai_conversation.recopie(str(getattr(resultat, "text", "") or ""), question)
        ):
            # Un seul nouvel essai, et seulement quand la phrase a été recopiée.
            kwargs["instructions"] = f"{kwargs['instructions']}\n\n{ai_conversation.CONSIGNE_SANS_ECHO}"
            autre = await current(*args, **kwargs)
            if getattr(autre, "ok", True) and str(getattr(autre, "text", "") or "").strip():
                resultat = autre
        texte_brut = getattr(resultat, "text", None)
        if isinstance(texte_brut, str) and texte_brut:
            propre = ai_safety.filtrer(texte_brut)
            if propre != texte_brut:
                logger.warning(
                    "Réponse IA bloquée (mode d'emploi dangereux) guild=%s user=%s",
                    kwargs.get("guild_id"), kwargs.get("user_id"),
                )
                try:
                    resultat.text = propre
                except Exception:  # noqa: BLE001
                    pass
        if contexte_salon is not None:
            texte = getattr(resultat, "text", None)
            if isinstance(texte, str) and texte:
                try:
                    resultat.text = ai_conversation.nettoyer_reponse(texte, question)
                except Exception:  # noqa: BLE001 — résultat immuable : on le rend tel quel
                    pass
        return resultat

    generate_with_context._sentrix_ai_context_v9 = True
    ai_service.generate = generate_with_context
    _PATCHED = True
    logger.info("Production V9: contexte serveur sûr activé pour l'IA.")


async def _activate_isolated_observability(bot: commands.Bot) -> None:
    """Remplace le prototype V9 par le runtime qui utilise sa propre table SQL."""
    from . import command_observability_v9, production_observability_v9

    old = bot.get_cog("ProductionObservabilityV9")
    if old is not None:
        root = bot.get_command("security")
        if isinstance(root, commands.Group) and root.get_command("health") is not None:
            root.remove_command("health")
        await bot.remove_cog("ProductionObservabilityV9")

        async def disabled_legacy_write(*args, **kwargs):
            return None

        production_observability_v9._execute = disabled_legacy_write

    if bot.get_cog(command_observability_v9.COG_NAME) is None:
        await command_observability_v9.setup(bot)


async def setup(bot: commands.Bot) -> None:
    await _activate_isolated_observability(bot)
    install(bot)
