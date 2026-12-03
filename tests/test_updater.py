import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from naverwbt import updater
from naverwbt.naver import CrawlError


def release(tag, *, prerelease=False):
    return {"tag_name": tag, "prerelease": prerelease, "assets": [
        {"name": updater.ASSET, "size": 12, "state": "uploaded", "digest": "sha256:" + "a" * 64},
    ]}


class UpdaterTests(unittest.TestCase):
    def test_compares_versions_numerically_and_ignores_prereleases(self):
        candidate = updater.available_release(
            [release("v2.3.0"), release("v2.10.0"), release("v3.0.0", prerelease=True)], current="2.2.0"
        )
        self.assertEqual(candidate.tag, "v2.10.0")
        self.assertIn("/releases/download/v2.10.0/WebtoonArchive.exe", candidate.url)
        self.assertIsNone(updater.available_release([release("v2.1.1")], current="2.2.0"))

    def test_rejects_corrupt_download_before_install(self):
        data = b"MZ" + b"update"
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / updater.ASSET
            response = MagicMock()
            response.__enter__.return_value = response
            response.iter_content.return_value = [data]
            with patch.object(updater.requests, "get", return_value=response), self.assertRaises(CrawlError):
                updater.download(updater.Release("v2.3.0", len(data), "0" * 64), target, lambda *_: None)

    def test_replacement_keeps_backup_and_restarts_target(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / updater.ASSET
            target.write_bytes(b"old")
            stage = root / f"{updater.STAGE_PREFIX}1234abcd"
            stage.mkdir()
            candidate = stage / updater.ASSET
            candidate.write_bytes(b"new")
            digest = hashlib.sha256(b"new").hexdigest()
            with patch.object(updater, "installed_exe", return_value=candidate), patch.object(
                updater.subprocess, "Popen"
            ) as launch:
                updater.install(target, digest)
            self.assertEqual(target.read_bytes(), b"new")
            self.assertEqual((stage / "previous.exe").read_bytes(), b"old")
            self.assertEqual(launch.call_args.args[0], [str(target)])
            self.assertTrue(updater.cleanup(stage, target))
