import json
import os
from concurrent.futures import CancelledError, Future, TimeoutError as WorkTimeout
from contextlib import contextmanager, suppress
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from urllib.parse import urlencode, urlsplit

import requests
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import TimeoutError as BrowserTimeout
from playwright.sync_api import sync_playwright
from requests.structures import CaseInsensitiveDict

from .naver import BASE, IMAGE_HOSTS, CrawlError

PROFILE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "WebtoonArchive" / "NaverProfile"
LOGIN = "https://nid.naver.com/nidlogin.login?" + urlencode({"url": f"{BASE}/index"})
LOGIN_STATUS = f"{BASE}/api/login/status"
WEBTOON_HOST = urlsplit(BASE).netloc


class LoginRequired(CrawlError):
    pass


def check_login(context):
    response = context.request.get(LOGIN_STATUS, max_redirects=0, timeout=12_000)
    try:
        if response.status in {301, 302, 303, 307, 308, 401}:
            raise LoginRequired("전용 Edge에서 네이버웹툰에 로그인한 뒤 다시 확인해 주세요.")
        if response.status != 200:
            raise CrawlError(f"네이버웹툰 로그인 상태를 확인하지 못했습니다. (HTTP {response.status})")
        status = response.json()
        if not isinstance(status, dict) or type(status.get("login")) is not bool:
            raise CrawlError("네이버웹툰 로그인 상태 응답을 읽지 못했습니다.")
        if not status["login"]:
            if status.get("naverLogin") is True:
                raise LoginRequired("네이버 로그인은 확인됐습니다. 전용 Edge에서 네이버웹툰의 로그인 상태를 확인해 주세요.")
            raise LoginRequired("전용 Edge에서 네이버웹툰에 로그인한 뒤 다시 확인해 주세요.")
    except ValueError as exc:
        raise CrawlError("네이버웹툰 로그인 상태 응답을 읽지 못했습니다.") from exc
    finally:
        response.dispose()


class LiveEdge:
    def __init__(self, browser):
        self.commands = Queue()
        self.ready = Future()
        self.closed = Event()
        self.stopping = Event()
        self.thread = Thread(target=self.run, args=(browser,), daemon=True)
        self.thread.start()

    def run(self, browser):
        try:
            with browser(headless=False) as context:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(LOGIN, wait_until="commit", timeout=20_000)
                self.ready.set_result(None)
                while context.pages and not self.stopping.is_set():
                    try:
                        action, result = self.commands.get_nowait()
                    except Empty:
                        try:
                            context.pages[0].wait_for_timeout(125)
                        except BrowserError:
                            if context.pages:
                                continue
                            break
                        except IndexError:
                            break
                    else:
                        if result.set_running_or_notify_cancel():
                            try:
                                result.set_result(action(context))
                            except Exception as exc:
                                result.set_exception(exc)
        except Exception as exc:
            if not self.ready.done():
                self.ready.set_exception(exc)
        finally:
            self.closed.set()
            while not self.commands.empty():
                _, result = self.commands.get_nowait()
                result.cancel()

    def call(self, action):
        if self.closed.is_set() or self.stopping.is_set():
            raise LoginRequired("전용 Edge 창이 닫혔습니다. 로그인 연결을 다시 열어 주세요.")
        result = Future()
        self.commands.put((action, result))
        try:
            return result.result(timeout=32)
        except CancelledError as exc:
            raise LoginRequired("전용 Edge 창이 닫혔습니다. 로그인 연결을 다시 열어 주세요.") from exc
        except WorkTimeout as exc:
            result.cancel()
            raise CrawlError("전용 Edge 응답이 지연되고 있습니다.") from exc

    def close(self):
        self.stopping.set()
        self.thread.join(timeout=3)


class BrowserResponse:
    def __init__(self, response):
        try:
            self.status_code = response.status
            self.headers = CaseInsensitiveDict(response.headers)
            self.content = response.body() if 200 <= self.status_code < 300 else b""
        finally:
            response.dispose()

    def json(self):
        return json.loads(self.content)

    def iter_content(self, chunk_size):
        data = self.content
        for offset in range(0, len(data), chunk_size):
            yield data[offset:offset + chunk_size]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class BrowserSession:
    def __init__(self, run):
        self.run = run

    def get(self, url, *, timeout, allow_redirects, params=None, headers=None, stream=False):
        address = urlsplit(url)
        if address.scheme != "https" or address.netloc not in IMAGE_HOSTS | {WEBTOON_HOST} or allow_redirects:
            raise CrawlError("연결된 세션은 네이버 웹툰과 이미지 서버에만 사용할 수 있습니다.")
        def fetch(context):
            result = context.request.get(url, params=params, headers=headers, max_redirects=0, timeout=timeout[1] * 1000)
            return BrowserResponse(result)

        try:
            return self.run(fetch)
        except BrowserTimeout as exc:
            raise requests.Timeout("Browser request timed out") from exc
        except BrowserError as exc:
            raise requests.ConnectionError("Browser request failed") from exc


class NaverAccount:
    def __init__(self, profile=PROFILE):
        self.profile = profile
        self.marker = profile / ".connected"
        self.worker = None
        self.verified = False

    @property
    def connected(self):
        return self.marker.is_file()

    @property
    def active(self):
        return self.worker is not None and not self.worker.closed.is_set()

    @property
    def awaiting_confirmation(self):
        return self.active and not self.verified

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

    def connect(self):
        self.close()
        self.marker.unlink(missing_ok=True)
        self.worker = LiveEdge(self.browser)
        try:
            self.worker.ready.result(timeout=40)
        except WorkTimeout as exc:
            self.close()
            raise CrawlError("네이버 로그인 창을 여는 데 시간이 너무 오래 걸립니다.") from exc

    def confirm(self):
        if not self.active:
            raise LoginRequired("전용 Edge 창이 닫혔습니다. 로그인 연결을 다시 열어 주세요.")
        try:
            self.worker.call(check_login)
        except LoginRequired:
            self.verified = False
            self.marker.unlink(missing_ok=True)
            raise
        except BrowserError as exc:
            raise CrawlError("네이버 로그인 상태를 확인하지 못했습니다.") from exc
        self.marker.touch()
        self.verified = True

    def close(self):
        if self.worker is not None:
            self.worker.close()
        self.worker = None
        self.verified = False

    def disconnect(self):
        if self.active:
            try:
                self.worker.call(lambda context: context.clear_cookies())
            finally:
                self.close()
        elif self.connected:
            with self.browser(headless=True) as context:
                context.clear_cookies()
        self.marker.unlink(missing_ok=True)

    @contextmanager
    def session(self):
        if self.active and self.verified:
            yield BrowserSession(self.worker.call)
            return
        if self.connected:
            with self.browser(headless=True) as context:
                try:
                    check_login(context)
                except LoginRequired:
                    self.marker.unlink(missing_ok=True)
                else:
                    yield BrowserSession(lambda action: action(context))
                    return
        with requests.Session() as session:
            yield session
