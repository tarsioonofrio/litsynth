"""Finding and starting the browser on a Mac (simulated: the paths are the ones Playwright uses)."""
import pytest

from litsynth.tools import chrome


@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setattr(chrome.sys, "platform", "darwin")
    monkeypatch.setattr(chrome.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(chrome.shutil, "which", lambda name: None)
    for name in ("PLAYWRIGHT_BROWSERS_PATH", "LITSYNTH_CHROME", "LIT_REVIEW_CHROME", "DISPLAY", "SSH_CONNECTION",
                 "LITSYNTH_HEADLESS", "LIT_REVIEW_HEADLESS", "PROXY_USER", "PROXY_PASS"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def fake(path):
    path.parent.mkdir(parents=True)
    path.write_text("")
    return str(path)


@pytest.mark.parametrize("inside", [
    "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
])
def test_finds_the_browser_installed_by_playwright_on_a_mac(mac, inside):
    exe = fake(mac / "Library/Caches/ms-playwright/chromium-1200" / inside)
    assert chrome._find_chrome() == exe


def test_finds_chrome_installed_as_an_application(mac):
    exe = fake(mac / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    found = chrome._find_chrome()
    assert found == exe or found.startswith("/Applications/")  # a real Mac may have its own


def test_mac_opens_a_window_except_over_ssh(mac, monkeypatch):
    monkeypatch.setattr(chrome, "_find_chrome", lambda: "chrome")
    monkeypatch.setattr(chrome.names, "data_dir", lambda: mac / "data")
    started = []
    monkeypatch.setattr(chrome.subprocess, "Popen", lambda args, **kw: started.append(args))
    chrome.start()
    monkeypatch.setenv("SSH_CONNECTION", "1.2.3.4 5 6.7.8.9 22")
    chrome.start()
    assert "--headless=new" not in started[0] and "--headless=new" in started[1]
