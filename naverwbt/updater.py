import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import requests

from . import __version__
from .naver import CrawlError

REPOSITORY = "sh-yu/crawl_naverwbt"
RELEASES = f"https://github.com/{REPOSITORY}/releases"
API = f"https://api.github.com/repos/{REPOSITORY}/releases"
ASSET = "WebtoonArchive.exe"
MAX_ASSET_SIZE = 150 * 1024 * 1024
INSTALL = "--install-webtoon-update"
STAGE_PREFIX = ".webtoon-update-"
CLEANUP = "WEBTOON_UPDATE_CLEANUP"
OUTPUT = "WEBTOON_UPDATE_OUTPUT"


def version_tuple(text):
    if not isinstance(text, str) or not re.fullmatch(r"v?[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", text):
        return None
    return tuple(int(part) for part in text.removeprefix("v").split("."))


@dataclass(frozen=True)
class Release:
    tag: str
    size: int
    digest: str

    @property
    def url(self):
        return f"{RELEASES}/download/{self.tag}/{ASSET}"


def available_release(entries, current=__version__):
    if not isinstance(entries, list):
        raise ValueError("Expected a GitHub releases list")
    candidate = None
    current_version = version_tuple(current)
    for entry in entries:
        tag = entry.get("tag_name")
        version = version_tuple(tag)
        if not version or version <= current_version or entry.get("draft") or entry.get("prerelease"):
            continue
        for asset in entry.get("assets", []):
            size, digest = asset.get("size"), asset.get("digest") or ""
            if (asset.get("name") == ASSET and asset.get("state") == "uploaded"
                and type(size) is int and 0 < size <= MAX_ASSET_SIZE
                and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
                if candidate is None or version > version_tuple(candidate.tag):
                    candidate = Release(tag, size, digest[7:])
    return candidate


def check_for_update():
    try:
        response = requests.get(API, params={"per_page": 30}, timeout=(5, 12),
                                headers={"Accept": "application/vnd.github+json"})
        response.raise_for_status()
        return available_release(response.json())
    except (requests.RequestException, TypeError, ValueError) as exc:
        raise CrawlError("GitHub에서 버전 내역을 확인하지 못했습니다.") from exc


def download(release, target, progress):
    digest = hashlib.sha256()
    received = 0
    try:
        with requests.get(release.url, timeout=(6, 25), stream=True) as response:
            response.raise_for_status()
            with target.open("xb") as binary:
                for chunk in response.iter_content(256 * 1024):
                    received += len(chunk)
                    if received > release.size:
                        raise CrawlError("업데이트 파일 크기가 GitHub와 일치하지 않습니다.")
                    digest.update(chunk)
                    binary.write(chunk)
                    progress(received, release.size)
    except requests.RequestException as exc:
        raise CrawlError("업데이트 파일을 다운로드하지 못했습니다.") from exc
    if received != release.size or digest.hexdigest() != release.digest:
        raise CrawlError("업데이트 파일의 SHA-256이 GitHub와 일치하지 않습니다.")
    with target.open("rb") as binary:
        if binary.read(2) != b"MZ":
            raise CrawlError("Windows 실행 파일 형식을 확인할 수 없습니다.")


def installed_exe():
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return None


def prepare(release, progress):
    target = installed_exe()
    if target is None:
        raise CrawlError("Windows EXE에서 자체 업데이트를 실행할 수 있습니다.")
    try:
        stage = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=target.parent))
    except OSError as exc:
        raise CrawlError("실행 파일 폴더에 쓸 수 없습니다. GitHub에서 EXE를 받아 교체해 주세요.") from exc
    try:
        download(release, stage / ASSET, progress)
    except Exception:
        cleanup(stage, target)
        raise
    return stage


def launch_installer(stage, digest, output):
    target = installed_exe()
    env = {"PYINSTALLER_RESET_ENVIRONMENT": "1", OUTPUT: str(output) if output else ""}
    subprocess.Popen([str(stage / ASSET), INSTALL, str(target), digest], env={**os.environ, **env})


def valid_stage(stage, target):
    return (target.is_absolute() and target.suffix.lower() == ".exe" and stage.parent == target.parent
            and re.fullmatch(r"\.webtoon-update-[a-z0-9_]{8}", stage.name) and not stage.is_symlink())


def cleanup(stage, target):
    if not valid_stage(stage, target):
        return True
    try:
        for name in (ASSET, "replacement.exe", "previous.exe"):
            (stage / name).unlink(missing_ok=True)
        stage.rmdir()
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def install(target, digest):
    running = installed_exe()
    if running is None or running.name != ASSET or not valid_stage(running.parent, target):
        raise CrawlError("업데이트 작업 경로가 올바르지 않습니다.")
    with running.open("rb") as binary:
        if hashlib.file_digest(binary, "sha256").hexdigest() != digest:
            raise CrawlError("업데이트 파일 검증에 실패했습니다.")
    stage = running.parent
    backup, replacement = stage / "previous.exe", stage / "replacement.exe"
    shutil.copyfile(target, backup)
    shutil.copyfile(running, replacement)
    deadline = time.monotonic() + 45
    while True:
        try:
            replacement.replace(target)
            break
        except PermissionError:
            if time.monotonic() >= deadline:
                raise CrawlError("실행 중인 웹툰 저장소를 모두 닫은 뒤 다시 업데이트해 주세요.")
            time.sleep(0.35)
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1", CLEANUP: str(stage)}
    output = env.pop(OUTPUT, "")
    try:
        subprocess.Popen([str(target), *(["--output", output] if output else [])], env=env)
    except OSError:
        backup.replace(target)
        raise


def installer_entry(target, digest):
    try:
        install(Path(target), digest)
        return 0
    except (CrawlError, OSError) as exc:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, str(exc), "업데이트 실패", 0x10)
        return 1
