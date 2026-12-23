"""Modération : réponses courtes, déduplication et implémentation unique de +clear.

Avant cette refonte :
- chaque sanction répondait par un panneau complet (bannière + fiche) DANS le salon de
  la commande, en plus du même panneau dans les logs ;
- la déduplication des doubles clics vivait dans un wrapper générique
  (cogs/v17_moderation_security) posé APRÈS la construction des commandes slash, ce qui
  faisait diverger le callback `/` du callback `+` ;
- +clear avait trois implémentations concurrentes (cogs/moderation.py, help_clear_fix_v80,
  utils/sentrix_runtime._patch_clear), la dernière posée gagnant sans journal.

Désormais : une ligne de texte dans le salon, la fiche complète dans les logs, et une
seule implémentation par commande dans cogs/moderation.py.
"""
from __future__ import annotations

import asyncio
import inspect
import os
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402
from discord.ext import commands  # noqa: E402

from cogs import moderation as moderation_module  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_clear_cooldowns():
    # Cooldown de clear métier conservé en production, isolé entre les tests.
    moderation_module._CLEAR_COOLDOWNS.clear()
    yield
    moderation_module._CLEAR_COOLDOWNS.clear()
from cogs import runtime_consistency_v57, v17_moderation_security  # noqa: E402
from cogs.moderation import Moderation  # noqa: E402
from utils import log_service, sentrix_panels as panels  # noqa: E402


def _cog() -> Moderation:
    cog = Moderation.__new__(Moderation)
    cog.bot = Mock()
    cog._recent_sanctions = {}
    return cog


def _ctx(*, interaction=None, guild_id: int = 42) -> Mock:
    ctx = Mock(spec=commands.Context)
    ctx.guild = Mock(id=guild_id)
    ctx.author = Mock(id=1, mention="<@1>")
    ctx.interaction = interaction
    ctx.message = None
    channel = Mock(spec=discord.TextChannel)
    channel.id = 999
    channel.name = "général"
    channel.mention = "<#999>"
    ctx.channel = channel
    return ctx


# ------------------------------------------------------------------ dédoublonnage

def test_double_sanction_bloquee_dans_la_fenetre_puis_autorisee():
    cog = _cog()
    ctx = _ctx()
    assert cog._sanction_duplicate(ctx, "ban", 7) is False
    assert cog._sanction_duplicate(ctx, "ban", 7) is True
    # Une autre cible ou une autre action n'est pas concernée.
    assert cog._sanction_duplicate(ctx, "ban", 8) is False
    assert cog._sanction_duplicate(ctx, "kick", 7) is False
    # Un autre serveur non plus.
    assert cog._sanction_duplicate(_ctx(guild_id=43), "ban", 7) is False


def test_dedoublonnage_expire_apres_la_fenetre():
    cog = _cog()
    ctx = _ctx()
    cog._sanction_duplicate(ctx, "warn", 7)
    cog._recent_sanctions[(42, "warn", 7)] -= Moderation.SANCTION_DUPLICATE_TTL + 1
    assert cog._sanction_duplicate(ctx, "warn", 7) is False


def test_les_wrappers_externes_de_sanction_sont_retires():
    """Ni v17 ni v57 ne remplacent plus les callbacks : plus de divergence + / possible."""
    assert "_sentrix_v17_dedupe" not in inspect.getsource(v17_moderation_security)
    assert "_install_mute_duration_compat" not in inspect.getsource(runtime_consistency_v57)
    from cogs import help_clear_fix_v80
    from utils import sentrix_runtime
    assert "_clear_v80" not in inspect.getsource(help_clear_fix_v80)
    assert "_patch_clear" not in inspect.getsource(sentrix_runtime)


# ------------------------------------------------------------------ durée naturelle

def test_mute_accepte_une_duree_francaise_en_deux_mots():
    assert Moderation._normalise_prefix_duration("10", "minutes") == ("10 minutes", "Aucune raison")
    assert Moderation._normalise_prefix_duration("2", "heures spam répété") == ("2 heures", "spam répété")
    assert Moderation._normalise_prefix_duration("10m", "spam") == ("10m", "spam")


# ------------------------------------------------------------------ réponses courtes

@pytest.mark.asyncio
async def test_ban_envoie_une_carte_compacte_et_journalise_la_fiche_complete():
    cog = _cog()
    cog._ack = AsyncMock()
    cog._get_sanction_dm_template = AsyncMock(return_value=None)
    cog.log_sanction = AsyncMock(return_value=discord.Embed(title="fiche"))
    ctx = _ctx()
    membre = Mock(spec=discord.Member)
    membre.id = 7
    membre.mention = "<@7>"
    # 30/10/2026 : /ban valide la hiérarchie AVANT le panneau ; ce scénario
    # de succès doit représenter un auteur et un bot réellement au-dessus.
    ctx.author.guild = ctx.guild
    ctx.guild.owner_id = 99
    ctx.author.top_role = 20
    membre.top_role = 10
    ctx.guild.me.top_role = 30
    outcome = SimpleNamespace(executed=True, hierarchy_error=None, case_number=12)

    with patch.object(moderation_module.moderation_service, "ban", AsyncMock(return_value=outcome)), \
         patch.object(panels, "texte_court", AsyncMock()) as court, \
         patch.object(panels, "phrase_libre", AsyncMock()) as envoyer:
        await Moderation.ban.callback(cog, ctx, membre, raison="spam")

    cog.log_sanction.assert_awaited_once()
    court.assert_not_awaited()
    envoyer.assert_awaited_once()
    assert envoyer.await_args.args[1] == "🔨 <@7> a été banni. Motif : spam."


@pytest.mark.asyncio
async def test_refus_hierarchie_est_une_erreur_courte_ephemere():
    cog = _cog()
    cog._ack = AsyncMock()
    cog._get_sanction_dm_template = AsyncMock(return_value=None)
    cog.log_sanction = AsyncMock()
    ctx = _ctx()
    membre = Mock(spec=discord.Member)
    membre.id = 7
    membre.mention = "<@7>"
    outcome = SimpleNamespace(executed=False, hierarchy_error="Ce membre est au-dessus de vous.")

    # 25/11/2026 : les réponses de modération sont des phrases libres.
    with patch.object(moderation_module.moderation_service, "kick", AsyncMock(return_value=outcome)), \
         patch.object(panels, "phrase_libre", AsyncMock()) as court:
        await Moderation.kick.callback(cog, ctx, membre, raison="x")

    cog.log_sanction.assert_not_awaited()
    assert court.await_args.args[1] == "Ce membre est au-dessus de vous."
    assert court.await_args.kwargs.get("ephemere") is True


@pytest.mark.asyncio
async def test_second_appel_immediat_ne_sanctionne_pas_deux_fois():
    cog = _cog()
    cog._ack = AsyncMock()
    cog._get_sanction_dm_template = AsyncMock(return_value=None)
    cog.log_sanction = AsyncMock(return_value=discord.Embed())
    ctx = _ctx()
    membre = Mock(spec=discord.Member)
    membre.id = 7
    membre.mention = "<@7>"
    outcome = SimpleNamespace(executed=True, hierarchy_error=None, case_number=1)
    service = AsyncMock(return_value=outcome)

    with patch.object(moderation_module.moderation_service, "warn", service), \
         patch.object(panels, "texte_court", AsyncMock()), \
         patch.object(panels, "envoyer", AsyncMock()):
        cog.bot.db.get_guild_config = AsyncMock(return_value=None)
        outcome.role_assigned = False
        outcome.role_error = None
        outcome.total_warnings = 1
        outcome.auto_ban_triggered = False
        await Moderation.warn.callback(cog, ctx, membre, raison="a")
        await Moderation.warn.callback(cog, ctx, membre, raison="a")

    assert service.await_count == 1


def _texte_envoye(kwargs) -> str:
    """Le texte d'un envoi, qu'il parte en texte brut ou en carte courte
    (CARTES_COURTES, 22/10/2026 : le texte est alors dans un TextDisplay)."""
    morceaux = [str(kwargs.get("content") or "")]
    pile = [kwargs.get("view")]
    while pile:
        element = pile.pop()
        if element is None:
            continue
        if isinstance(element, discord.ui.TextDisplay):
            morceaux.append(element.content)
        pile.extend(getattr(element, "children", []) or [])
    return "\n".join(m for m in morceaux if m)


# ------------------------------------------------------------------ texte_court

@pytest.mark.asyncio
async def test_texte_court_ne_notifie_jamais_et_suit_la_surface():
    ctx = SimpleNamespace(interaction=None, send=AsyncMock())
    await panels.texte_court(ctx, "<@7> a été banni.", supprimer_apres=4)
    kwargs = ctx.send.await_args.kwargs
    assert _texte_envoye(kwargs) == "<@7> a été banni."
    assert kwargs["allowed_mentions"].users is False
    assert kwargs["delete_after"] == 4.0

    response = Mock(spec=discord.InteractionResponse)
    response.is_done.return_value = True
    parent = SimpleNamespace(followup=SimpleNamespace(send=AsyncMock()))
    response._parent = parent
    await panels.texte_court(response, "ok", ephemere=True)
    assert parent.followup.send.await_args.kwargs["ephemeral"] is True


# ------------------------------------------------------------------ clear

def _message(message_id: int, *, age_jours: int = 0) -> Mock:
    message = Mock(spec=discord.Message)
    message.id = message_id
    message.created_at = discord.utils.utcnow() - timedelta(days=age_jours)
    message.delete = AsyncMock()
    message.content = f"m{message_id}"
    message.author = Mock(display_name="a", id=5)
    message.attachments = []
    return message


def _clear_ctx(messages: list, *, interaction=None) -> Mock:
    ctx = _ctx(interaction=interaction)

    async def historique(limit=None):
        for message in messages[:limit]:
            yield message

    ctx.channel.history = historique
    ctx.channel.purge = AsyncMock(return_value=list(messages))
    ctx.channel.delete_messages = AsyncMock()
    progress = _message(999999999)
    progress.edit = AsyncMock()
    ctx.channel.send = AsyncMock(return_value=progress)
    return ctx


def test_clear_preview_separe_les_messages_en_petites_cartes_lisibles():
    messages = [_message(11), _message(12)]
    messages[0].content = "première ligne\ndeuxième ligne"
    messages[1].content = "@everyone reste du texte"

    preview = Moderation._clear_preview(messages)

    assert "╭ **#1 · a**" in preview
    assert "╰ `ID 11`" in preview
    assert "\n\n╭ **#2 · a**" in preview
    assert "première ligne deuxième ligne" in preview
    assert "@\u200beveryone" in preview


@pytest.mark.asyncio
async def test_clear_repond_avant_le_journal_marque_les_purges_et_supprime_sans_relire():
    cog = _cog()
    messages = [_message(i) for i in range(1, 11)]
    ctx = _clear_ctx(messages)
    ordre: list[str] = []

    async def faux_texte(*args, **kwargs):
        ordre.append("reponse")

    async def faux_log(contexte, msgs, *, requested):
        ordre.append("journal")

    with patch.object(panels, "texte_court", faux_texte), patch.object(cog, "_send_clear_log", faux_log):
        await Moderation.clear.callback(cog, ctx, 10)
        await asyncio.sleep(0.05)

    # La confirmation part avant le journal ; plus de message « en cours »
    # (deux appels de moins sur le chemin critique).
    assert ordre == ["reponse", "journal"]
    ctx.channel.send.assert_not_awaited()
    ctx.channel.delete_messages.assert_awaited_once()
    ctx.channel.purge.assert_not_awaited()
    assert all(log_service.is_purged(m.id) for m in messages)


@pytest.mark.asyncio
async def test_clear_un_message_ou_trop_vieux():
    cog = _cog()
    cog._send_clear_log = AsyncMock()
    seul = [_message(1)]
    with patch.object(panels, "texte_court", AsyncMock()):
        ctx = _clear_ctx(seul)
        await Moderation.clear.callback(cog, ctx, 1)
    seul[0].delete.assert_awaited_once()
    ctx.channel.delete_messages.assert_not_awaited()

    # Deux scénarios indépendants : une seconde exécution immédiate est
    # normalement refusée par le cooldown métier.
    moderation_module._CLEAR_COOLDOWNS.clear()
    vieux = [_message(2, age_jours=20), _message(3)]
    ctx = _clear_ctx(vieux)
    with patch.object(panels, "texte_court", AsyncMock()):
        await Moderation.clear.callback(cog, ctx, 2)
    # La purge traite les messages de plus de 14 jours individuellement :
    # Discord ne les accepte pas dans un bulk delete.
    vieux[0].delete.assert_awaited_once()
    vieux[1].delete.assert_awaited_once()
    ctx.channel.purge.assert_not_awaited()


@pytest.mark.asyncio
async def test_clear_slash_est_ephemere_et_prefixe_temporaire():
    cog = _cog()
    cog._send_clear_log = AsyncMock()
    interaction = SimpleNamespace(
        response=SimpleNamespace(is_done=lambda: False, defer=AsyncMock()),
        original_response=AsyncMock(return_value=SimpleNamespace(id=99999999)),
    )
    ctx = _clear_ctx([_message(1), _message(2)], interaction=interaction)
    with patch.object(panels, "texte_court", AsyncMock()) as court:
        await Moderation.clear.callback(cog, ctx, 2)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    assert court.await_args.kwargs.get("ephemere") is True
    assert court.await_args.args[1] == "2 message(s) supprimé(s)."

    moderation_module._CLEAR_COOLDOWNS.clear()
    ctx = _clear_ctx([_message(1), _message(2), _message(3)])
    ctx.message = _message(3)
    with patch.object(panels, "texte_court", AsyncMock()) as court:
        await Moderation.clear.callback(cog, ctx, 2)
    # Le message de commande est supprimé, sans entrer dans le décompte.
    ctx.message.delete.assert_not_awaited()
    assert ctx.message in ctx.channel.delete_messages.await_args.args[0]
    assert court.await_args.args[1] == "2 message(s) supprimé(s)."
    assert court.await_args.kwargs.get("supprimer_apres") == 4


@pytest.mark.asyncio
async def test_un_journal_en_erreur_ne_remonte_pas_a_l_utilisateur():
    cog = _cog()
    cog._send_clear_log = AsyncMock(side_effect=RuntimeError("transport HS"))
    ctx = _clear_ctx([_message(1)])
    await cog._log_clear_safely(ctx, [], 1)  # ne lève pas


def test_les_logs_ignorent_les_messages_purges():
    log_service.mark_purged([111, 112])
    assert log_service.is_purged(111)
    assert not log_service.is_purged(113)
    log_service._purged_message_ids[112] = 0.0  # expiré
    assert not log_service.is_purged(112)


@pytest.mark.asyncio
async def test_clear_supprime_les_vieux_messages_en_parallele():
    """Messages de plus de 14 jours : un appel chacun, mais pas enchaînés."""
    en_cours = 0
    pic = 0

    async def lent():
        nonlocal en_cours, pic
        en_cours += 1
        pic = max(pic, en_cours)
        await asyncio.sleep(0.05)
        en_cours -= 1

    vieux = [_message(i, age_jours=20) for i in range(1, 9)]
    for message in vieux:
        message.delete = AsyncMock(side_effect=lent)
    ctx = _clear_ctx(vieux)
    debut = asyncio.get_running_loop().time()
    await Moderation._purge_messages(ctx, vieux)
    duree = asyncio.get_running_loop().time() - debut

    assert all(m.delete.await_count == 1 for m in vieux)
    assert pic > 1 and duree < 0.05 * len(vieux) / 2
    assert ctx._sentrix_purge_unitaire == len(vieux)


@pytest.mark.asyncio
async def test_clear_repond_sans_attendre_les_vieux_messages(monkeypatch):
    """21/12/2026 : mesuré à 4,4 s en production sur 7 vieux messages, que Discord
    oblige à supprimer un par un. La réponse part avant la fin, le journal après."""
    monkeypatch.setattr(moderation_module, "_CLEAR_ATTENTE_SECONDES", 0.01, raising=False)
    fin = asyncio.Event()
    cog = _cog()
    cog._send_clear_log = AsyncMock()
    vieux = [_message(i, age_jours=20) for i in range(1, 4)]
    for message in vieux:
        message.delete = AsyncMock(side_effect=fin.wait)
    ctx = _clear_ctx(vieux)
    with patch.object(panels, "texte_court", AsyncMock()) as court:
        await asyncio.wait_for(Moderation.clear.callback(cog, ctx, 3), 1)
        assert court.await_args.args[1] == "Suppression de 3 message(s) en cours."
        cog._send_clear_log.assert_not_awaited()
        # Un second +clear pendant ce temps recompterait et rejournaliserait les mêmes messages.
        moderation_module._CLEAR_COOLDOWNS.clear()
        await Moderation.clear.callback(cog, ctx, 3)
        assert court.await_args.args[1] == "Une suppression est déjà en cours dans ce salon."
        fin.set()
        await asyncio.sleep(0.05)
    assert all(m.delete.await_count == 1 for m in vieux)
    cog._send_clear_log.assert_awaited_once()
    assert ctx.channel.id not in moderation_module._CLEAR_EN_COURS


@pytest.mark.asyncio
async def test_clear_dit_quand_la_fin_de_la_purge_echoue(monkeypatch):
    monkeypatch.setattr(moderation_module, "_CLEAR_ATTENTE_SECONDES", 0.01, raising=False)

    async def refus():
        await asyncio.sleep(0.03)
        raise discord.Forbidden(SimpleNamespace(status=403, reason="non"), "non")

    cog = _cog()
    cog._send_clear_log = AsyncMock()
    vieux = [_message(i, age_jours=20) for i in range(1, 3)]
    for message in vieux:
        message.delete = AsyncMock(side_effect=refus)
    ctx = _clear_ctx(vieux)
    with patch.object(panels, "texte_court", AsyncMock()) as court:
        await Moderation.clear.callback(cog, ctx, 2)
        await asyncio.sleep(0.1)
    assert court.await_args.args[1] == "Certains messages n'ont pas pu être supprimés."
    cog._send_clear_log.assert_not_awaited()


@pytest.mark.asyncio
async def test_deux_clear_simultanes_ne_lisent_pas_le_meme_historique():
    """21/12/2026 (revue Codex) : le salon est réservé avant la lecture de l'historique."""
    cog = _cog()
    cog._send_clear_log = AsyncMock()
    messages = [_message(1), _message(2)]
    lectures = 0
    suite = asyncio.Event()

    async def historique(**_):
        nonlocal lectures
        lectures += 1
        await suite.wait()
        for message in messages:
            yield message

    premier, second = _clear_ctx(messages), _clear_ctx(messages)
    second.channel = premier.channel
    premier.channel.history = historique
    with patch.object(panels, "texte_court", AsyncMock()) as court:
        tache = asyncio.create_task(Moderation.clear.callback(cog, premier, 2))
        await asyncio.sleep(0.01)
        moderation_module._CLEAR_COOLDOWNS.clear()  # un autre modérateur
        autre = asyncio.create_task(Moderation.clear.callback(cog, second, 2))
        await asyncio.sleep(0.01)
        suite.set()
        await asyncio.gather(tache, autre)
        await asyncio.sleep(0.01)
    assert lectures == 1
    assert "Une suppression est déjà en cours dans ce salon." in [a.args[1] for a in court.await_args_list]
    assert premier.channel.id not in moderation_module._CLEAR_EN_COURS


@pytest.mark.asyncio
async def test_un_historique_refuse_libere_le_salon():
    ctx = _clear_ctx([])

    async def refus(**_):
        raise discord.Forbidden(SimpleNamespace(status=403, reason="non"), "non")
        yield

    ctx.channel.history = refus
    with patch.object(panels, "texte_court", AsyncMock()), pytest.raises(discord.Forbidden):
        await Moderation.clear.callback(_cog(), ctx, 2)
    assert ctx.channel.id not in moderation_module._CLEAR_EN_COURS
