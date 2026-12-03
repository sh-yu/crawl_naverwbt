import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests

from . import __version__
from .export import FORMATS, episode_numbers, episode_range, export_episodes
from .naver import CrawlError, MAX_EPISODES, Naver, parse_source, positive

STATIC = Path(__file__).with_name("static")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


class Disconnected(Exception):
    pass


class Workspace(ThreadingHTTPServer):
    def __init__(self, port, output):
        super().__init__(("127.0.0.1", port), Handler)
        self.output = output
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"
        self.export_lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        pass

    def headers_for(self, status, content_type, length=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' https://image-comic.pstatic.net https://shared-comic.pstatic.net; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        )
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def send_json(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.headers_for(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            self.send_json(403, {"error": "로컬 작업실 주소에서 다시 열어 주세요."})
            return
        url = urlsplit(self.path)
        if url.path in ASSETS:
            name, mime = ASSETS[url.path]
            body = (STATIC / name).read_bytes()
            self.headers_for(200, mime, len(body))
            self.wfile.write(body)
            return
        if url.path == "/api/settings":
            self.send_json(200, {"output": str(self.server.output), "version": __version__, "limit": MAX_EPISODES})
            return
        if url.path != "/api/episodes":
            self.send_json(404, {"error": "페이지를 찾을 수 없습니다."})
            return
        query = parse_qs(url.query)
        try:
            title_id, episode = parse_source(query.get("source", [""])[0])
            page = positive(query.get("page", ["1"])[0], "페이지")
            sort = query.get("sort", ["DESC"])[0]
            if sort not in {"ASC", "DESC"}:
                raise CrawlError("회차 정렬 옵션을 확인해 주세요.")
            with requests.Session() as session:
                naver = Naver(session)
                title = naver.title(title_id)
                result = naver.episodes(title, page, sort)
            self.send_json(200, {"title": title, "requestedEpisode": episode, **result})
        except CrawlError as exc:
            self.send_json(422, {"error": str(exc)})
        except (KeyError, TypeError, ValueError):
            logging.exception("Unexpected Naver response")
            self.send_json(502, {"error": "네이버의 회차 목록 형식이 변경되었습니다."})

    def read_export(self):
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 8_192:
            raise CrawlError("저장 요청의 크기를 확인해 주세요.")
        data = json.loads(self.rfile.read(length))
        if not isinstance(data, dict):
            raise CrawlError("저장 요청 형식을 확인해 주세요.")
        title_id = positive(data.get("titleId"), "작품 번호")
        format_name = data.get("format")
        if format_name not in FORMATS:
            raise CrawlError("JPG 또는 ZIP 저장 형식을 선택해 주세요.")
        if "range" in data:
            bounds = data["range"]
            if not isinstance(bounds, dict):
                raise CrawlError("회차 범위를 확인해 주세요.")
            numbers = episode_range(bounds.get("first"), bounds.get("last"))
        else:
            numbers = episode_numbers(data.get("episodes"))
        return title_id, numbers, format_name

    def do_POST(self):
        if self.headers.get("Host") != self.server.host or self.headers.get("Origin") != self.server.origin:
            self.send_json(403, {"error": "로컬 작업실 주소에서 다시 열어 주세요."})
            return
        if self.path != "/api/export":
            self.send_json(404, {"error": "페이지를 찾을 수 없습니다."})
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "저장 요청 형식을 확인해 주세요."})
            return
        if not self.server.export_lock.acquire(blocking=False):
            self.send_json(409, {"error": "이미 진행 중인 저장이 있습니다. 잠시 후 다시 시도해 주세요."})
            return
        try:
            with requests.Session() as session:
                naver = Naver(session)
                try:
                    title_id, numbers, format_name = self.read_export()
                    title = naver.title(title_id)
                except CrawlError as exc:
                    self.send_json(422, {"error": str(exc)})
                    return
                except (TypeError, ValueError, KeyError):
                    self.send_json(422, {"error": "저장 요청 또는 네이버의 작품 정보를 읽지 못했습니다."})
                    return
                self.headers_for(200, "application/x-ndjson; charset=utf-8")
                export_episodes(naver, title, numbers, self.server.output, format_name, self.emit)
                self.emit({"type": "done"})
        except (Disconnected, BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.server.export_lock.release()

    def emit(self, event):
        try:
            self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError) as exc:
            raise Disconnected from exc
