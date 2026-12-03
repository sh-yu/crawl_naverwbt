import re
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

from PIL import Image, UnidentifiedImageError

from .naver import CrawlError, positive

FORMATS = {"jpg", "zip"}
JPEG_MAX_HEIGHT = 32_000
JPEG_PIXEL_BUDGET = 32_000_000
EXTENSIONS = {"JPEG": "jpg", "PNG": "png", "GIF": "gif", "WEBP": "webp", "AVIF": "avif"}


def episode_numbers(values):
    if not isinstance(values, list) or not values:
        raise CrawlError("회차를 한 개 이상 선택해 주세요.")
    return sorted({positive(value, "회차 번호") for value in values})


def episode_range(first, last):
    first = positive(first, "시작 회차")
    last = positive(last, "끝 회차")
    if first > last:
        raise CrawlError("끝 회차 번호는 시작 번호 이상이어야 합니다.")
    return range(first, last + 1)


def jpg_files(panels, target):
    width = max(panel[2] for panel in panels)
    if width > 32_000:
        raise CrawlError("패널 너비가 JPG 형식의 지원 범위를 초과했습니다. 원본 ZIP으로 저장해 주세요.")
    remaining = sum(panel[3] for panel in panels)
    height_limit = min(JPEG_MAX_HEIGHT, JPEG_PIXEL_BUDGET // width)
    page, offset = 1, 0

    with ExitStack() as stack:
        canvas = stack.enter_context(Image.new("RGB", (width, min(remaining, height_limit)), "white"))
        for path, _, _, height in panels:
            with Image.open(path) as panel, panel.convert("RGBA") as rgba:
                top = 0
                while top < height:
                    count = min(height - top, canvas.height - offset)
                    with rgba.crop((0, top, rgba.width, top + count)) as strip:
                        canvas.paste(strip, (0, offset), strip)
                    top += count
                    offset += count
                    remaining -= count
                    if offset == canvas.height:
                        canvas.save(target / f"part-{page:03}.jpg", quality=92)
                        stack.close()
                        page += 1
                        offset = 0
                        if remaining:
                            canvas = stack.enter_context(
                                Image.new("RGB", (width, min(remaining, height_limit)), "white")
                            )


def title_folder(output, title):
    safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title["name"]).strip(" .")[:65]
    return output / f'{safe_title or "Webtoon"} ({title["id"]})'


def export_files(folder, format_name):
    if format_name == "zip":
        files = [folder / "panels.zip"]
    else:
        files = sorted(folder.glob("part-*.jpg"), key=lambda path: int(path.stem[5:])
                       if path.stem[5:].isdigit() else 0)
        if any(path.name != f"part-{index:03}.jpg" for index, path in enumerate(files, 1)):
            return []
    return files if all(path.is_file() and path.stat().st_size > 0 for path in files) else []


def save_episode(naver, title, number, output, format_name, progress, *, series_folder=None):
    parent = series_folder if series_folder is not None else title_folder(output, title)
    destination = parent / f"{number:03}-{format_name.upper()}"
    if destination.is_dir():
        if export_files(destination, format_name):
            return "exists", destination
        raise CrawlError("같은 이름의 회차 폴더에 완성된 파일이 없습니다. 기존 폴더를 확인해 주세요.")
    referer, urls = naver.panels(title, number)
    parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".episode-", dir=parent) as staging:
        staging = Path(staging)
        finished = staging / "complete"
        finished.mkdir()
        panels = []
        for index, url in enumerate(urls, 1):
            progress(index - 1, len(urls))
            path = staging / f"{index:04}"
            naver.download_panel(url, referer, path)
            try:
                with Image.open(path) as image:
                    extension = EXTENSIONS.get(image.format)
                    if extension is None:
                        raise CrawlError(f"{index}번째 패널의 이미지 형식을 지원하지 않습니다.")
                    width, height = image.size
                    image.verify()
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
                raise CrawlError(f"{index}번째 패널 파일을 읽을 수 없습니다. 회차를 다시 저장해 주세요.") from exc
            panels.append((path, extension, width, height))
        progress(len(urls), len(urls))
        if format_name == "zip":
            with ZipFile(finished / "panels.zip", "w", compression=ZIP_STORED) as zipped:
                for path, extension, _, _ in panels:
                    zipped.write(path, f"{path.name}.{extension}")
        else:
            jpg_files(panels, finished)
        progress(len(urls), len(urls))
        try:
            finished.rename(destination)
        except OSError:
            if export_files(destination, format_name):
                return "exists", destination
            raise
    return "saved", destination


def export_episodes(naver, title, numbers, output, format_name, emit, *, series_folder=None):
    for index, number in enumerate(numbers, 1):
        activity = {"number": number, "index": index, "total": len(numbers)}
        emit({"type": "start", **activity})

        def progress(panels_done, panels_total):
            emit({"type": "progress", "panels": panels_done, "panelTotal": panels_total, **activity})

        try:
            status, path = save_episode(naver, title, number, output, format_name, progress, series_folder=series_folder)
        except CrawlError as exc:
            emit({"type": "failed", "message": str(exc), **activity})
        except (OSError, ValueError, Image.DecompressionBombError):
            emit({"type": "failed", "message": "이미지를 처리하거나 저장하지 못했습니다. 저장 경로와 용량을 확인해 주세요.", **activity})
        else:
            emit({"type": status, "path": str(path), **activity})
