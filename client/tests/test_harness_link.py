import http.server
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.parse

from lesson_scribe.harness_link import HarnessAvailability, HarnessConnection, HarnessError, discover


class FixtureServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FixtureHandler)
        self.calls = []
        self.prompt_status = 200
        self.prompt_accepted = True
        self.invalid_echo = False
        self.reject_auth = False
        self.redirect = "/"

    @property
    def launch_url(self):
        return f"http://127.0.0.1:{self.server_port}/?token=fixture-token"


class FixtureHandler(http.server.BaseHTTPRequestHandler):
    """Synthetic authorized loopback RPC; no real Harness, accounts or models."""

    def log_message(self, *args):
        return

    def do_GET(self):
        self.server.calls.append(("GET", urllib.parse.urlsplit(self.path).path, None))
        if self.path != "/?token=fixture-token" or self.server.reject_auth:
            self.send_error(401)
            return
        self.send_response(302)
        self.send_header("Set-Cookie", "fixture-auth=fixture-session; Path=/; HttpOnly; SameSite=Strict")
        self.send_header("Location", self.server.redirect)
        self.end_headers()

    def do_POST(self):
        if self.headers.get("Cookie") != "fixture-auth=fixture-session":
            self.send_error(401)
            return
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length))
        self.server.calls.append(("POST", self.path, payload))
        method = self.path.removeprefix("/api/")
        if (
            payload["type"] != "client-request" or payload["method"] != method
            or self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}"
        ):
            self.send_error(400)
            return
        if method == "session/list" and payload["payload"] == {"args": {"_request": {}}}:
            value = {"items": [
                {"sessionId": "session-first", "projections": {"values": {"title": "课内翻译"}}},
                {"sessionId": "session-hidden", "origin": "subagent"},
                {"sessionId": "session-archived", "archived": True},
                {"sessionId": "session-old", "formatStatus": "migration-required"},
                {"sessionId": "session-untitled", "projections": {"values": {"title": None}}},
            ]}
        elif method == "session/prompt":
            if self.server.prompt_status != 200:
                self.send_error(self.server.prompt_status)
                return
            value = {"accepted": self.server.prompt_accepted}
        else:
            self.send_error(404)
            return
        response = json.dumps({
            "type": "server-response",
            "rpcId": "wrong-echo" if self.server.invalid_echo else payload["rpcId"],
            "result": {"ok": True, "value": value},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


class HarnessConnectionTests(unittest.TestCase):
    def setUp(self):
        self.server = FixtureServer()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.connection = HarnessConnection()

    def tearDown(self):
        self.connection.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_connect_reads_only_ordinary_summaries_and_sends_once(self):
        self.assertFalse(self.connection.connected)
        choices = self.connection.connect(self.server.launch_url)
        self.assertTrue(self.connection.connected)
        self.assertEqual(
            choices,
            [("session-first", "课内翻译"), ("session-untitled", "未命名会话 · session-untitled")],
        )
        self.assertEqual([call[1] for call in self.server.calls], ["/", "/api/session/list"])
        self.assertEqual(self.connection.list_targets(), choices)
        receipt = self.connection.send("session-first", "Example classroom text.")
        sent = self.server.calls[-1][2]["payload"]["args"]["request"]
        self.assertEqual(sent, {
            "requestId": receipt,
            "sessionId": "session-first",
            "mode": "queue",
            "content": [{"type": "text", "text": "Example classroom text."}],
        })
        self.assertEqual(len([call for call in self.server.calls if call[1] == "/api/session/prompt"]), 1)
        self.connection.close()
        self.assertFalse(self.connection.connected)

    def test_no_send_to_unknown_or_unconnected_target(self):
        with self.assertRaises(HarnessError):
            self.connection.send("session-first", "example")
        self.connection.connect(self.server.launch_url)
        with self.assertRaises(HarnessError):
            self.connection.send("session-hidden", "example")
        with self.assertRaises(HarnessError):
            self.connection.send("session-first", "  ")
        self.assertEqual([call[1] for call in self.server.calls], ["/", "/api/session/list"])

    def test_invalid_origin_or_token_stops_before_network(self):
        for url in (
            "https://example.com:3080/?token=fixture-token",
            "http://127.0.0.1:3080/?other=fixture-token",
            "http://127.0.0.1:3080/?token=one&token=two",
            "http://127.0.0.1:3080/path?token=fixture-token",
            "http://username@127.0.0.1:3080/?token=fixture-token",
        ):
            with self.subTest(url=url):
                with self.assertRaises(HarnessError):
                    self.connection.connect(url)
        self.assertEqual(self.server.calls, [])
        self.assertFalse(self.connection.connected)

    def test_auth_rejection_does_not_leak_token(self):
        self.server.reject_auth = True
        with self.assertRaises(HarnessError) as error:
            self.connection.connect(self.server.launch_url)
        self.assertNotIn("fixture-token", str(error.exception))
        self.assertFalse(self.connection.connected)
        self.assertEqual([call[1] for call in self.server.calls], ["/"])

    def test_unexpected_redirect_is_not_followed(self):
        self.server.redirect = "http://127.0.0.1:1/"
        with self.assertRaises(HarnessError) as error:
            self.connection.connect(self.server.launch_url)
        self.assertIn("跳转", str(error.exception))
        self.assertFalse(self.connection.connected)
        self.assertEqual([call[1] for call in self.server.calls], ["/"])

    def test_send_failure_never_retries_and_sanitizes_error(self):
        self.connection.connect(self.server.launch_url)
        self.server.prompt_status = 500
        with self.assertRaises(HarnessError) as error:
            self.connection.send("session-first", "sensitive synthetic text")
        self.assertIn("不会自动重发", str(error.exception))
        self.assertNotIn("sensitive synthetic text", str(error.exception))
        self.assertEqual(len([call for call in self.server.calls if call[1] == "/api/session/prompt"]), 1)

    def test_receipt_must_be_affirmative_and_match_rpc(self):
        self.connection.connect(self.server.launch_url)
        self.server.prompt_accepted = False
        with self.assertRaises(HarnessError):
            self.connection.send("session-first", "fixture")
        self.server.prompt_accepted = True
        self.server.invalid_echo = True
        with self.assertRaises(HarnessError):
            self.connection.send("session-first", "fixture")
        self.assertEqual(len([call for call in self.server.calls if call[1] == "/api/session/prompt"]), 2)

    def _launcher_patches(self):
        """No real process is started: synthetic child output and HTTP server."""
        from contextlib import ExitStack
        stack = ExitStack()
        self.addCleanup(stack.close)
        fake = FakeOwnedProcess(self.server.launch_url)
        launcher = stack.enter_context(patch("lesson_scribe.harness_link._spawn_web_host", return_value=fake))
        stopper = stack.enter_context(patch("lesson_scribe.harness_link._stop_web_host"))
        browser = stack.enter_context(patch("lesson_scribe.harness_link._open_authorized_browser"))
        stack.enter_context(patch("lesson_scribe.harness_link._DEFAULT_WEB_PORT", self.server.server_port))
        stack.enter_context(patch("lesson_scribe.harness_link._port_in_use", return_value=False))
        stack.enter_context(patch("lesson_scribe.harness_link._home_environment_changed", return_value=False))
        stack.enter_context(patch("lesson_scribe.harness_link.discover", return_value=HarnessAvailability(None, "fixture-dsh.cmd", False)))
        return fake, launcher, stopper, browser

    def test_owned_start_opens_official_auth_entry_then_can_detach(self):
        fake, launcher, stopper, browser = self._launcher_patches()
        choices = self.connection.start_and_connect()
        self.assertTrue(self.connection.connected)
        self.assertTrue(self.connection.owns_host)
        self.assertEqual(choices[0], ("session-first", "课内翻译"))
        self.assertEqual(self.connection.browser_url, f"http://127.0.0.1:{self.server.server_port}/")
        self.assertNotIn("token", self.connection.browser_url)
        self.assertTrue(fake.stdout.closed)
        launcher.assert_called_once_with("fixture-dsh.cmd")
        browser.assert_called_once_with(self.server.launch_url)
        self.connection.close(stop_owned=False)
        self.assertFalse(self.connection.connected)
        self.assertFalse(self.connection.owns_host)
        self.assertIsNone(self.connection.browser_url)
        stopper.assert_not_called()

    def test_explicit_stop_cleans_only_owned_host(self):
        fake, launcher, stopper, browser = self._launcher_patches()
        self.connection.start_and_connect(open_browser=False)
        self.connection.close()
        stopper.assert_called_once_with(fake)
        browser.assert_not_called()
        self.assertFalse(self.connection.owns_host)
        self.connection.connect(self.server.launch_url)
        self.connection.close()
        stopper.assert_called_once_with(fake)

    def test_start_failure_cleans_candidate_once_without_opening_browser(self):
        fake, launcher, stopper, browser = self._launcher_patches()
        self.server.reject_auth = True
        with self.assertRaises(HarnessError) as error:
            self.connection.start_and_connect()
        self.assertNotIn("fixture-token", str(error.exception))
        stopper.assert_called_once_with(fake)
        browser.assert_not_called()
        self.assertFalse(self.connection.connected)
        self.assertFalse(self.connection.owns_host)

    def test_timeout_cleans_only_candidate(self):
        fake, launcher, stopper, browser = self._launcher_patches()
        with patch("lesson_scribe.harness_link._await_launch_url", side_effect=HarnessError("启动等待超时")):
            with self.assertRaisesRegex(HarnessError, "超时"):
                self.connection.start_and_connect()
        stopper.assert_called_once_with(fake)
        browser.assert_not_called()

    def test_competing_desktop_port_or_changed_home_blocks_start(self):
        fake, launcher, stopper, browser = self._launcher_patches()
        with patch("lesson_scribe.harness_link.discover", return_value=HarnessAvailability("fixture.exe", "fixture.cmd", True)):
            with self.assertRaisesRegex(HarnessError, "退出"):
                self.connection.start_and_connect()
        with patch("lesson_scribe.harness_link._port_in_use", return_value=True):
            with self.assertRaisesRegex(HarnessError, "端口"):
                self.connection.start_and_connect()
        with patch("lesson_scribe.harness_link._home_environment_changed", return_value=True):
            with self.assertRaisesRegex(HarnessError, "目录"):
                self.connection.start_and_connect()
        with patch("lesson_scribe.harness_link.discover", return_value=HarnessAvailability(None, None, False)):
            with self.assertRaisesRegex(HarnessError, "未检测"):
                self.connection.start_and_connect()
        launcher.assert_not_called()
        stopper.assert_not_called()
        browser.assert_not_called()


class FakeOwnedProcess:
    def __init__(self, launch_url):
        self.stdout = io.StringIO("unrelated startup line\ndsh web: " + launch_url + "\n")
        self.pid = 12345
    def poll(self):
        return None


class HarnessDiscoveryTests(unittest.TestCase):
    def test_discovered_install_has_no_personal_path_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            executable = Path(tmp) / "Programs" / "DeepSeek Harness" / "DeepSeek Harness.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            with patch.dict("os.environ", {
                "LOCALAPPDATA": tmp, "ProgramFiles": "", "ProgramFiles(x86)": "",
            }), patch("lesson_scribe.harness_link.shutil.which", return_value=None), patch(
                "lesson_scribe.harness_link._desktop_process_running", return_value=False
            ):
                status = discover()
                self.assertTrue(status.installed)
                self.assertEqual(status.executable, str(executable))
                self.assertFalse(status.desktop_running)
                self.assertIn("已检测到", status.status)

    def test_unregistered_bundled_official_command_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / "Programs" / "DeepSeek Harness"
            cli = install / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
            cli.parent.mkdir(parents=True)
            cli.touch()
            (install / "DeepSeek Harness.exe").touch()
            with patch.dict("os.environ", {"LOCALAPPDATA": tmp, "ProgramFiles": "", "ProgramFiles(x86)": ""}), patch(
                "lesson_scribe.harness_link.shutil.which", return_value=None
            ), patch("lesson_scribe.harness_link._desktop_process_running", return_value=False):
                self.assertEqual(discover().cli, str(cli))


if __name__ == "__main__":
    unittest.main()
