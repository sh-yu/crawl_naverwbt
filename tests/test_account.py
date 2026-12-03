import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import get_ident
from time import sleep
from unittest.mock import Mock, patch

from naverwbt.account import LOGIN_STATUS, BrowserSession, LoginRequired, NaverAccount, check_login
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
            context.request.get.side_effect = [Mock(status=200, **{"json.return_value": {"login": True}}), response]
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
            BrowserSession(lambda action: action(context)).get(
                "https://example.org", timeout=(6, 20), allow_redirects=False
            )
        context.request.get.assert_not_called()

    def test_expired_profile_returns_an_anonymous_session_for_public_content(self):
        context = Mock()
        context.request.get.return_value = Mock(status=200, **{"json.return_value": {"naverLogin": False, "login": False}})
        with TemporaryDirectory() as profile:
            account = NaverAccount(Path(profile))
            account.marker.touch()
            browser = Mock()
            browser.__enter__ = Mock(return_value=context)
            browser.__exit__ = Mock(return_value=False)
            with patch.object(account, "browser", return_value=browser), account.session() as session:
                self.assertNotIsInstance(session, BrowserSession)
            self.assertFalse(account.connected)

    def test_naver_login_alone_is_not_webtoon_login(self):
        context = Mock()
        context.request.get.return_value = Mock(status=200, **{"json.return_value": {"naverLogin": True, "login": False}})
        with self.assertRaisesRegex(LoginRequired, "네이버 로그인은 확인"):
            check_login(context)
        self.assertEqual(context.request.get.call_args.args[0], LOGIN_STATUS)

    def test_live_edge_verifies_before_reusing_the_same_browser(self):
        context = Mock()
        page = Mock()
        page.wait_for_timeout.side_effect = lambda _: sleep(.005)
        context.pages = [page]
        calls = []
        confirmed = False

        def respond(url, **_):
            calls.append((url, get_ident()))
            if url == LOGIN_STATUS:
                return Mock(status=200, **{"json.return_value": {"naverLogin": confirmed, "login": confirmed}})
            return Mock(status=200, headers={}, **{"body.return_value": b'{"webtoonLevelCode":"WEBTOON","titleName":"Example"}'})

        context.request.get.side_effect = respond
        with TemporaryDirectory() as profile:
            account = NaverAccount(Path(profile))
            browser = Mock()
            browser.__enter__ = Mock(return_value=context)
            browser.__exit__ = Mock(return_value=False)
            with patch.object(account, "browser", return_value=browser) as launch:
                try:
                    account.connect()
                    self.assertFalse(account.connected)
                    self.assertTrue(account.awaiting_confirmation)
                    with account.session() as session:
                        self.assertNotIsInstance(session, BrowserSession)
                    with self.assertRaises(LoginRequired):
                        account.confirm()
                    confirmed = True
                    account.confirm()
                    with account.session() as session:
                        self.assertEqual(Naver(session).title(42)["name"], "Example")
                    self.assertTrue(account.connected)
                    self.assertEqual(launch.call_count, 1)
                    self.assertEqual(len({thread for _, thread in calls}), 1)
                    self.assertNotEqual(calls[0][1], get_ident())
                finally:
                    account.close()
