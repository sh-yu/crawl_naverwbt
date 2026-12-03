import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from naverwbt.account import BrowserSession, NaverAccount
from naverwbt.naver import CrawlError, Naver


class AccountTests(unittest.TestCase):
    def test_connected_session_uses_browser_requests_without_following_redirects(self):
        context = Mock()
        response = context.request.get.return_value
        response.status = 200
        response.headers = {"content-type": "application/json"}
        response.body.return_value = b'{"webtoonLevelCode":"WEBTOON","titleName":"Example"}'
        with TemporaryDirectory() as profile:
            account = NaverAccount(Path(profile))
            account.marker.touch()
            browser = Mock()
            browser.__enter__ = Mock(return_value=context)
            browser.__exit__ = Mock()
            with patch.object(account, "browser", return_value=browser), account.session() as session:
                self.assertEqual(Naver(session).title(42)["name"], "Example")
            self.assertEqual(context.request.get.call_args.kwargs["max_redirects"], 0)
            self.assertNotIn("Cookie", context.request.get.call_args.kwargs.get("headers") or {})
            response.dispose.assert_called_once()

    def test_browser_session_cannot_send_requests_to_unrelated_hosts(self):
        context = Mock()
        with self.assertRaises(CrawlError):
            BrowserSession(context).get("https://example.org", timeout=(6, 20), allow_redirects=False)
        context.request.get.assert_not_called()
