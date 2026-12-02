"""Collect TikTok search results and their first page of comments."""

import argparse
import json
import logging
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error

from browser_session import BrowserSettings, open_browser
from tiktok_collector import CollectionError, TikTokCollector, VIDEO_LIMIT, error_message, log_api_response

LOG = logging.getLogger(__name__)
SESSION_STATE_PATH = Path(__file__).resolve().parent / ".browser-state" / "tiktok.json"


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.",
        suffix=".tmp", delete=False,
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def save_browser_state(context):
    try:
        save_json(SESSION_STATE_PATH, context.storage_state(indexed_db=True))
    except OSError as exc:
        raise CollectionError("Could not save the local browser state") from exc


def parse_viewport(value):
    dimensions = re.fullmatch(r"([1-9][0-9]{0,4})[xX]([1-9][0-9]{0,4})", value)
    if not dimensions:
        raise argparse.ArgumentTypeError("use WIDTHxHEIGHT, for example 1440x900")
    width, height = map(int, dimensions.groups())
    return {"width": width, "height": height}


def proxy_settings(server, username, password):
    if not server:
        if username is not None or password is not None:
            raise ValueError("proxy credentials require a proxy server")
        return None
    try:
        address = urlsplit(server)
        valid = (
            address.scheme in {"http", "https", "socks5"}
            and address.hostname and address.port
            and address.username is None and address.password is None
            and address.path in {"", "/"} and not address.query and not address.fragment
            and not any(character.isspace() for character in server)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("proxy must be an HTTP, HTTPS or SOCKS5 URL with host and port; use environment variables for credentials")
    if (username is None) != (password is None):
        raise ValueError("set both TIKTOK_PROXY_USERNAME and TIKTOK_PROXY_PASSWORD")
    proxy = {"server": server}
    if username is not None:
        if address.scheme == "socks5":
            raise ValueError("Chromium proxy authentication requires an HTTP or HTTPS proxy")
        proxy.update(username=username, password=password)
    return proxy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("keyword", help="Search phrase")
    parser.add_argument("-o", "--output", type=Path, default=Path("result.json"))
    parser.add_argument("--api-timeout", type=int, default=30, help="Timeout per API collection stage (default: 30 s)")
    parser.add_argument("--captcha-timeout", type=int, default=120, help="Time to solve a visible CAPTCHA (default: 120 s)")
    parser.add_argument("--locale", help="Browser language, for example uk-UA")
    parser.add_argument("--timezone", help="Browser time zone, for example Europe/Kyiv")
    parser.add_argument("--viewport", type=parse_viewport, help="Browser viewport in WIDTHxHEIGHT format")
    parser.add_argument("--color-scheme", choices=("light", "dark"), help="Browser color preference")
    parser.add_argument("--proxy", help="Proxy server URL (or set TIKTOK_PROXY_SERVER)")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--channel", choices=("chrome", "msedge"), help="Use an installed browser")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    try:
        args.proxy = proxy_settings(
            args.proxy or os.getenv("TIKTOK_PROXY_SERVER"),
            os.getenv("TIKTOK_PROXY_USERNAME"),
            os.getenv("TIKTOK_PROXY_PASSWORD"),
        )
    except ValueError as exc:
        parser.error(str(exc))
    args.keyword = args.keyword.strip()
    if not args.keyword:
        parser.error("keyword must be nonempty")
    if min(args.api_timeout, args.captcha_timeout) < 1:
        parser.error("timeouts must be positive")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")

    browser = BrowserSettings(
        headless=args.headless,
        channel=args.channel,
        locale=args.locale,
        timezone=args.timezone,
        viewport=args.viewport,
        color_scheme=args.color_scheme or "null",
        proxy=args.proxy,
    )
    collector = TikTokCollector(
        action_timeout=browser.action_timeout,
        api_timeout=args.api_timeout,
        captcha_timeout=0 if args.headless else args.captcha_timeout,
    )
    report = {"keyword": args.keyword, "collected_at": None, "search_error": None, "videos": []}
    try:
        with open_browser(browser) as context:
            if args.verbose:
                context.on("response", log_api_response)
            collector.collect(context, report, on_home_response=lambda: save_browser_state(context))
    except (Error, CollectionError) as exc:
        report["search_error"] = error_message(exc)
        LOG.debug("Browser failure", exc_info=True)

    report["collected_at"] = datetime.now(UTC).isoformat()
    complete = (
        report["search_error"] is None
        and len(report["videos"]) == VIDEO_LIMIT
        and all(video["comments"]["status"] == "ok" for video in report["videos"])
    )
    destination = args.output
    if not complete:
        destination = destination.with_name(f"{destination.stem}.partial{destination.suffix or '.json'}")
    try:
        save_json(destination, report)
    except OSError:
        LOG.exception("Could not write %s", destination)
        return 1
    if not complete:
        LOG.error("Collection incomplete. %s", report["search_error"] or "Some comments could not be loaded.")
    LOG.info("Saved %s", destination)
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
