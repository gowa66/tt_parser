"""TikTok browser navigation from the home page to an individual video."""

import re
import time
from collections.abc import Callable

from playwright.sync_api import Error, Locator, Page

HOME = "https://www.tiktok.com/"
KEY_DELAY_MS = 500
PAGE_LOAD_DELAY_MS = 2000
VIDEOS_LABEL = re.compile(r"^(Videos|Відео|Видео)$", re.I)
VIDEOS_URL = re.compile(r"/search/video(?:[/?#]|$)")
SEARCH_URL = re.compile(r"/search/?(?:[?#]|$)")
COMMENTS_LABEL = re.compile(r"^(?:Comments?|Коментарі|Комментарии)(?:\s*\(?[\d.,\s]+\)?)?$", re.I)
CLOSE_BUTTON = '[aria-label="Закрити"], [aria-label="Close"], [aria-label="Закрыть"]'


def go_home(page: Page, on_success: Callable[[], None] | None = None, *, refresh: bool = False) -> None:
    origin = None
    if refresh:
        try:
            origin = page.evaluate("location.origin")
        except Error:
            pass
    if origin == HOME.rstrip("/"):
        response = page.reload(wait_until="commit")
    else:
        response = page.goto(HOME, wait_until="commit")
    if response is not None and response.status == 200:
        if on_success is not None:
            on_success()
        page.wait_for_timeout(PAGE_LOAD_DELAY_MS)


def wait_for_home(page: Page, timeout: float | None = None) -> Locator:
    search_button = page.locator('[data-key-interaction="nav_search"]:visible').first
    search_button.wait_for(state="visible", timeout=timeout)
    return search_button


def wait_for_search_input(page: Page, timeout: float | None = None) -> Locator:
    search_input = page.locator(
        'input[data-key-interaction="search_input"]:visible'
        ':not([readonly]):not(:disabled):not([aria-disabled="true"])'
    ).first
    search_input.wait_for(state="visible", timeout=timeout)
    return search_input


def type_query(search_input: Locator, keyword: str, timeout: float = 20_000) -> None:
    if timeout:
        timeout += len(keyword) * KEY_DELAY_MS
    search_input.press_sequentially(keyword, delay=KEY_DELAY_MS, timeout=timeout)


def submit_query(search_input: Locator, timeout: float | None = None) -> None:
    search_input.press("Enter", timeout=timeout)


def wait_for_results(page: Page, timeout: float | None = None) -> Locator:
    page.wait_for_url(SEARCH_URL, wait_until="domcontentloaded", timeout=timeout)
    return wait_for_result_card(page, timeout)


def wait_for_result_card(page: Page, timeout: float | None = None) -> Locator:
    result_card = page.locator('[data-e2e="search-card-desc"]:visible').first
    result_card.wait_for(state="visible", timeout=timeout)
    page.wait_for_timeout(PAGE_LOAD_DELAY_MS)
    return result_card


def open_videos_tab(page: Page, timeout: float | None = None) -> None:
    tab = page.locator('[data-e2e="search-tab-video"], a[href^="/search/video"]')
    for role in ("tab", "link", "button"):
        tab = tab.or_(page.get_by_role(role, name=VIDEOS_LABEL))
    tab.or_(page.get_by_text(VIDEOS_LABEL)).filter(visible=True).first.click(timeout=timeout)


def wait_for_videos(page: Page, timeout: float | None = None) -> Locator:
    page.wait_for_url(VIDEOS_URL, wait_until="domcontentloaded", timeout=timeout)
    page.locator('[role="dialog"][data-video-id]:visible').first.wait_for(state="hidden", timeout=timeout)
    return wait_for_result_card(page, timeout)


def open_video(page: Page, video_id: str, timeout: float | None = None) -> None:
    links = page.get_by_role("link").and_(
        page.locator(f'a[href$="/{video_id}"], a[href*="/{video_id}?"], a[href$="/{video_id}/"]')
    )
    links.filter(visible=True).first.click(timeout=timeout)


def close_video(page: Page, timeout: float | None = None) -> None:
    close = page.locator(CLOSE_BUTTON).and_(page.locator(":not(#login-modal *, #captcha_container *)"))
    close.filter(visible=True).first.click(timeout=timeout)


def open_comments_tab(page: Page, timeout: float | None = None) -> None:
    tab = page.get_by_role("tab", name=COMMENTS_LABEL)
    label = page.get_by_text(COMMENTS_LABEL)
    comments_tab = tab.or_(label).filter(visible=True).first
    selected = comments_tab.evaluate(
        '(element) => element.closest("[aria-selected]")?.getAttribute("aria-selected") === "true"',
        timeout=timeout,
    )
    if not selected:
        comments_tab.click(timeout=timeout)


def dismiss_popup(page: Page, selector: str) -> None:
    close = page.locator(selector).filter(visible=True).locator(CLOSE_BUTTON).filter(visible=True).first
    if close.is_visible():
        close.click(timeout=1000)


def wait_for_video(page: Page, video_id: str, timeout: float | None = None) -> Locator:
    player = page.locator('video, [data-e2e="video-player"], [data-e2e="browse-video"]')
    details = player.or_(page.get_by_text(COMMENTS_LABEL)).filter(visible=True)
    dialog = page.locator(f'[role="dialog"][data-video-id="{video_id}"]')
    path = re.compile(rf"/(?:video|photo)/{re.escape(video_id)}(?:[/?#]|$)")
    if path.search(page.url):
        ready = details.first
    else:
        ready = dialog.locator(details).first
    ready.wait_for(state="visible", timeout=timeout)
    page.wait_for_timeout(PAGE_LOAD_DELAY_MS)
    return ready
