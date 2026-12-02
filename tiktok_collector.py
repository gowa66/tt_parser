"""Navigate TikTok and collect completed web API responses."""

import json
import logging
import re
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import BrowserContext, Error, TimeoutError as PlaywrightTimeout

from tiktok_api import api_kind, parse_comments, parse_search
from tiktok_navigation import (
    close_video,
    dismiss_popup,
    go_home,
    open_comments_tab,
    open_video,
    open_videos_tab,
    submit_query,
    type_query,
    wait_for_home,
    wait_for_results,
    wait_for_search_input,
    wait_for_video,
    wait_for_videos,
)

VIDEO_LIMIT = 5
STEP_DELAY_MS = 2000
CHECK_INTERVAL_MS = 500
LOG = logging.getLogger(__name__)
CAPTCHA_DIALOG = '#captcha_container, [id^="captcha-verify"], [data-e2e="captcha-verify"]'
CAPTCHA = f'{CAPTCHA_DIALOG}, #captcha_slide_button, iframe[src*="captcha"], iframe[src*="verifycenter"]'


class CollectionError(Exception):
    """The browser did not supply the data needed for this stage."""


class CollectionBlocked(CollectionError):
    """TikTok refused access or asked the client to slow down."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def error_message(error):
    return next(iter(str(error).splitlines()), type(error).__name__)


@contextmanager
def stop_on_denied_navigation(page, stage):
    denied = None

    def observe(response):
        nonlocal denied
        if response.status in (403, 429) and response.request.is_navigation_request():
            if response.frame == page.main_frame:
                denied = response.status, urlsplit(response.url).path or "/"

    def check():
        if denied is not None:
            status, path = denied
            raise CollectionBlocked(status, f"TikTok returned HTTP {status} while {stage} ({path})")

    page.on("response", observe)
    try:
        yield check
        check()
    except CollectionBlocked:
        raise
    except (Error, CollectionError):
        check()
        raise
    finally:
        page.remove_listener("response", observe)


class Responses:
    def __init__(self, page, kind):
        self.page = page
        self.kind = kind
        self.pending = deque()
        self.last_error = None

        def capture(request):
            if api_kind(request.url) != kind:
                return
            response = request.response()
            if response is not None:
                self.pending.append(response)

        page.on("requestfinished", capture)

    def drain(self):
        while self.pending:
            response = self.pending.popleft()
            yield response, params(response)

    def wait(self, deadline):
        if self.pending:
            return
        timeout = min(CHECK_INTERVAL_MS, int((deadline - monotonic()) * 1000))
        if timeout <= 0:
            return
        try:
            self.page.wait_for_event(
                "requestfinished", predicate=lambda request: api_kind(request.url) == self.kind,
                timeout=timeout,
            )
        except PlaywrightTimeout:
            # Return control so the caller can check for a newly visible CAPTCHA.
            pass

    def read(self, response):
        if response.status == 429:
            raise CollectionBlocked(429, "TikTok returned HTTP 429")
        if not response.ok:
            raise ValueError(f"API returned HTTP {response.status}")
        body = response.body()
        try:
            payload = json.loads(body)
        except ValueError as exc:
            media_type = response.headers.get("content-type", "unknown").split(";", 1)[0]
            problem = "empty body" if not body.strip() else "invalid JSON"
            raise ValueError(
                f"API returned {problem} (HTTP {response.status}, {len(body)} bytes, {media_type})"
            ) from exc
        if not isinstance(payload, dict):
            raise ValueError("API returned a JSON value other than an object")
        status = payload.get("status_code", payload.get("statusCode"))
        if status not in (None, 0, "0"):
            raise ValueError(f"API reported status {status}")
        return payload

    def decode(self, response, parser):
        try:
            payload = self.read(response)
            return payload, parser(payload)
        except (Error, ValueError) as error:
            self.last_error = error_message(error)
            LOG.debug("Rejected API response: %s", self.last_error)
            return None


def params(response):
    return parse_qs(urlsplit(response.url).query)


def log_api_response(response):
    request = response.request
    target = urlsplit(response.url)
    if target.hostname not in {"www.tiktok.com", "tiktok.com"}:
        return
    if request.resource_type == "document":
        frame = "main frame" if response.frame.parent_frame is None else "iframe"
        LOG.debug("Browser document (%s): %s HTTP %d", frame, target.path, response.status)
    if not target.path.startswith("/api/"):
        return
    LOG.debug(
        "Browser API: %s %s HTTP %d; query keys: %s",
        request.method, target.path, response.status, ", ".join(sorted(params(response))),
    )


def wait_for_captcha(page, stage, timeout, *, dismiss=False):
    challenge = page.locator(CAPTCHA).filter(visible=True).first
    if not challenge.is_visible():
        return 0
    if dismiss:
        dismiss_popup(page, CAPTCHA_DIALOG)
        if not challenge.is_visible():
            return 0
    if timeout == 0:
        raise CollectionError(f"CAPTCHA during {stage}; run in a visible browser to solve it")
    LOG.warning("CAPTCHA during %s. Complete it in the browser (up to %d s).", stage, timeout)
    started = monotonic()
    try:
        challenge.wait_for(state="hidden", timeout=timeout * 1000)
    except PlaywrightTimeout as exc:
        raise CollectionError(f"CAPTCHA not cleared during {stage} within {timeout} s") from exc
    LOG.info("CAPTCHA closed; resuming %s", stage)
    return monotonic() - started


def check_popups(page, stage, captcha_timeout, *, dismiss_captcha=False):
    paused = wait_for_captcha(page, stage, captcha_timeout, dismiss=dismiss_captcha)
    dismiss_popup(page, "#login-modal")
    return paused


def browser_step(page, stage, action, action_timeout, captcha_timeout, *, wait=False, dismiss_captcha=False):
    LOG.debug("Browser step: %s", stage)
    deadline = monotonic() + action_timeout
    while True:
        deadline += check_popups(page, stage, captcha_timeout, dismiss_captcha=dismiss_captcha)
        remaining_ms = int((deadline - monotonic()) * 1000)
        if remaining_ms <= 0:
            raise CollectionError(f"Timed out during {stage}")
        try:
            result = action(timeout=min(750, remaining_ms) if wait else remaining_ms)
        except PlaywrightTimeout as exc:
            if wait:
                continue
            check_popups(page, stage, captcha_timeout, dismiss_captcha=dismiss_captcha)
            raise CollectionError(f"Timed out during {stage}") from exc
        check_popups(page, stage, captcha_timeout, dismiss_captcha=dismiss_captcha)
        LOG.debug("Browser step complete: %s", stage)
        return result


def handle_audio_dialog(page):
    audio = page.get_by_text(re.compile(r"^(Audio|Аудіо|Аудио)$", re.I))
    dialog = page.get_by_role("dialog").filter(has=audio)
    close = dialog.get_by_role("button", name=re.compile(r"^(Close|Закрити|Закрыть)$", re.I))
    page.add_locator_handler(dialog, lambda: close.click())


def load_search_button(page, step, on_home_response):
    def save_first_state():
        nonlocal on_home_response
        if on_home_response is not None:
            on_home_response()
            on_home_response = None

    for is_retry in (False, True):
        try:
            with stop_on_denied_navigation(page, "opening the home page") as check_access:
                step("opening the home page", lambda timeout: go_home(page, save_first_state, refresh=is_retry))

                def wait_for_search_button(timeout):
                    check_access()
                    return wait_for_home(page, timeout)

                return step("waiting for the search button", wait_for_search_button, wait=True)
        except CollectionBlocked as error:
            if error.status != 403 or is_retry:
                raise
            LOG.info("HTTP 403 on the home page; refreshing once")
            page.wait_for_timeout(STEP_DELAY_MS)


def open_search(page, keyword, action_timeout, captcha_timeout, on_home_response):
    handle_audio_dialog(page)
    step = partial(browser_step, page, action_timeout=action_timeout, captcha_timeout=captcha_timeout)
    search_button = load_search_button(page, step, on_home_response)
    step("opening search", search_button.click)
    textbox = step("waiting for the search input", partial(wait_for_search_input, page), wait=True)
    step("typing the query", partial(type_query, textbox, keyword))
    page.wait_for_timeout(STEP_DELAY_MS)
    step("submitting search", partial(submit_query, textbox))
    page.wait_for_timeout(STEP_DELAY_MS)
    step("waiting for search cards", partial(wait_for_results, page), wait=True)
    step("opening Videos", partial(open_videos_tab, page))
    step("waiting for video cards on Videos", partial(wait_for_videos, page), wait=True)


def collect_search(page, responses, keyword, timeout, captcha_timeout=0):
    videos = {}
    seen_offsets = set()
    deadline = monotonic() + timeout
    keyword = keyword.casefold()
    while monotonic() < deadline:
        deadline += check_popups(page, "video search", captcha_timeout)
        needs_scroll = False
        for response, query in responses.drain():
            if query.get("keyword", [keyword])[0].casefold() != keyword:
                continue
            offset = query.get("offset", query.get("cursor", ["0"]))[0]
            if offset in seen_offsets or (not seen_offsets and offset != "0"):
                continue
            decoded = responses.decode(response, parse_search)
            if decoded is None:
                continue
            payload, batch = decoded
            seen_offsets.add(offset)
            for video in batch:
                videos.setdefault(video["id"], video)
                if len(videos) == VIDEO_LIMIT:
                    return list(videos.values()), None
            if payload.get("has_more", payload.get("hasMore")) in (False, 0, "0"):
                return list(videos.values()), f"Search returned only {len(videos)} unique results"
            needs_scroll = True

        if needs_scroll:
            page.mouse.wheel(0, 2400)
            deadline += check_popups(page, "scrolling the video results", captcha_timeout)
            page.wait_for_timeout(STEP_DELAY_MS)
        responses.wait(deadline)

    detail = responses.last_error or "timed out waiting for the video search API"
    return list(videos.values()), f"Collected {len(videos)} of {VIDEO_LIMIT} videos ({detail})"


def open_result_video(page, video_id, timeout, captcha_timeout):
    with stop_on_denied_navigation(page, "opening the video") as check_access:
        browser_step(
            page, "opening the video card", partial(open_video, page, video_id),
            timeout, captcha_timeout, dismiss_captcha=True,
        )
        check_access()
        browser_step(
            page, "waiting for the video page",
            partial(wait_for_video, page, video_id), timeout, captcha_timeout, wait=True,
        )


def return_to_results(page, timeout, captcha_timeout):
    step = partial(
        browser_step, page, action_timeout=timeout, captcha_timeout=captcha_timeout, dismiss_captcha=True,
    )
    step("closing the video", partial(close_video, page))
    step("returning to Videos", partial(wait_for_videos, page), wait=True)


def collect_comments(page, responses, video_id, timeout, captcha_timeout):
    responses.last_error = None
    browser_step(
        page, "opening the comments tab", partial(open_comments_tab, page),
        timeout, captcha_timeout,
    )
    page.wait_for_timeout(STEP_DELAY_MS)
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        deadline += check_popups(page, f"comments for video {video_id}", captcha_timeout)
        for response, query in responses.drain():
            parent_id = query.get("aweme_id", query.get("item_id", [None]))[0]
            if parent_id != video_id or query.get("cursor", ["0"])[0] != "0":
                continue
            decoded = responses.decode(response, lambda payload: parse_comments(payload, video_id))
            if decoded is not None:
                return {"status": "ok", "items": decoded[1]}

        responses.wait(deadline)
    raise CollectionError(responses.last_error or "Timed out waiting for the first comments API response")


@dataclass(frozen=True)
class TikTokCollector:
    action_timeout: int
    api_timeout: int
    captcha_timeout: int

    def collect(
        self, context: BrowserContext, report: dict, *, on_home_response: Callable[[], None] | None = None,
    ) -> None:
        keyword = report["keyword"]
        search_page = context.pages[0] if context.pages else context.new_page()
        responses = Responses(search_page, "search")
        LOG.info("Searching for %r", keyword)
        if self.captcha_timeout:
            LOG.info("If a challenge appears, complete it in the browser.")
        open_search(search_page, keyword, self.action_timeout, self.captcha_timeout, on_home_response)
        videos, error = collect_search(search_page, responses, keyword, self.api_timeout, self.captcha_timeout)
        report["search_error"] = error
        comments = Responses(search_page, "comments")
        for index, video in enumerate(videos, start=1):
            video_id = video["id"]
            LOG.info("Collecting comments for video %d/%d (%s)", index, len(videos), video_id)
            opened = False
            stop_reason = None
            try:
                open_result_video(search_page, video_id, self.action_timeout, self.captcha_timeout)
                opened = True
                video["comments"] = collect_comments(
                    search_page, comments, video_id, self.api_timeout, self.captcha_timeout,
                )
            except (Error, CollectionError) as exc:
                message = error_message(exc)
                LOG.warning("Video %s: %s", video_id, message)
                video["comments"] = {"status": "error", "items": None, "error": message}
                if not opened or isinstance(exc, CollectionBlocked):
                    stop_reason = message
            report["videos"].append(video)

            if opened and stop_reason is None:
                try:
                    return_to_results(search_page, self.action_timeout, self.captcha_timeout)
                except (Error, CollectionError) as exc:
                    stop_reason = error_message(exc)
                    LOG.warning("Could not return to Videos: %s", stop_reason)
                    report["search_error"] = stop_reason

            if stop_reason:
                for remaining in videos[index:]:
                    remaining["comments"] = {
                        "status": "error", "items": None, "error": f"Skipped after: {stop_reason}",
                    }
                    report["videos"].append(remaining)
                break
