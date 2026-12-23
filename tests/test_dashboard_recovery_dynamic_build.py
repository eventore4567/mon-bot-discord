"""Recovery V54 doit utiliser le build_app courant au moment du démarrage.

Sur Railway, web/__init__.py installe Recovery V54 avant que sitecustomize ajoute le
proxy HA. Si Recovery capture une ancienne référence de build_app, /login est servi par
le PRIMARY passif au lieu d'être proxyfié vers le leader Discord.
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

from aiohttp import web

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from web import dashboard_recovery_v54 as recovery


class _Router:
    def __init__(self):
        self._paths = set()

    def routes(self):
        return []

    def add_get(self, path, _handler):
        self._paths.add(path)

    # Le vrai routeur aiohttp l'a : la visionneuse de transcriptions (d95bd875)
    # enregistre POST /transcripts/view, et l'absence faisait échouer les 3 essais.
    def add_post(self, path, _handler):
        self._paths.add(path)


class _App(dict):
    def __init__(self):
        super().__init__()
        self.router = _Router()


class _Runner:
    def __init__(self, app):
        self.app = app

    async def setup(self):
        return None

    async def cleanup(self):
        return None


class _Site:
    def __init__(self, _runner, _host, _port):
        pass

    async def start(self):
        return None


def test_recovery_uses_build_app_installed_after_recovery(monkeypatch):
    calls = []

    async def original_start(_bot):
        return None

    dashboard = SimpleNamespace(
        build_app=lambda _bot: (_ for _ in ()).throw(AssertionError("ancien build_app utilisé")),
        start_dashboard=original_start,
        _oauth_ready=lambda _bot: True,
    )

    recovery.install(dashboard)

    def late_ha_build(_bot):
        calls.append("late-wrapper")
        return _App()

    # Simule exactement sitecustomize : le proxy HA remplace build_app APRES Recovery V54.
    dashboard.build_app = late_ha_build

    monkeypatch.setattr(recovery.web, "AppRunner", _Runner)
    monkeypatch.setattr(recovery.web, "TCPSite", _Site)

    bot = SimpleNamespace(_sentrix_dashboard_runner_v54=None)
    asyncio.run(dashboard.start_dashboard(bot))

    assert calls == ["late-wrapper"]
    assert bot._sentrix_dashboard_mode_v54 == "complet"


def test_recovery_core_app_keeps_native_dashboard_api_routes():
    async def handler(_request):
        return web.json_response({"ok": True})

    dashboard = SimpleNamespace(
        security_headers=lambda request, handler: handler(request),
        handle_index=handler,
        handle_health=handler,
        handle_login=handler,
        handle_callback=handler,
        handle_logout=handler,
        handle_public=handler,
        handle_me=handler,
        handle_guilds=handler,
        handle_guild=handler,
        handle_update_guild=handler,
        handle_welcome_get=handler,
        handle_welcome_put=handler,
        handle_welcome_test=handler,
        handle_welcome_card=handler,
        handle_welcome_background=handler,
        handle_create_social_notification=handler,
        handle_delete_social_notification=handler,
        handle_sanctions=handler,
        handle_sanction_action=handler,
        _manageable_guild=lambda _request, _guild_id: None,
        _require_csrf=lambda _request, _session: None,
        _json_error=lambda message, status: web.json_response({"ok": False, "error": message}, status=status),
    )
    bot = SimpleNamespace(db=None)

    app = recovery._build_core_app(dashboard, bot)
    paths = {(route.method, route.resource.canonical) for route in app.router.routes()}

    expected = {
        ("GET", "/api/guilds/{guild_id}/welcome"),
        ("PUT", "/api/guilds/{guild_id}/welcome"),
        ("POST", "/api/guilds/{guild_id}/welcome/test"),
        ("GET", "/api/guilds/{guild_id}/welcome/card/{kind}"),
        ("POST", "/api/guilds/{guild_id}/welcome/background/{kind}"),
        ("GET", "/api/guilds/{guild_id}/levels"),
        ("PUT", "/api/guilds/{guild_id}/levels"),
        ("GET", "/api/guilds/{guild_id}/economy"),
        ("PUT", "/api/guilds/{guild_id}/economy"),
        ("GET", "/api/guilds/{guild_id}/roles"),
        ("GET", "/api/guilds/{guild_id}/roles/messages"),
        ("GET", "/api/guilds/{guild_id}/games/infinite"),
        ("PUT", "/api/guilds/{guild_id}/games/infinite"),
        ("POST", "/api/guilds/{guild_id}/games/infinite/action"),
        ("GET", "/api/guilds/{guild_id}/logs/config"),
        ("PUT", "/api/guilds/{guild_id}/logs/config"),
        ("PUT", "/api/guilds/{guild_id}/logs/events"),
        ("GET", "/api/guilds/{guild_id}/automation/plus"),
        ("PUT", "/api/guilds/{guild_id}/automation/starboard"),
        ("POST", "/api/guilds/{guild_id}/automation/sticky"),
        ("POST", "/api/guilds/{guild_id}/automation/scheduled"),
        ("PUT", "/api/guilds/{guild_id}/automation/voicehub"),
        ("GET", "/api/guilds/{guild_id}/moderation/members"),
        ("GET", "/api/guilds/{guild_id}/moderation/members/{user_id}"),
        ("POST", "/api/guilds/{guild_id}/moderation/actions"),
        ("GET", "/api/guilds/{guild_id}/profile/me"),
        ("PUT", "/api/guilds/{guild_id}/profile/me"),
    }
    assert expected <= paths
