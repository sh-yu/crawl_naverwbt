import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

BASE = "https://comic.naver.com"
CATEGORIES = {"WEBTOON": "webtoon", "BEST_CHALLENGE": "bestChallenge", "CHALLENGE": "challenge"}
IMAGE_HOSTS = {"image-comic.pstatic.net", "shared-comic.pstatic.net"}


class CrawlError(Exception):
    pass


def positive(value, label):
    if type(value) is int and 0 < value <= 2_147_483_647:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
        return positive(int(value), label)
    raise CrawlError(f"{label}에 올바른 양의 정수를 입력해 주세요.")


def parse_source(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise CrawlError("네이버 웹툰 주소나 작품 번호를 입력해 주세요.")
    value = value.strip()
    if re.fullmatch(r"[0-9]+", value):
        return positive(value, "작품 번호"), None
    if value.startswith(("comic.naver.com/", "m.comic.naver.com/")):
        value = f"https://{value}"
    try:
        url = urlsplit(value)
    except ValueError as exc:
        raise CrawlError("웹툰 주소를 확인해 주세요.") from exc
    if (
        url.scheme in {"http", "https"}
        and url.netloc.lower() in {"comic.naver.com", "m.comic.naver.com"}
        and re.fullmatch(r"/(?:webtoon|bestChallenge|challenge)/(?:list|detail)(?:\.nhn)?/?", url.path)
    ):
        query = parse_qs(url.query, keep_blank_values=True)
        title = positive(query.get("titleId", [None])[0], "작품 번호")
        episode = positive(query["no"][0], "회차 번호") if "no" in query else None
        return title, episode
    raise CrawlError("네이버 웹툰의 작품 목록 또는 회차 주소를 입력해 주세요.")


def naver_url(category, title_id, episode=None):
    action = "list" if episode is None else "detail"
    query = {"titleId": title_id}
    if episode is not None:
        query["no"] = episode
    return f"{BASE}/{category}/{action}?{urlencode(query)}"


def image_url(value):
    try:
        parsed = urlsplit(urljoin(BASE, value or ""))
    except ValueError:
        return None
    if parsed.scheme == "https" and parsed.netloc.lower() in IMAGE_HOSTS:
        return parsed.geturl()
    return None


def panel_urls(html):
    soup = BeautifulSoup(html, "html.parser")
    images = soup.select(".wt_viewer img[id^=content_image_], #comic_view_area img[id^=content_image_]")
    if not images:
        # Older viewers identify the panel images by alt text instead.
        images = soup.select('.wt_viewer img[alt="comic content"]')
    urls = []
    for img in images:
        url = next(
            (url for attr in ("data-src", "data-original", "src") if (url := image_url(img.get(attr)))),
            None,
        )
        if url is None:
            raise CrawlError("뷰어에서 패널 이미지 주소를 읽지 못했습니다.")
        if url not in urls:
            urls.append(url)
    if not urls:
        raise CrawlError("공개 뷰어의 이미지를 찾을 수 없습니다. 회차의 공개 상태를 확인해 주세요.")
    return urls


class Naver:
    def __init__(self, session):
        self.session = session

    def _get(self, url, **kwargs):
        try:
            response = self.session.get(url, timeout=(6, 20), allow_redirects=False, **kwargs)
            if not 200 <= response.status_code < 300:
                status = response.status_code
                response.close()
                if status in {301, 302, 303, 307, 308, 401, 403}:
                    raise CrawlError("네이버에서 접근을 제한했습니다. 로그인 연결과 회차 이용 권한을 확인해 주세요.")
                if status in {400, 404}:
                    raise CrawlError("작품 또는 회차를 찾을 수 없습니다. 주소와 번호를 확인해 주세요.")
                if status == 429:
                    raise CrawlError("네이버의 요청 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.")
                raise CrawlError(f"네이버 서버 응답 오류가 발생했습니다. (HTTP {status})")
            return response
        except requests.Timeout as exc:
            raise CrawlError("네이버의 응답이 지연되고 있습니다. 다시 시도해 주세요.") from exc
        except requests.RequestException as exc:
            raise CrawlError("네이버에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요.") from exc

    def _json(self, endpoint, **params):
        with self._get(f"{BASE}/api/article/list{endpoint}", params=params) as response:
            try:
                data = response.json()
            except ValueError as exc:
                raise CrawlError("네이버의 작품 정보를 읽지 못했습니다.") from exc
        if not isinstance(data, dict):
            raise CrawlError("네이버의 작품 정보를 읽지 못했습니다.")
        return data

    def title(self, title_id):
        data = self._json("/info", titleId=title_id)
        category = CATEGORIES.get(data.get("webtoonLevelCode"))
        if not category or not data.get("titleName"):
            raise CrawlError("지원되는 공개 작품 정보를 찾지 못했습니다.")
        return {
            "id": title_id,
            "name": data["titleName"],
            "category": category,
            "authors": list(dict.fromkeys(
                artist["name"] for artist in data.get("communityArtists") or [] if artist.get("name")
            )),
            "synopsis": data.get("synopsis") or "",
            "thumbnail": image_url(data.get("posterThumbnailUrl")) or image_url(data.get("thumbnailUrl")),
            "url": naver_url(category, title_id),
        }

    def episodes(self, title, page, sort):
        data = self._json("", titleId=title["id"], page=page, sort=sort)
        info = data.get("pageInfo") or {}
        return {
            "page": info.get("page") or page,
            "pages": max(1, info.get("totalPages") or 0),
            "total": data.get("totalCount") or 0,
            "episodes": [
                {
                    "no": row["no"],
                    "name": row.get("subtitle") or f'{row["no"]}번 회차',
                    "date": row.get("serviceDateDescription") or "",
                    "locked": bool(row.get("charge") or row.get("thumbnailLock") or row.get("thumbnailClock")),
                    "thumbnail": image_url(row.get("thumbnailUrl")),
                    "url": naver_url(title["category"], title["id"], row["no"]),
                }
                for row in data.get("articleList") or []
            ],
        }

    def catalog(self, title):
        first = self.episodes(title, 1, "ASC")
        rows = {row["no"]: row for row in first["episodes"]}
        for page in range(2, first["pages"] + 1):
            result = self.episodes(title, page, "ASC")
            if result["page"] != page or result["total"] != first["total"]:
                raise CrawlError("조회 중 회차 목록이 바뀌었습니다. 다시 조회해 주세요.")
            rows.update((row["no"], row) for row in result["episodes"])
        if len(rows) != first["total"]:
            raise CrawlError("전체 회차를 확인하지 못했습니다. 다시 조회해 주세요.")
        return [rows[number] for number in sorted(rows)]

    def panels(self, title, episode):
        url = naver_url(title["category"], title["id"], episode)
        with self._get(url) as response:
            urls = panel_urls(response.content)
        return url, urls

    def download_panel(self, url, referer, target):
        try:
            with self._get(url, headers={"Referer": referer}, stream=True) as response:
                if not response.headers.get("Content-Type", "").lower().startswith("image/"):
                    raise CrawlError("패널 서버가 이미지 형식으로 응답하지 않았습니다.")
                size = 0
                with target.open("wb") as output:
                    for chunk in response.iter_content(chunk_size=128 * 1024):
                        size += len(chunk)
                        if size > 32 * 1024 * 1024:
                            raise CrawlError("패널 하나의 최대 크기인 32MB를 초과했습니다.")
                        output.write(chunk)
        except requests.RequestException as exc:
            raise CrawlError("패널을 받는 중 연결이 끊겼습니다. 회차를 다시 저장해 주세요.") from exc
