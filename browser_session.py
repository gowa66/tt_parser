"""Configure and manage the lifetime of a Playwright browser context."""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import Literal

from playwright.sync_api import BrowserContext, ProxySettings, ViewportSize, sync_playwright


@dataclass(frozen=True)
class BrowserSettings:
    headless: bool = False
    channel: str | None = None
    locale: str | None = None
    timezone: str | None = None
    viewport: ViewportSize | None = None
    color_scheme: Literal["light", "dark", "null"] = "null"
    proxy: ProxySettings | None = field(default=None, repr=False)
    navigation_timeout: int = 30
    action_timeout: int = 20


@contextmanager
def open_browser(settings: BrowserSettings) -> Iterator[BrowserContext]:
    with sync_playwright() as playwright, ExitStack() as cleanup:
        browser = playwright.chromium.launch(
            headless=settings.headless, channel=settings.channel, proxy=settings.proxy,
        )
        cleanup.callback(browser.close)
        context = browser.new_context(
            locale=settings.locale,
            timezone_id=settings.timezone,
            no_viewport=not settings.headless and settings.viewport is None,
            viewport=settings.viewport,
            color_scheme=settings.color_scheme,
        )
        cleanup.callback(context.close)
        context.set_default_navigation_timeout(settings.navigation_timeout * 1000)
        context.set_default_timeout(settings.action_timeout * 1000)
        yield context
