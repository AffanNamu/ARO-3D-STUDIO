"""The Studio on a phone: every page can be reached and the top bar shows the name whole.

Dec 22: on a 390 px wide phone the side menu was hidden (no way to move between pages) and the name at the top was cut off."""

from __future__ import annotations

import pytest

from tests.e2e.test_access_lock_ui import PHONE, browser, shots, studio  # noqa: F401  (fixtures)

pw = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.e2e


def test_on_a_phone_the_menu_is_there_and_the_name_is_whole(browser, tmp_path, shots):  # noqa: F811
    with studio(tmp_path, None) as (port, _):
        page = browser.new_page(viewport=PHONE)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"http://localhost:{port}/")
        page.wait_for_selector("main h1:has-text('Dashboard')")
        page.wait_for_timeout(500)

        bar = page.locator(".topbar").bounding_box()
        brand = page.locator(".brand").bounding_box()
        assert bar and brand and brand["y"] >= bar["y"] and brand["y"] + brand["height"] <= bar["y"] + bar["height"]
        name = page.locator(".brand > div")
        assert name.evaluate("e => e.scrollHeight <= e.clientHeight + 1 && e.getBoundingClientRect().top >= 0")

        nav = page.locator("#nav")
        assert nav.is_visible()
        links = page.locator("#nav a")
        assert links.count() >= 5
        page.screenshot(path=str(shots / "phone_dashboard.png"))

        last = links.nth(links.count() - 1)
        last.scroll_into_view_if_needed()
        assert last.is_visible()
        route = last.get_attribute("data-route")
        last.click()
        page.wait_for_function(f"location.hash.startsWith('#/{route}')")
        page.wait_for_timeout(500)
        assert "active" in (last.get_attribute("class") or "")
        box = last.bounding_box()
        assert box and box["x"] >= 0 and box["x"] + box["width"] <= PHONE["width"] + 1  # the open page's tab is in view
        page.screenshot(path=str(shots / "phone_last_page.png"))
        page.close()
        assert errors == []
