import json
import os
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import TimeoutError as BrowserTimeout
from playwright.sync_api import sync_playwright
from requests.structures import CaseInsensitiveDict

from .naver import BASE, IMAGE_HOSTS, CrawlError

PROFILE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "WebtoonArchive" / "NaverProfile"
LOGIN = "https://nid.naver.com/nidlogin.login?" + urlencode({"url": f"{BASE}/index"})
WEBTOON_HOST = urlsplit(BASE).netloc


class BrowserResponse:
    def __init__(self, response):
        self.response = response
        self.status_code = response.status
        self.headers = CaseInsensitiveDict(response.headers)

    @property
    def content(self):
        try:
            return self.response.body()
        except BrowserError as exc:
            raise requests.ConnectionError("Browser response is unavailable") from exc

    def json(self):
        return json.loads(self.content)

    def iter_content(self, chunk_size):
        data = self.content
        for offset in range(0, len(data), chunk_size):
            yield data[offset:offset + chunk_size]

    def close(self):
        with suppress(BrowserError):
            self.response.dispose()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class BrowserSession:
    def __init__(self, context):
        self.context = context

    def get(self, url, *, timeout, allow_redirects, params=None, headers=None, stream=False):
        address = urlsplit(url)
        if address.scheme != "https" or address.netloc not in IMAGE_HOSTS | {WEBTOON_HOST} or allow_redirects:
            raise CrawlError("연결된 세션은 네이버 웹툰과 이미지 서버에만 사용할 수 있습니다.")
        try:
            reply = self.context.request.get(url, params=params, headers=headers,
                                             max_redirects=0, timeout=timeout[1] * 1000)
            return BrowserResponse(reply)
        except BrowserTimeout as exc:
            raise requests.Timeout("Browser request timed out") from exc
        except BrowserError as exc:
            raise requests.ConnectionError("Browser request failed") from exc


class NaverAccount:
    def __init__(self, profile=PROFILE):
        self.profile = profile
        self.marker = profile / ".connected"

    @property
    def connected(self):
        return self.marker.is_file()

    @contextmanager
    def browser(self, *, headless):
        try:
            with sync_playwright() as playwright:
                context = playwright.chromium.launch_persistent_context(
                    str(self.profile), channel="msedge", headless=headless,
                )
                try:
                    yield context
                finally:
                    with suppress(BrowserError):
                        context.close()
        except BrowserError as exc:
            raise CrawlError("네이버 연결용 Edge를 열 수 없습니다. Edge 설치 상태와 전용 창이 열려 있는지 확인해 주세요.") from exc

    def connect(self, cancelled):
        with self.browser(headless=False) as context:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(LOGIN, wait_until="commit", timeout=20_000)
            while context.pages and not cancelled.is_set():
                try:
                    context.pages[0].wait_for_timeout(250)
                except BrowserError:
                    if context.pages:
                        continue
                    break
        if not cancelled.is_set():
            self.marker.touch()
            return True
        return False

    def disconnect(self):
        if self.connected:
            with self.browser(headless=True) as context:
                context.clear_cookies()
            self.marker.unlink(missing_ok=True)

    @contextmanager
    def session(self):
        if self.connected:
            with self.browser(headless=True) as context:
                yield BrowserSession(context)
        else:
            with requests.Session() as session:
                yield session
