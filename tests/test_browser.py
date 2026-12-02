"""Verify browser navigation and response capture with synthetic API fixtures."""

import os
import unittest
from functools import partial
from unittest.mock import Mock, patch

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from browser_session import BrowserSettings, open_browser
from tiktok_collector import CollectionBlocked, CollectionError, TikTokCollector, browser_step, load_search_button
from tiktok_navigation import (
    HOME, close_video, go_home, open_video, open_videos_tab, submit_query,
    type_query, wait_for_home, wait_for_results, wait_for_search_input, wait_for_video, wait_for_videos,
)


class BrowserWorkflowTest(unittest.TestCase):
    def test_home_waits_two_seconds_after_successful_response(self):
        for status in (200, 403):
            with self.subTest(status=status):
                page = Mock()
                page.goto.return_value.status = status
                save_state = Mock(side_effect=page.wait_for_timeout.assert_not_called)
                go_home(page, save_state)
                page.goto.assert_called_once_with(HOME, wait_until="commit")
                if status == 200:
                    save_state.assert_called_once_with()
                    page.wait_for_timeout.assert_called_once_with(2000)
                else:
                    save_state.assert_not_called()
                    page.wait_for_timeout.assert_not_called()

    def test_home_access_denied_stops_search(self):
        settings = BrowserSettings(headless=True, channel=os.environ.get("TIKTOK_TEST_CHANNEL"), action_timeout=3)
        collector = TikTokCollector(action_timeout=3, api_timeout=5, captcha_timeout=0)
        for status, expected_attempts in ((403, 2), (429, 1)):
            with self.subTest(status=status), open_browser(settings) as context:
                report = {"keyword": "woodworking", "search_error": None, "videos": []}
                attempts = []

                def serve(route):
                    attempts.append(route.request.url)
                    route.fulfill(status=status, body="Blocked")

                context.route(HOME, serve)
                with patch("tiktok_collector.STEP_DELAY_MS", 0):
                    with self.assertRaisesRegex(CollectionBlocked, rf"HTTP {status} while opening the home page"):
                        collector.collect(context, report)
                self.assertEqual(len(attempts), expected_attempts)
                self.assertEqual(report["videos"], [])

    def test_home_retry_resumes_after_http_200(self):
        settings = BrowserSettings(headless=True, channel=os.environ.get("TIKTOK_TEST_CHANNEL"), action_timeout=3)
        with open_browser(settings) as context:
            statuses = iter((403, 200))

            def serve(route):
                route.fulfill(status=next(statuses), body='<button data-key-interaction="nav_search">Search</button>',
                              content_type="text/html")

            context.route(HOME, serve)
            page = context.new_page()
            step = partial(browser_step, page, action_timeout=3, captcha_timeout=0)
            save_state = Mock()
            with patch("tiktok_collector.STEP_DELAY_MS", 0):
                self.assertTrue(load_search_button(page, step, save_state).is_visible())
            save_state.assert_called_once_with()

    def test_home_refresh_uses_actual_document_origin(self):
        for origin in (HOME.rstrip("/"), "null"):
            with self.subTest(origin=origin):
                page = Mock()
                page.evaluate.return_value = origin
                go_home(page, refresh=True)
                if origin == HOME.rstrip("/"):
                    page.reload.assert_called_once_with(wait_until="commit")
                    page.goto.assert_not_called()
                else:
                    page.goto.assert_called_once_with(HOME, wait_until="commit")
                    page.reload.assert_not_called()

    def test_browser_action_is_not_repeated_after_timeout(self):
        action = Mock(side_effect=PlaywrightTimeout("click timed out"))
        with patch("tiktok_collector.check_popups", return_value=0) as check_popups:
            with self.assertRaisesRegex(CollectionError, "Timed out during opening the video card"):
                browser_step(None, "opening the video card", action, action_timeout=3, captcha_timeout=0)
        action.assert_called_once()
        self.assertEqual(check_popups.call_count, 2)

    def test_home_and_search_panel(self):
        settings = BrowserSettings(headless=True, channel=os.environ.get("TIKTOK_TEST_CHANNEL"), action_timeout=3)
        with open_browser(settings) as context:
            context.route(HOME, lambda route: self.serve(route, []))
            page = context.new_page()
            go_home(page)
            search_button = wait_for_home(page)
            self.assertTrue(search_button.is_visible())
            search_button.click()
            search_input = wait_for_search_input(page)
            self.assertTrue(search_input.is_editable())
            self.assertEqual(search_input.input_value(), "")
            self.assertEqual(page.url, HOME)

    def test_search_query_reaches_general_results(self):
        settings = BrowserSettings(headless=True, channel=os.environ.get("TIKTOK_TEST_CHANNEL"), action_timeout=3)
        with open_browser(settings) as context:
            context.route("https://www.tiktok.com/**", lambda route: self.serve(route, []))
            page = context.new_page()
            go_home(page)
            wait_for_home(page).click()
            search_input = wait_for_search_input(page)
            type_query(search_input, "woodworking")
            submit_query(search_input)
            card = wait_for_results(page)
            self.assertEqual(page.url, HOME + "search?q=woodworking")
            self.assertEqual(card.inner_text(), "Search result")

    def test_search_and_comments(self):
        ids = [str(10**18 + index) for index in range(6)]
        settings = BrowserSettings(headless=True, channel=os.environ.get("TIKTOK_TEST_CHANNEL"), action_timeout=3)
        collector = TikTokCollector(action_timeout=3, api_timeout=5, captcha_timeout=3)
        report = {"keyword": "woodworking", "search_error": None, "videos": []}
        with open_browser(settings) as context:
            context.route("https://www.tiktok.com/**", lambda route: self.serve(route, ids))
            with self.assertLogs("tiktok_collector", level="DEBUG") as logs:
                collector.collect(context, report)
            self.assertEqual(len(context.pages), 1)
            self.assertTrue(context.pages[0].url.endswith("/search/video"))
            self.assertFalse(context.pages[0].locator("#login-modal, #captcha_container").first.is_visible())

        self.assertTrue(any("CAPTCHA closed" in line for line in logs.output))
        ready = next(index for index, line in enumerate(logs.output)
                     if "Browser step complete: waiting for video cards on Videos" in line)
        opening = next(index for index, line in enumerate(logs.output) if "Collecting comments for video" in line)
        self.assertLess(ready, opening)
        self.assertIsNone(report["search_error"])
        videos = report["videos"]
        self.assertEqual([video["id"] for video in videos], ids[:5])
        self.assertEqual(videos[0]["likes"], 0)
        self.assertIsNone(videos[0]["views"])
        for index, video in enumerate(videos):
            comments = video["comments"]
            self.assertEqual(comments["status"], "ok", (comments, logs.output))
            expected = [] if index == 0 else [f"comment-{video['id']}"]
            self.assertEqual([item["id"] for item in comments["items"]], expected)

    def test_videos_tab_and_video_open(self):
        ids = [str(10**18 + index) for index in range(6)]
        settings = BrowserSettings(headless=True, channel=os.environ.get("TIKTOK_TEST_CHANNEL"), action_timeout=5)
        with open_browser(settings) as context:
            context.route("https://www.tiktok.com/**", lambda route: self.serve(route, ids))
            page = context.new_page()
            go_home(page)
            wait_for_home(page).click()
            field = wait_for_search_input(page)
            type_query(field, "woodworking")
            submit_query(field)
            wait_for_results(page)
            page.get_by_role("button", name="Close").click()
            open_videos_tab(page)
            self.assertEqual(wait_for_videos(page).inner_text(), ids[0])

            open_video(page, ids[0])
            page.locator('#login-modal:visible [aria-label="Закрити"]').click()
            self.assertTrue(wait_for_video(page, ids[0]).is_visible())
            self.assertEqual(len(context.pages), 1)
            close_video(page)
            self.assertTrue(wait_for_videos(page).is_visible())

    def test_video_access_denied_stops_opening_tabs(self):
        ids = [str(10**18 + index) for index in range(6)]
        settings = BrowserSettings(headless=True, channel=os.environ.get("TIKTOK_TEST_CHANNEL"), action_timeout=3)
        collector = TikTokCollector(action_timeout=3, api_timeout=5, captcha_timeout=3)
        report = {"keyword": "woodworking", "search_error": None, "videos": []}

        def serve_with_denial(route):
            if route.request.url == f"{HOME}@maker/video/{ids[1]}":
                route.fulfill(status=403, content_type="text/html", body="Access denied")
            else:
                self.serve(route, ids)

        with open_browser(settings) as context:
            context.route("https://www.tiktok.com/**", serve_with_denial)
            with self.assertLogs("tiktok_collector", level="WARNING"):
                collector.collect(context, report)
            self.assertEqual(len(context.pages), 1)

        self.assertEqual([video["id"] for video in report["videos"]], ids[:5])
        self.assertEqual(report["videos"][0]["comments"]["status"], "ok", report["videos"][0]["comments"])
        self.assertIn("403", report["videos"][1]["comments"]["error"])
        self.assertTrue(all(video["comments"]["error"].startswith("Skipped") for video in report["videos"][2:]))

    @staticmethod
    def serve(route, ids):
        url = route.request.url
        if url == HOME:
            route.fulfill(content_type="text/html; charset=utf-8", body="""
                <button data-key-interaction="nav_search" hidden>Пошук</button>
                <form action="/search" hidden>
                    <input data-key-interaction="search_input" role="combobox" name="q" disabled>
                </form>
                <script>
                setTimeout(() => {
                    document.querySelector('[data-key-interaction=nav_search]').hidden = false;
                }, 250);
                document.querySelector('[data-key-interaction=nav_search]').addEventListener('click', () => {
                    const form = document.querySelector('form');
                    form.hidden = false;
                    setTimeout(() => {
                        form.querySelector('input').disabled = false;
                    }, 1000);
                });
                </script>
            """)
        elif url == HOME + "search?q=woodworking":
            route.fulfill(content_type="text/html; charset=utf-8", body="""
                <a href="/search/video" role="tab"
                  onclick="if (!document.querySelector('[data-e2e=search-card-desc]')) event.preventDefault()">
                    Відео
                </a>
                <div id="captcha_container">Verification</div>
                <dialog>
                    <p>Audio</p>
                    <button onclick="this.closest('dialog').close()">Close</button>
                </dialog>
                <script>
                setTimeout(() => {
                    document.querySelector('#captcha_container').remove();
                    document.querySelector('dialog').showModal();
                    const card = document.createElement('div');
                    card.dataset.e2e = 'search-card-desc';
                    card.textContent = 'Search result';
                    document.body.append(card);
                }, 1000);
                </script>
            """)
        elif url == HOME + "search/video":
            route.fulfill(content_type="text/html; charset=utf-8", body="""
                <div style="height: 6000px"></div>
                <a href="/@maker/video/999">Unrelated video</a>
                <div id="login-modal" hidden><button aria-label="Закрити" onclick="this.parentNode.remove()">X</button></div>
                <div id="captcha_container" hidden><button aria-label="Закрити" onclick="this.parentNode.remove()">X</button></div>
                <script>
                if (sessionStorage.getItem('closed-video')) {
                    sessionStorage.removeItem('closed-video');
                    document.querySelector('#login-modal').hidden = false;
                    document.querySelector('#captcha_container').hidden = false;
                }
                function register() {
                    const popup = document.createElement('dialog');
                    popup.id = 'login-modal';
                    popup.innerHTML = '<button aria-label="Закрити">Close registration</button>';
                    popup.firstElementChild.onclick = () => popup.remove();
                    document.body.append(popup);
                    popup.showModal();
                }
                function openInlineVideo(id) {
                    const video = document.createElement('section');
                    video.setAttribute('role', 'dialog');
                    video.dataset.videoId = id;
                    video.innerHTML = '<div data-e2e="video-player">Video player</div>'
                        + '<button aria-label="Закрити">Close video</button>'
                        + '<button role="tab" aria-selected="false">Коментарі (2096)</button>';
                    const close = video.querySelector('[aria-label=Закрити]');
                    close.onclick = () => {
                        close.disabled = true;
                        setTimeout(() => video.remove(), 400);
                    };
                    const comments = video.querySelector('[role=tab]');
                    comments.onclick = () => {
                        comments.setAttribute('aria-selected', 'true');
                        fetch('/api/comment/list/?aweme_id=' + id + '&cursor=0');
                        register();
                    };
                    document.body.append(video);
                    register();
                }
                async function load(offset) {
                    const response = await fetch('/api/search/item/full/?keyword=woodworking&offset=' + offset);
                    const payload = await response.json();
                    setTimeout(() => {
                        for (const {item} of payload.data) {
                            const link = document.createElement('a');
                            link.href = '/@maker/video/' + item.id;
                            const description = document.createElement('span');
                            description.dataset.e2e = 'search-card-desc';
                            description.textContent = item.id;
                            link.append(description);
                            if (offset === 0 && item === payload.data[0].item) {
                                link.onclick = event => {
                                    event.preventDefault();
                                    openInlineVideo(item.id);
                                };
                            }
                            document.body.append(link);
                        }
                    }, 700);
                }
                load(0);
                if (sessionStorage.getItem('expanded-results')) {
                    load(3);
                } else {
                    addEventListener('scroll', () => {
                        sessionStorage.setItem('expanded-results', 'true');
                        load(3);
                    }, {once: true});
                }
                </script>
            """)
        elif url.startswith(HOME + "api/search/item/full/"):
            first = url.endswith("offset=0")
            batch = ids[:3] if first else ids[2:]
            route.fulfill(json={
                "status_code": 0,
                "data": [{"item": {"id": item, "author": {"uniqueId": "maker"}, "stats": {"diggCount": 0}}}
                         for item in batch],
                "has_more": int(first),
            })
        elif url.startswith(HOME + "@maker/video/"):
            item = url.rsplit("/", 1)[-1]
            target = f"/api/comment/list/?aweme_id={item}&cursor=0"
            route.fulfill(content_type="text/html; charset=utf-8", body=f"""
                <div data-e2e="video-player">Video player</div>
                <button aria-label="Закрити" onclick="sessionStorage.setItem('closed-video', 'true'); history.back()">X</button>
                <button role="tab" aria-selected="false"
                  onclick="this.setAttribute('aria-selected', 'true'); fetch('{target}')">
                    Коментарі (2096)
                </button>
                <script>
                fetch('/api/comment/list/?aweme_id=888&cursor=0');
                fetch('/api/comment/list/?aweme_id={item}&cursor=10');
                </script>
            """)
        elif url.startswith(HOME + "api/comment/list/"):
            item = url.split("aweme_id=", 1)[1].split("&", 1)[0]
            prefix = "comment" if url.endswith("cursor=0") else "later"
            route.fulfill(json={
                "status_code": 0,
                "comments": [] if item == ids[0] else [{"cid": f"{prefix}-{item}", "aweme_id": item}],
            })
        else:
            route.abort()
