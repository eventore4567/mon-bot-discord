from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
V6 = ROOT / "cogs" / "logs_unified_v6.py"
GUARD = ROOT / "cogs" / "slash_error_completion_guard.py"
SYNC = ROOT / "cogs" / "generated_logs_sync.py"

# Ce gate protège les contrats visuels et de routage de la couche V6 finale.

def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_v6_sources_compile():
    for path in (V6, GUARD, SYNC):
        compile(read(path), str(path), "exec")


def test_v6_is_the_final_runtime_layer():
    source = read(GUARD)
    final_error = source.index("final_error_embed_v5.install(bot)")
    v6_install = source.index("await logs_unified_v6.install(bot)")
    assert v6_install > final_error


def test_official_structure_has_deleted_files_route():
    source = read(V6)
    assert '"files",\n    "log_files",\n    "logs-dossiers"' in source
    assert 'log_service.LOG_TYPES["files"]' in source
    # CONFIG_TO_LOG_TYPE a disparu de cogs/logs.py : chaque listener passe desormais son
    # type d'evenement canonique. On verifie donc le routage reel plutot que la table.
    from utils.log_categories import category_for
    assert category_for("file_delete") == "files"
    assert category_for("file_upload") == "files"
    from cogs.generated_logs_sync import LOG_CHANNEL_ALIASES
    # Chaque categorie a ses propres alias de salon. "logs-salons" appartient a Salons,
    # pas a Serveur : l'ancienne cle fourre-tout log_server melangeait les deux.
    assert LOG_CHANNEL_ALIASES["files"] == ("logs-dossiers", "logs-fichiers", "logs-files")
    assert "logs-salons" in LOG_CHANNEL_ALIASES["channels"]
    assert "logs-salons" not in LOG_CHANNEL_ALIASES["server"]
    # Un alias ne doit jamais appartenir a deux categories : le meme salon serait
    # retrouve pour deux routes selon l'ordre d'iteration.
    seen: dict[str, str] = {}
    for category, aliases in LOG_CHANNEL_ALIASES.items():
        for alias in aliases:
            assert alias not in seen, f"{alias} partage entre {seen.get(alias)} et {category}"
            seen[alias] = category


def test_separator_is_longer_and_shared():
    source = read(V6)
    match = re.search(r'^LOG_BAR = "([━]+)"$', source, re.MULTILINE)
    assert match, "LOG_BAR V6 manquante"
    assert len(match.group(1)) >= 44
    assert "embeds.BAR = LOG_BAR" in source
    assert "log_compact_final.PANEL_BAR = LOG_BAR" in source


def test_channel_name_survives_channel_deletion():
    source = read(V6)
    assert "_CHANNEL_NAMES" in source
    assert "_remember_channel(channel)" in source
    # 14/12/2026 : salon existant = mention seule ; le nom mémorisé reste le secours après suppression.
    assert "return channel.mention" in source
    assert 'return f"`#{known}`"' in source
    assert "# inconnu" not in source.casefold()


def test_deleted_attachments_are_archived_in_logs_dossiers():
    source = read(V6)
    assert "attachment.to_file(use_cached=True)" in source
    assert '"deleted_files"' in source
    assert 'log_transport_v52._resolve_setting(\n            bot, guild, "files"' in source
    assert "async def _send_files_log(" in source
    assert "files=files" in source
    assert "media_items=media_items" in source


def test_ticket_transcript_stays_archived_and_is_visible_inside_the_new_card():
    """Les vieux boutons V6 sont conservés pour l'historique, pas recréés."""
    source = read(V6)
    secure = read(ROOT / "cogs" / "ticket_claim_security.py")
    cards = read(ROOT / "services" / "ticket_panels_v3.py")
    assert "CREATE TABLE IF NOT EXISTS ticket_transcripts" in source
    assert 'custom_id=f"sentrix:ticket-transcript:{int(ticket_id)}"' in source
    assert 'prefix = "sentrix:ticket-transcript:"' in source
    assert "ticket_transcript_links.publish_link(" in source
    assert 'file=discord.File(payload' not in source
    assert 'label="Ouvrir la transcription"' in source
    # Plus de panneau vert ni de boutons Copier-ID/Transcript sur une fermeture
    # neuve : le salon ne reçoit aucun fichier HTML, seulement la fiche de fermeture.
    close_block = source[source.index("async def close_ticket_v6"):source.index("def _patch_raw_file_recovery")]
    assert "ticket_claim_security.close_ticket_via_security(" in close_block
    assert 'view=_ticket_actions(' not in close_block
    assert "ticket_panels_v3.closed_card(" in secure
    assert "file=transcript_file" not in secure
    assert "await logs_unified_v6._store_transcript(" in secure
    assert 'component(media=f"attachment://{transcript_filename}")' in cards
    assert "vue_ticket_ferme(ticket_id)" in secure


def test_reset_moves_all_ticket_types_and_preserves_unrelated_staff_channels():
    source = read(V6)
    assert "UPDATE ticket_types SET log_channel_id = ? WHERE guild_id = ?" in source
    assert "_cleanup_obsolete_sentrix_logs" in source
    names_block = source[source.index("LEGACY_LOG_NAMES = {"):source.index("_CHANNEL_NAMES:")]
    assert '"moderator-only"' not in names_block
    assert 'name not in LEGACY_LOG_NAMES' in source
    assert "sentrix_owned" in source


if __name__ == "__main__":
    test_v6_sources_compile()
    test_v6_is_the_final_runtime_layer()
    test_official_structure_has_deleted_files_route()
    test_separator_is_longer_and_shared()
    test_channel_name_survives_channel_deletion()
    test_deleted_attachments_are_archived_in_logs_dossiers()
    test_ticket_transcript_stays_archived_and_is_visible_inside_the_new_card()
    test_reset_moves_all_ticket_types_and_preserves_unrelated_staff_channels()
    print("logs unified v6 contracts: ok")


def test_deleted_file_log_is_destructive_readable_and_keeps_image_preview():
    source = read(V6)
    embeds_source = read(ROOT / "utils" / "embeds.py")

    # La suppression ne doit plus être classée verte comme un « succès ».
    assert "panel.colour = discord.Colour(embeds.COLOR_DANGER)" in source
    assert 'icon = "🖼️" if kind.startswith("image/") else "📎"' in source
    assert "fichier(s) supprimé(s) avec ce message" in source

    # canonical_normalize_log ne doit plus jeter l'aperçu attachment://image.jpg.
    assert 'image_url = getattr(source.image, "url", None)' in embeds_source
    assert 'panel.set_image(url=str(image_url))' in embeds_source
