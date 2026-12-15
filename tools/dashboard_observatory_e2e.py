"""Parcours en navigateur sur l'application isolée de dashboard_preview.

    python tools/dashboard_observatory_e2e.py

Ne contacte ni un serveur Discord ni le dashboard de production.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import dashboard_preview as preview


async def run():
    from playwright.async_api import async_playwright, expect

    preview.PORT = 8766
    guild, runner = await preview._application(demo=True)
    origin = f"http://127.0.0.1:{preview.PORT}"
    api = f"{origin}/api/guilds/{guild.id}"
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            ctx = await browser.new_context(viewport={"width": 1360, "height": 900})
            page = await ctx.new_page()
            page.set_default_timeout(7000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.route("https://**/*", lambda route: route.abort())
            assert (await ctx.request.get(api, max_redirects=0)).status in {401, 403}
            await page.goto(origin + "/preview", wait_until="networkidle")
            await page.wait_for_selector("#startupScreen", state="detached")
            assert (await ctx.request.put(api + "/settings", data={})).status == 403
            assert (await ctx.request.get(origin + "/api/guilds/123456789012345678")).status in {403, 404}
            assert (await ctx.request.get(origin + "/preview", headers={"Origin": "https://example.invalid"})).status == 403
            print("OK session, CSRF, serveur non autorisé, origine")
            at = page.locator
            await expect(at(".sample")).to_have_count(7)
            await at('[data-days="14"]').click()
            await at("#obsMetric").select_option("arrivals")
            await expect(at(".sample")).to_have_count(14)
            await at("#obsTable").click()
            await expect(at("#modalBody tbody tr")).to_have_count(14)
            await page.keyboard.press("Escape")
            await at("#feedFilter").select_option("arrival")
            await expect(at("#obsFeed li:not(.cc-arrival)")).to_have_count(0)
            await at("#moduleFilter").select_option("active")
            await expect(at('.module-card:visible:not([data-sx-status="active"])')).to_have_count(0)
            await at("#quickLaunch").click()
            await at('[data-jump="welcome"]').click()
            await at("#pinPage").click()
            await expect(at('#navigation [data-tab="welcome"]')).to_have_count(2)
            await at("#pinPage").click()
            print("OK graphique, filtres, raccourcis et épingles")
            message = at("#f-welcome_message")
            before = await message.input_value()
            text = 'Bienvenue sur **{server}** <b>essai</b>'
            await message.fill(text)
            await expect(at("#welcomePreview")).to_contain_text("Astral Club")
            await at("#reviewDraft").click()
            await expect(at(".draft-row ins")).to_have_text(text)
            await expect(at(".draft-row ins b")).to_have_count(0)
            await page.keyboard.press("Escape")
            await at('[data-tab="security"]').click()
            await at('#modalActions button').first.click()
            await expect(message).to_have_value(text)
            await at("#saveButton").click()
            await expect(at("#saveBar")).to_be_hidden()
            await expect(at("#content")).to_have_attribute("aria-busy", "false")
            assert (await (await ctx.request.get(api)).json())["settings"]["welcome_message"] == text
            await expect(message).to_have_value(text)
            await message.fill(before)
            await at("#discardButton").click()
            await expect(message).to_have_value(text)
            print("OK brouillon, échappement, sortie refusée, écriture et relecture")
            await page.keyboard.press("Control+k")
            await at("#paletteInput").fill("securite protections")
            await expect(at('[data-palette-page="advanced"]')).to_have_count(0)
            await page.keyboard.press("Enter")
            await at("#ruleSearch").fill("anti-raid")
            await at('[data-security-config="antiraid"]').click()
            await expect(at(".rule-editor h2")).to_contain_text("Anti-raid")
            await at('.rule-editor input[data-automod="antiraid"]').click()
            await at("#reviewDraft").click()
            await expect(at(".draft-row ins")).to_have_text("Activé")
            await page.keyboard.press("Escape")
            await at("#discardButton").click()
            await expect(at('.rule-editor input[data-automod="antiraid"]')).not_to_be_checked()
            await page.keyboard.press("Control+k")
            await at("#paletteInput").fill("anti-spam")
            await page.keyboard.press("Enter")
            await expect(at('.rule-editor input[data-automod="antispam"]')).to_be_visible()
            await page.set_viewport_size({"width": 375, "height": 812})
            await at("#mobileMenu").click()
            await at('#navigation [data-tab="overview"]').click()
            await expect(at("#mobileMenu")).to_have_attribute("aria-expanded", "false")
            await expect(at(".observatory")).to_be_visible()
            await at("#mobileMenu").click()
            await at('#navigation [data-tab="welcome"]').click()
            await message.fill("Brouillon conservé")
            await page.route("**/settings", lambda route: route.fulfill(
                status=429, json={"error": "Écriture refusée pour le test."}
            ))
            await at("#saveButton").click()
            await expect(at("#saveButton")).to_be_enabled()
            await expect(at("#saveBar")).to_be_visible()
            await expect(message).to_have_value("Brouillon conservé")
            assert (await (await ctx.request.get(api)).json())["settings"]["welcome_message"] == text
            await at("#discardButton").click()
            await expect(message).to_have_value(text)
            print("OK refus temporaire, brouillon conservé et base inchangée")
            assert not errors, errors
            print("OK recherche, sélection de règle, annulation et menu mobile")
            await browser.close()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(run())
    sys.stdout.flush()
    os._exit(0)
