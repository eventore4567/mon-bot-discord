from __future__ import annotations

from types import SimpleNamespace

import sentrix_command_surface_v110 as surface


def test_familiar_existing_names_are_preserved() -> None:
    assert "userinfo" not in surface.COMPACT_COMMAND_NAMES
    assert "serverinfo" not in surface.COMPACT_COMMAND_NAMES
    assert "clearwarnings" not in surface.COMPACT_COMMAND_NAMES
    assert surface.STANDARD_DIRECT_SLASH["userinfo"] == "userinfo"
    assert surface.STANDARD_DIRECT_SLASH["serverinfo"] == "serverinfo"
    assert surface.STANDARD_DIRECT_SLASH["clearwarnings"] == "clearwarnings"


def test_core_moderation_uses_common_direct_slash_names() -> None:
    # 07/12/2026 : /editsnipe et /modview retirées (jamais utilisées depuis le 05/08/2026).
    expected = {
        "ban", "unban", "kick", "mute", "unmute", "warn", "warnings",
        "clearwarnings", "clear", "snipe",
        "lock", "unlock", "slowmode", "case",
    }
    for name in expected:
        assert surface.STANDARD_DIRECT_SLASH[name] == name
    assert "editsnipe" not in surface.STANDARD_DIRECT_SLASH
    assert "modview" not in surface.STANDARD_DIRECT_SLASH


def test_info_and_level_keep_common_direct_names_but_music_stays_canonical() -> None:
    assert surface.STANDARD_DIRECT_SLASH["avatar"] == "avatar"
    assert surface.STANDARD_DIRECT_SLASH["userinfo"] == "userinfo"
    assert surface.STANDARD_DIRECT_SLASH["serverinfo"] == "serverinfo"
    # 23/12/2026 : +leaderboard-levels supprimée, /leaderboard ouvre le classement complet.
    assert surface.STANDARD_DIRECT_SLASH["classement"] == "leaderboard"

    # La musique n'est plus dispersée en /play, /pause, /queue, etc.
    # The canonical surface is /music ... in sentrix_canonical_command_surface.
    assert "play" not in surface.STANDARD_DIRECT_SLASH
    assert "music pause" not in surface.STANDARD_DIRECT_SLASH
    assert "music queue" not in surface.STANDARD_DIRECT_SLASH
    assert "music nowplaying" not in surface.STANDARD_DIRECT_SLASH
    assert "music play" not in surface.SUPPRESSED_SLASH_DUPLICATES


def test_role_management_uses_role_group() -> None:
    assert surface.STANDARD_GROUPED_SLASH["giverole"] == ("role", "give")
    assert surface.STANDARD_GROUPED_SLASH["removerole"] == ("role", "remove")


def test_roots_are_not_arbitrarily_abbreviated() -> None:
    assert surface.COMPACT_ROOT_NAMES == {}


def test_long_legacy_names_are_normalised_readably() -> None:
    samples = {
        "very-long-configuration-command": "very-long-config",
        "permission-management-system": "perms-management",
        "notification-notification-history": "notif-history",
    }
    for source, expected in samples.items():
        compact = surface._normalise_public_leaf(source)
        assert compact == expected
        assert len(compact) <= 20


def test_collision_suffix_is_readable() -> None:
    used = {"leaderboard"}
    second = surface._compact_unique_leaf("leaderboard", used, "legacy-one")
    third = surface._compact_unique_leaf("leaderboard", used, "legacy-two")
    assert second == "leaderboard-2"
    assert third == "leaderboard-3"
    assert len(used) == 3



def test_me_and_profile_are_not_public_direct_slash_commands() -> None:
    assert "profile" not in surface.STANDARD_DIRECT_SLASH
    assert "me" not in surface.STANDARD_DIRECT_SLASH.values()



def test_grouped_command_is_not_hidden_only_because_simple_name_is_merged(monkeypatch) -> None:
    monkeypatch.setattr(surface, "_ORIGINAL_SHOULD_EXPOSE", lambda _command: True)

    music_queue = SimpleNamespace(
        qualified_name="music queue",
        name="queue",
        root_parent=object(),
    )
    music_resume = SimpleNamespace(
        qualified_name="music resume",
        name="resume",
        root_parent=object(),
    )
    music_clear = SimpleNamespace(
        qualified_name="music clear",
        name="clear",
        root_parent=object(),
    )

    assert surface._compact_should_expose(music_queue) is True
    assert surface._compact_should_expose(music_resume) is True
    assert surface._compact_should_expose(music_clear) is True
