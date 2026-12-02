# TikTok Video Search Scraper

A Python and Playwright take-home assignment. The scraper opens TikTok, searches for a keyword, switches to **Videos**, and collects the first five unique results in search order and the first page of comments for each. Video metadata and comments come from intercepted TikTok web API responses. The page HTML is used for navigation.

## Run on Linux

Requires Python 3.11 or later with `venv` and `pip`. Use a desktop session for manual CAPTCHA verification. From the repository root:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install --with-deps chromium
.venv/bin/python scrape.py "python"
```

Replace `python` in quotes with your search phrase. It is the only required argument. Playwright may need administrator privileges to install browser system dependencies. For preinstalled Chrome with its native settings, use:

```bash
.venv/bin/python scrape.py "python" --channel chrome
```

For explicit settings, pass values that match your environment. For example:

```bash
.venv/bin/python scrape.py "python" --locale uk-UA --timezone Europe/Kyiv --viewport 1440x900 --color-scheme light --output result.json
```

Each run starts a fresh browser session. If CAPTCHA appears, solve it in the browser within 120 seconds by default. The scraper resumes when the challenge closes.

After the first successful home-page response, the CLI saves a local browser snapshot in `.browser-state/tiktok.json`. It includes session cookies and available site storage. The file is excluded from Git.

If TikTok returns HTTP 403 on the home page, the scraper refreshes once. If Chrome displays an internal error page, it opens the TikTok home URL again. A second refusal ends the run and is recorded in the partial report. HTTP 429 ends the run immediately.

### Command-line defaults

- `--output result.json` sets the output path.
- `--api-timeout` defaults to 30 seconds and `--captcha-timeout` to 120 seconds. Navigation and UI actions use fixed defaults of 30 and 20 seconds.
- The default browser is Playwright Chromium. `--headless` is off, so the browser is visible. Manual CAPTCHA handling requires a visible window.
- `--locale`, `--timezone`, `--viewport` and `--color-scheme` default to browser settings. Examples include `uk-UA`, `Europe/Kyiv`, `1440x900` and `dark`.
- `--verbose` is off by default.
- The default connection is direct. Set `--proxy` or `TIKTOK_PROXY_SERVER` for a proxy. For authentication, set `TIKTOK_PROXY_USERNAME` and `TIKTOK_PROXY_PASSWORD`.

## Output

[Example result](examples/result.json) from a live search for `python` with five videos and 88 comments.

- `result.json` and exit code `0` indicate five videos and a successful first comment page for each.
- `result.partial.json` and exit code `1` indicate incomplete collection. The report includes the data collected so far and the relevant errors.
- Each video includes its ID, URL, author, description, timestamps, engagement counts, and media links when available. Its `comments.items` holds comment IDs, text, authors, timestamps, and likes when available. An empty comment page is `[]`; a failed page has `items: null` and an error message.

## Test

```bash
.venv/bin/python -m unittest discover -s tests -v
```

The browser tests use mocked TikTok responses. Set `TIKTOK_TEST_CHANNEL=chrome` to test with installed Chrome.
