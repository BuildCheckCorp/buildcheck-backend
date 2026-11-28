"""The parsers' browser: Obscura + stealth evasions (no real browser is started)."""

from __future__ import annotations

import sys
import types

import pytest

from app.config import Settings
from parsers.citilink.parser import CitilinkParser
from parsers.dns.parser import DnsParser
from parsers.http import Fetcher, FetchError
from parsers.regard.parser import RegardParser
from parsers.stealth import build_stealth


def test_evasion_set_drops_what_throws_in_obscura() -> None:
    stealth = build_stealth()
    assert not stealth.navigator_permissions and not stealth.navigator_user_agent_data
    assert not stealth.webgl_vendor
    assert stealth.navigator_platform_override == "Win32"
    assert "webdriver" in stealth.script_payload


def test_regard_needs_no_browser() -> None:
    assert RegardParser.needs_browser is False


@pytest.mark.parametrize("parser_cls", [DnsParser, CitilinkParser])
def test_browser_parsers_use_configured_cdp(db, parser_cls) -> None:
    assert parser_cls.needs_browser
    fetcher = parser_cls(db, settings=Settings(parser_cdp_url="http://127.0.0.1:9222")).fetcher
    assert fetcher.cdp_url == "http://127.0.0.1:9222"
    assert parser_cls(db, settings=Settings()).fetcher.cdp_url is None


class _Context:
    def __init__(self) -> None:
        self.init_scripts: list[str] = []
        self.closed = False

    def add_init_script(self, script: str | None = None, **_: object) -> None:
        self.init_scripts.append(script or "")

    def close(self) -> None:
        self.closed = True


class _Browser:
    def __init__(self, refuse_new_context: bool = False) -> None:
        self.refuse = refuse_new_context
        self.default = _Context()
        self.contexts = [self.default]
        self.created: list[_Context] = []
        self.closed = False

    def new_context(self, **_: object) -> _Context:
        if self.refuse:
            raise RuntimeError("not supported")
        self.created.append(_Context())
        return self.created[-1]

    def close(self) -> None:
        self.closed = True


def _fake_playwright(monkeypatch, browser: _Browser, connect_error: Exception | None = None) -> dict:
    calls: dict[str, object] = {"starts": 0}

    class _Chromium:
        def launch(self, **kw: object) -> _Browser:
            raise AssertionError("Chromium must never be launched")

        def connect_over_cdp(self, url: str, **kw: object) -> _Browser:
            calls["cdp"] = url
            if connect_error:
                raise connect_error
            return browser

    class _Pw:
        chromium = _Chromium()

        def stop(self) -> None:
            calls["stopped"] = True

    def start() -> _Pw:
        calls["starts"] += 1
        return _Pw()

    module = types.ModuleType("playwright.sync_api")
    module.sync_playwright = lambda: types.SimpleNamespace(start=start)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    return calls


class _FakeObscura:
    started: list[_FakeObscura] = []
    fail_with: Exception | None = None

    def __init__(self, binary: str, user_agent: str | None = None) -> None:
        self.binary, self.url, self.stopped = binary, None, False

    def start(self) -> str:
        if _FakeObscura.fail_with:
            raise _FakeObscura.fail_with
        self.url = "http://127.0.0.1:40001"
        _FakeObscura.started.append(self)
        return self.url

    def stop(self) -> None:
        self.stopped = True


@pytest.fixture
def fake_obscura(monkeypatch):
    import parsers.obscura as obscura

    _FakeObscura.started, _FakeObscura.fail_with = [], None
    monkeypatch.setattr(obscura, "ObscuraServer", _FakeObscura)
    return _FakeObscura


def test_fetcher_starts_obscura_applies_stealth_and_stops_it(monkeypatch, fake_obscura) -> None:
    browser = _Browser()
    calls = _fake_playwright(monkeypatch, browser)
    fetcher = Fetcher(Settings())

    context = fetcher._browser_context()  # noqa: SLF001
    assert calls["cdp"] == "http://127.0.0.1:40001"
    assert "webdriver" in context.init_scripts[0]
    (server,) = fake_obscura.started
    fetcher.close()
    assert server.stopped and context.closed and browser.closed


def test_fetcher_uses_running_obscura_default_context(monkeypatch, fake_obscura) -> None:
    browser = _Browser(refuse_new_context=True)
    calls = _fake_playwright(monkeypatch, browser)
    fetcher = Fetcher(Settings(), cdp_url="http://127.0.0.1:9222")

    context = fetcher._browser_context()  # noqa: SLF001
    assert calls["cdp"] == "http://127.0.0.1:9222" and fake_obscura.started == []
    assert context is browser.default and "webdriver" in context.init_scripts[0]
    fetcher.close()
    assert browser.closed and not browser.default.closed, "the running Obscura's context must stay open"


def test_missing_obscura_is_a_fetch_error_not_a_retry_loop(monkeypatch, fake_obscura) -> None:
    from parsers.obscura import ObscuraError

    fake_obscura.fail_with = ObscuraError("Obscura не найдена ('obscura')")
    calls = _fake_playwright(monkeypatch, _Browser())
    fetcher = Fetcher(Settings(parser_respect_robots=False), sleep=lambda _: None)
    for _ in range(2):
        with pytest.raises(FetchError, match="Obscura"):
            fetcher.get("https://www.dns-shop.ru/catalog/x/", browser=True)
    assert calls["starts"] == 0 and "cdp" not in calls


def test_failed_cdp_connect_releases_playwright(monkeypatch, fake_obscura) -> None:
    calls = _fake_playwright(monkeypatch, _Browser(), connect_error=RuntimeError("refused"))
    fetcher = Fetcher(Settings())
    with pytest.raises(RuntimeError):
        fetcher._browser_context()  # noqa: SLF001
    assert calls["stopped"] and fetcher._playwright is None  # noqa: SLF001


class _Page:
    def __init__(self, status: int, renders: bool) -> None:
        self.status, self.renders = status, renders
        self.url = "https://www.dns-shop.ru/catalog/x/"
        self.mouse = types.SimpleNamespace(wheel=lambda *_: None)

    def goto(self, url: str, **_: object) -> object:
        return types.SimpleNamespace(status=self.status, headers={})

    def wait_for_selector(self, *_: object, **__: object) -> None:
        if not self.renders:
            raise TimeoutError("no cards")

    def wait_for_timeout(self, _: float) -> None:
        pass

    def content(self) -> str:
        return "<html>cards</html>" if self.renders else "<html>challenge</html>"

    def close(self) -> None:
        pass


def test_challenge_status_is_success_only_when_content_rendered(monkeypatch) -> None:
    fetcher = Fetcher(Settings(parser_respect_robots=False), sleep=lambda _: None)
    for renders, expected in ((True, 200), (False, 401)):
        page = _Page(401, renders)
        context = types.SimpleNamespace(new_page=lambda p=page: p)
        monkeypatch.setattr(fetcher, "_browser_context", lambda c=context: c)
        result = fetcher.get(page.url, browser=True, wait_selector=".catalog-product")
        assert result.status == expected
    # without a selector there is nothing to prove the challenge was passed
    page = _Page(401, True)
    monkeypatch.setattr(fetcher, "_browser_context", lambda: types.SimpleNamespace(new_page=lambda: page))
    assert fetcher.get(page.url, browser=True).status == 401


class _ReloadingPage(_Page):
    """DNS after its challenge: the document is replaced once more while being read."""

    def __init__(self) -> None:
        super().__init__(401, True)
        self.reads = 0
        self.loads = 0

    def content(self) -> str:
        self.reads += 1
        if self.reads == 1:
            raise RuntimeError("Page.content: Unable to retrieve content because the page is navigating")
        return "<html>cards</html>"

    def wait_for_load_state(self, *_: object, **__: object) -> None:
        self.loads += 1


def test_html_is_read_after_the_page_stops_navigating(monkeypatch) -> None:
    fetcher = Fetcher(Settings(parser_respect_robots=False), sleep=lambda _: None)
    page = _ReloadingPage()
    monkeypatch.setattr(fetcher, "_browser_context", lambda: types.SimpleNamespace(new_page=lambda: page))
    result = fetcher.get(page.url, browser=True, wait_selector=".catalog-product")
    assert (result.status, result.html, page.loads) == (200, "<html>cards</html>", 1)
