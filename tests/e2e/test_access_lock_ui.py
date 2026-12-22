"""The locked page in a real browser: no password set, wrong password, right password."""

from __future__ import annotations

import contextlib
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from tests.e2e.browser import launch

pw = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.e2e
PHONE = {"width": 390, "height": 844}


def network_address() -> str:
    """This machine's own address on its network: a browser that uses it reaches the Studio the way another device does."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # chooses a route, sends nothing
            address = s.getsockname()[0]
        except OSError:
            address = "127.0.0.1"
    if address.startswith("127."):
        pytest.skip("this machine has no network address")
    return address


@contextlib.contextmanager
def studio(data: Path, password: str | None):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if k != "ARO_ACCESS_TOKEN"}
    env |= {"ARO_DATA_DIR": str(data), "ARO_LOG_LEVEL": "WARNING"}
    if password:
        env["ARO_ACCESS_TOKEN"] = password
    log = data / "server.log"
    with log.open("wb") as out:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(80):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1)
                    break
                except Exception:  # noqa: BLE001
                    time.sleep(0.25)
            else:
                pytest.fail("server did not start")
            yield port, log
        finally:
            proc.terminate()
            proc.wait(timeout=10)


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        b = launch(p)
        yield b
        b.close()


@pytest.fixture
def shots(tmp_path):
    folder = Path(os.environ.get("ARO_E2E_SHOTS", tmp_path))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def test_without_a_password_only_this_computer_gets_in(browser, tmp_path, shots):
    with studio(tmp_path, None) as (port, log):
        page = browser.new_page(viewport=PHONE)
        page.goto(f"http://{network_address()}:{port}/")
        page.wait_for_selector(".lock")
        text = page.inner_text(".lock")
        assert "This Studio is locked" in text and "ARO_ACCESS_TOKEN" in text
        assert page.locator(".lock input").count() == 0  # nothing to type: there is no password yet
        page.keyboard.press("Escape")
        assert page.is_visible(".lock")
        page.screenshot(path=str(shots / "lock_no_password_phone.png"))
        page.close()

        same_computer = browser.new_page()
        same_computer.goto(f"http://localhost:{port}/")
        same_computer.wait_for_selector("main h1")
        assert same_computer.locator(".lock").count() == 0
        same_computer.close()
        assert "No password is set" in log.read_text()


def test_password_opens_the_studio(browser, tmp_path, shots):
    password = secrets.token_urlsafe(18)
    with studio(tmp_path, password) as (port, log):
        page = browser.new_page(viewport=PHONE)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"http://{network_address()}:{port}/")
        page.wait_for_selector(".lock input")
        page.screenshot(path=str(shots / "lock_password_phone.png"))

        page.fill(".lock input", "wrong-password")
        page.click(".lock button")
        page.wait_for_function("document.querySelector('.lock-problem').textContent.includes('not right')")
        assert page.is_visible(".lock")
        page.screenshot(path=str(shots / "lock_wrong_password_phone.png"))

        page.fill(".lock input", password)
        page.click(".lock button")
        page.wait_for_selector(".lock", state="detached")
        page.wait_for_selector("main h1:has-text('Dashboard')")
        page.wait_for_selector(".notice.warn")
        page.screenshot(path=str(shots / "lock_opened_phone.png"))
        page.set_viewport_size({"width": 1600, "height": 950})
        page.screenshot(path=str(shots / "lock_opened_desktop.png"))

        page.reload()  # the tab remembers it
        page.wait_for_selector("main h1")
        page.wait_for_timeout(1000)
        assert page.locator(".lock").count() == 0
        page.close()

        new_visitor = browser.new_context().new_page()
        new_visitor.goto(f"http://localhost:{port}/")
        new_visitor.wait_for_selector(".lock input")
        new_visitor.context.close()
        assert errors == [] and password not in log.read_text()
