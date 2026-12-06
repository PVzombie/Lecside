"""Synthetic tests only: no real Harness profile, messages or installation."""
import hashlib
import http.server
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch

from lesson_scribe import harness_desktop as desktop
from lesson_scribe.harness_link import HarnessError


TOKEN = "a" * 64
TARGETS = [{"id": "classroom-1", "title": "葡萄酒外教课"}, {"id": "classroom-2", "title": "土壤课"}]


class FixtureServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FixtureHandler)
        self.calls = []
        self.bound = None
        self.token = TOKEN
        self.items = [dict(item) for item in TARGETS]
        self.redirect = False
        self.reject = False
        self.bad_receipt = False
        self.large_response = False
        self.plugin_version = desktop._PLUGIN_VERSION
        self.checkpoint_status = {"status": "pending"}
        self.checkpoint_supported = True


class FixtureHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.request_handler()

    def do_POST(self):
        self.request_handler()

    def request_handler(self):
        if self.headers.get("Authorization") != "Bearer " + self.server.token:
            self.send_error(401)
            return
        payload = None
        if self.command == "POST":
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length))
        self.server.calls.append((self.command, self.path, payload))
        if self.server.redirect:
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/rejected")
            self.end_headers()
            return
        if self.server.reject:
            self.send_error(403, "secret message from fixture")
            return
        if self.path == "/v1/status" and self.command == "GET":
            value = {"protocol": 1, "ready": True}
            if self.server.plugin_version is not None:
                value["version"] = self.server.plugin_version
                if self.server.plugin_version == desktop._PLUGIN_VERSION:
                    value["checkpoints"] = self.server.checkpoint_supported
        elif self.path == "/v1/sessions" and self.command == "GET":
            value = {"items": self.server.items}
        elif self.path == "/v1/bind" and self.command == "POST":
            self.server.bound = payload["id"]
            value = {"ok": True}
        elif self.path == "/v1/send" and self.command == "POST":
            if payload["id"] != self.server.bound:
                self.send_error(403)
                return
            value = {"receipt": "" if self.server.bad_receipt else "fixture-confirmed-receipt"}
        elif self.path == "/v1/checkpoint/send" and self.command == "POST":
            if payload["id"] != self.server.bound:
                self.send_error(403)
                return
            value = {"receipt": "" if self.server.bad_receipt else "fixture-checkpoint-receipt"}
        elif self.path == "/v1/checkpoint/result" and self.command == "POST":
            if payload["id"] != self.server.bound:
                self.send_error(403)
                return
            value = self.server.checkpoint_status
        else:
            self.send_error(404)
            return
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(desktop._MAX_RESPONSE + 1 if self.server.large_response else len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (OSError, BrokenPipeError):
            pass


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.environment = patch.dict("os.environ", {
            "LOCALAPPDATA": self.temp.name,
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "ALL_PROXY": "http://127.0.0.1:1",
            "NO_PROXY": "",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.server = FixtureServer()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._close_server)
        self.connection = desktop.DesktopConnection()
        self.addCleanup(self.connection.close)
        self.write_descriptor()

    def _close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def write_descriptor(self, **changes):
        path = desktop._discovery_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        value = {"protocol": 1, "port": self.server.server_port, "pid": 9876, "token": TOKEN}
        value.update(changes)
        path.write_text(json.dumps(value), encoding="utf-8")

    def test_explicit_connect_bind_send_and_close(self):
        self.assertFalse(self.connection.connected)
        expected = [("classroom-1", "葡萄酒外教课"), ("classroom-2", "土壤课")]
        self.assertEqual(self.connection.connect(), expected)
        self.assertEqual(self.server.calls, [("GET", "/v1/status", None), ("GET", "/v1/sessions", None)])
        self.assertTrue(self.connection.connected)
        self.assertFalse(self.connection.owns_host)
        self.assertIs(self.connection.external_text_only, True)
        self.assertIsNone(self.connection.browser_url)
        self.assertTrue(self.connection.bind("classroom-1"))
        self.assertEqual(self.connection.send("classroom-1", "Synthetic English."), "fixture-confirmed-receipt")
        self.assertEqual(self.server.calls[-2:], [
            ("POST", "/v1/bind", {"id": "classroom-1"}),
            ("POST", "/v1/send", {"id": "classroom-1", "text": "Synthetic English.", "style": "balanced"}),
        ])
        self.connection.close(stop_owned=True)
        self.assertFalse(self.connection.connected)

    def test_send_style_is_separate_and_restricted_to_three_ids(self):
        self.connection.connect()
        self.connection.bind("classroom-1")
        for style in ("rapid", "balanced", "explain"):
            with self.subTest(style=style):
                self.assertEqual(self.connection.send("classroom-1", "Synthetic English.", style=style),
                                 "fixture-confirmed-receipt")
                self.assertEqual(self.server.calls[-1], ("POST", "/v1/send", {
                    "id": "classroom-1", "text": "Synthetic English.", "style": style,
                }))
        prior = list(self.server.calls)
        for style in (None, [], {}, "bilingual", "review", "rapid\nExtra instruction", "constructor"):
            with self.subTest(style=style), self.assertRaisesRegex(HarnessError, "未知的陪读风格"):
                self.connection.send("classroom-1", "Synthetic English.", style=style)
        self.assertEqual(self.server.calls, prior)

    def test_legacy_bridge_requires_explicit_upgrade_before_reading_chat_list(self):
        # The 0.1.0 status had no version field. Neither connecting nor an
        # automatic reconnect may alter the installed bridge or send a prompt.
        for version in (None, *(v for v in desktop._LEGACY_RELEASE_SHA256
                               if v != desktop._TEXT_ONLY_PLUGIN_VERSION)):
            with self.subTest(version=version):
                self.server.calls.clear()
                self.server.plugin_version = version
                with patch.object(desktop, "_install_bundle") as install:
                    with self.assertRaisesRegex(HarnessError, "首次准备.*更新"):
                        self.connection.connect()
                    install.assert_not_called()
                self.assertEqual(self.server.calls, [("GET", "/v1/status", None)])
                self.assertFalse(self.connection.connected)

    def test_previous_bridge_still_allows_regular_text_but_disables_checkpoints(self):
        self.server.plugin_version = desktop._TEXT_ONLY_PLUGIN_VERSION
        self.assertFalse(self.connection.supports_checkpoints)
        self.connection.connect()
        self.assertFalse(self.connection.supports_checkpoints)
        self.connection.bind("classroom-1")
        self.assertEqual(self.connection.send("classroom-1", "Synthetic English."), "fixture-confirmed-receipt")
        with self.assertRaisesRegex(HarnessError, "首次准备.*更新"):
            self.connection.send_checkpoint("classroom-1", "", "note1", 0, 600, "Class material.")
        self.assertFalse(any(call[1] == "/v1/checkpoint/send" for call in self.server.calls))

    def test_checkpoint_send_and_exact_result_payload(self):
        self.connection.connect()
        self.assertTrue(self.connection.supports_checkpoints)
        self.connection.bind("classroom-1")
        receipt = self.connection.send_checkpoint(
            "classroom-1", "", "note-1", 0, 600, "Class material.", style="rapid")
        self.assertEqual(receipt, "fixture-checkpoint-receipt")
        self.assertEqual(self.server.calls[-1], ("POST", "/v1/checkpoint/send", {
            "id": "classroom-1", "text": "", "checkpointId": "note-1", "start": 0, "end": 600,
            "checkpointText": "Class material.", "style": "rapid", "kind": "stage",
        }))
        self.server.checkpoint_status = {"status": "complete", "text": "中文总结"}
        self.assertEqual(self.connection.read_checkpoint(
            "classroom-1", receipt, "note-1", threading.Event()), "中文总结")
        self.assertEqual(self.server.calls[-1], ("POST", "/v1/checkpoint/result", {
            "id": "classroom-1", "receipt": receipt, "checkpointId": "note-1",
        }))
        result = self.connection.send_checkpoint(
            "classroom-1", "", "final-1", 0, 1200, "Collected source and notes.", kind="final")
        self.assertEqual(result, receipt)
        self.assertEqual(self.server.calls[-1][2]["kind"], "final")

    def test_checkpoint_read_wait_is_cancellable_and_does_not_resend(self):
        self.connection.connect()
        self.connection.bind("classroom-1")
        receipt = self.connection.send_checkpoint(
            "classroom-1", "A fragment", "note-1", 0, 600, "Class material.")
        stop = threading.Event()
        stop.set()
        with self.assertRaisesRegex(HarnessError, "已停止"):
            self.connection.read_checkpoint("classroom-1", receipt, "note-1", stop)
        with self.assertRaisesRegex(HarnessError, "超时"):
            self.connection.read_checkpoint("classroom-1", receipt, "note-1", threading.Event(), timeout=0.05)
        self.assertEqual(len([call for call in self.server.calls if call[1] == "/v1/checkpoint/send"]), 1)

    def test_checkpoint_rejects_invalid_ids_and_unconfirmed_result(self):
        self.connection.connect()
        self.connection.bind("classroom-1")
        for args in [("note id", 0, 600), ("note1", -1, 600), ("note1", 600, 600)]:
            with self.assertRaises(HarnessError):
                self.connection.send_checkpoint("classroom-1", "", *args, "Class material.")
        receipt = self.connection.send_checkpoint("classroom-1", "", "note-1", 0, 600, "Class material.")
        self.server.checkpoint_status = {"status": "complete", "text": "note", "history": "private"}
        with self.assertRaisesRegex(HarnessError, "格式无效"):
            self.connection.read_checkpoint("classroom-1", receipt, "note-1", threading.Event())

    def test_unknown_bridge_version_preserved_and_diagnostic_redacted(self):
        self.server.plugin_version = "untrusted-version-text"
        with self.assertRaisesRegex(HarnessError, "不会自动覆盖") as error:
            self.connection.connect()
        self.assertNotIn(self.server.plugin_version, str(error.exception))
        self.assertFalse(self.connection.connected)
        self.assertEqual(self.server.calls, [("GET", "/v1/status", None)])

    def test_never_sends_to_unknown_unbound_or_switched_target(self):
        with self.assertRaises(HarnessError):
            self.connection.send("classroom-1", "Example")
        self.connection.connect()
        with self.assertRaises(HarnessError):
            self.connection.send("classroom-1", "Example")
        with self.assertRaises(HarnessError):
            self.connection.bind("not-listed")
        self.connection.bind("classroom-1")
        with self.assertRaises(HarnessError):
            self.connection.send("classroom-2", "Example")
        with self.assertRaises(HarnessError):
            self.connection.send("classroom-1", " ")
        with self.assertRaises(HarnessError):
            self.connection.send("classroom-1", "a" * (desktop._MAX_REQUEST + 1))
        self.assertFalse(any(call[1] == "/v1/send" for call in self.server.calls))

    def test_reconnect_and_removal_clear_binding(self):
        self.connection.connect()
        self.connection.bind("classroom-1")
        self.connection.connect()
        with self.assertRaises(HarnessError):
            self.connection.send("classroom-1", "Example")
        self.connection.bind("classroom-1")
        self.server.items = [TARGETS[1]]
        self.assertEqual(self.connection.list_targets(), [("classroom-2", "土壤课")])
        with self.assertRaises(HarnessError):
            self.connection.send("classroom-1", "Example")
        self.assertFalse(any(call[1] == "/v1/send" for call in self.server.calls))

    def test_restarted_descriptor_prevents_send_with_old_authorization(self):
        self.connection.connect()
        self.connection.bind("classroom-1")
        self.write_descriptor(pid=9877, token="b"*64)
        with self.assertRaisesRegex(HarnessError, "重启"):
            self.connection.send("classroom-1", "Example")
        self.assertFalse(self.connection.connected)
        self.assertFalse(any(call[1] == "/v1/send" for call in self.server.calls))

    def test_wrong_token_or_invalid_protocol_not_leaked(self):
        self.write_descriptor(token="b" * 64)
        with self.assertRaises(HarnessError) as error:
            self.connection.connect()
        self.assertNotIn("b"*64, str(error.exception))
        self.assertFalse(self.connection.connected)
        self.write_descriptor(protocol=2)
        with self.assertRaisesRegex(HarnessError, "不兼容"):
            self.connection.connect()
        self.assertEqual(self.server.calls, [])

    def test_missing_malformed_descriptor_before_network(self):
        for value in ({ "port": True}, {"pid": 0}, {"token": "wrong"}, {"protocol": True}, {"url": "http://example.org"}):
            with self.subTest(value=value):
                self.write_descriptor(**value)
                with self.assertRaises(HarnessError):
                    self.connection.connect()
        desktop._discovery_path().unlink()
        with self.assertRaises(HarnessError):
            self.connection.connect()
        self.assertEqual(self.server.calls, [])

    def test_redirect_and_large_response_rejected(self):
        self.server.redirect = True
        with self.assertRaisesRegex(HarnessError, "跳转"):
            self.connection.connect()
        self.assertFalse(self.connection.connected)
        self.assertEqual(len(self.server.calls), 1)
        self.server.redirect = False
        self.server.large_response = True
        with self.assertRaises(HarnessError):
            self.connection.connect()
        self.assertFalse(self.connection.connected)

    def test_unconfirmed_send_not_retried_and_requires_explicit_rebind(self):
        self.connection.connect()
        self.connection.bind("classroom-1")
        self.server.bad_receipt = True
        with self.assertRaisesRegex(HarnessError, "不会自动重发") as error:
            self.connection.send("classroom-1", "sensitive synthetic text")
        self.assertNotIn("sensitive synthetic text", str(error.exception))
        with self.assertRaises(HarnessError):
            self.connection.send("classroom-1", "sensitive synthetic text")
        self.assertEqual(len([call for call in self.server.calls if call[1] == "/v1/send"]), 1)

    def test_auth_rejection_on_send_never_retries(self):
        self.connection.connect()
        self.connection.bind("classroom-1")
        self.server.reject = True
        with self.assertRaisesRegex(HarnessError, "不会自动重发") as error:
            self.connection.send("classroom-1", "example")
        self.assertNotIn("secret message", str(error.exception))
        self.assertEqual(len([call for call in self.server.calls if call[1] == "/v1/send"]), 1)

    def test_duplicate_or_bad_targets_not_accepted(self):
        self.server.items.append(dict(TARGETS[0]))
        with self.assertRaises(HarnessError):
            self.connection.connect()
        self.assertFalse(self.connection.connected)


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.install = self.root / "Programs" / "DeepSeek Harness"
        self.exe = self.install / "DeepSeek Harness.exe"
        self.cli = self.install / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
        self.cli.parent.mkdir(parents=True)
        self.cli.touch()
        self.exe.touch()
        self.environment = patch.dict("os.environ", {
            "LOCALAPPDATA": str(self.root),
            "ProgramFiles": "",
            "ProgramFiles(x86)": "",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

        environment_guard = patch.object(desktop, "_home_environment_changed", return_value=False)
        environment_guard.start()
        self.addCleanup(environment_guard.stop)

    def _archive(self, *, name=desktop._PLUGIN_NAME, version=desktop._PLUGIN_VERSION, extra=None):
        path = self.root / "App path with spaces" / "lessonscribe-harness-bridge.tgz"
        path.parent.mkdir(exist_ok=True)
        manifest = {"name": name, "version": version, "main": "./index.js",
                    "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
                    "engines": {"dsh": desktop._SUPPORTED_DSH}}
        if extra:
            manifest.update(extra)
        with tarfile.open(path, "w:gz") as archive:
            members = {"package.json": json.dumps(manifest).encode(), "index.js": b"// fixture",
                       "discovery.js": b"// fixture", "cordis.patch.yml": b"# fixture", "README.md": b"fixture"}
            for name, payload in members.items():
                entry = tarfile.TarInfo("package/" + name)
                entry.size = len(payload)
                archive.addfile(entry, io.BytesIO(payload))
        return path

    def test_known_official_executable_and_bundled_cli_discovered(self):
        with patch.object(desktop, "_desktop_process_running", return_value=False):
            status = desktop.discover()
        self.assertTrue(status.installed)
        self.assertEqual(status.executable, str(self.exe))
        self.assertEqual(status.cli, str(self.cli))
        self.assertFalse(status.bridge_present)
        self.assertFalse(status.desktop_running)

    def test_no_install_while_desktop_running_or_status_unknown(self):
        conn = desktop.DesktopConnection()
        for running in (True, None):
            with patch.object(desktop, "_desktop_process_running", return_value=running), patch.object(
                desktop, "_install_bundle"
            ) as install, patch.object(desktop, "_start_desktop") as start:
                with self.assertRaisesRegex(HarnessError, "退出"):
                    conn.install_and_start()
                install.assert_not_called()
                start.assert_not_called()

    def test_changed_system_dsh_home_prevents_install(self):
        conn = desktop.DesktopConnection()
        with patch.object(desktop, "_desktop_process_running", return_value=False), patch.object(
            desktop, "_home_environment_changed", return_value=True
        ), patch.object(desktop, "_install_bundle") as install:
            with self.assertRaisesRegex(HarnessError, "目录"):
                conn.install_and_start()
            install.assert_not_called()

    def test_install_uses_persistent_validated_package_and_launches_desktop(self):
        source = self._archive()
        conn = desktop.DesktopConnection()
        expected = [("classroom-1", "Example")]
        with patch.object(desktop, "_desktop_process_running", return_value=False), patch.object(
            desktop, "_plugin_path", return_value=source
        ), patch.object(desktop, "_plugin_install_state", side_effect=[None, desktop._InstalledPlugin(desktop._PLUGIN_VERSION)]) as listed, patch.object(
            desktop, "_install_bundle", return_value="installed"
        ) as install, patch.object(desktop, "_start_desktop") as start, patch.object(
            conn, "_connect", return_value=expected
        ):
            self.assertEqual(conn.install_and_start(), expected)
            self.assertEqual(len(listed.call_args_list), 2)
            self.assertTrue(all(call.args == (str(self.cli),) for call in listed.call_args_list))
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            staged = self.root / "LessonScribeCommercial" / "plugins" / (
                f"{desktop._PLUGIN_NAME}-{desktop._PLUGIN_VERSION}-{digest}.tgz"
            )
            self.assertTrue(staged.is_file())
            self.assertEqual(staged.read_bytes(), source.read_bytes())
            install.assert_called_once_with(str(self.cli), staged)
            start.assert_called_once_with(str(self.exe))

    def test_shipped_bundle_passes_version_and_content_validation(self):
        # Validate the actual packaged release, not merely a synthetic npm
        # fixture. Staging is confined to the test's temporary LOCALAPPDATA.
        source_path = Path(__file__).resolve().parents[1] / "extensions" / "harness-desktop" / "lessonscribe-harness-bridge.tgz"
        if not source_path.is_file():
            self.skipTest("optional bridge bundle not built; run build_bridge_bundle.py")
        source = desktop._plugin_path()
        data = source.read_bytes()
        staged = desktop._stage_plugin(source)
        self.assertEqual(staged.parent, self.root / "LessonScribeCommercial" / "plugins")
        self.assertEqual(staged.read_bytes(), data)
        self.assertEqual(staged.name, f"{desktop._PLUGIN_NAME}-{desktop._PLUGIN_VERSION}-{hashlib.sha256(data).hexdigest()}.tgz")

    def test_existing_current_plugin_is_not_replaced(self):
        source = self._archive()
        conn = desktop.DesktopConnection()
        with patch.object(desktop, "_desktop_process_running", return_value=False), patch.object(
            desktop, "_plugin_path", return_value=source
        ), patch.object(desktop, "_plugin_install_state", return_value=desktop._InstalledPlugin(desktop._PLUGIN_VERSION)), patch.object(
            desktop, "_install_bundle"
        ) as install, patch.object(desktop, "_start_desktop") as start, patch.object(
            conn, "_connect", return_value=[]
        ):
            self.assertEqual(conn.install_and_start(), [])
            install.assert_not_called()
            start.assert_called_once_with(str(self.exe))

    def test_explicit_prepare_upgrades_verified_legacy_copy(self):
        source = self._archive()
        current = desktop._InstalledPlugin(desktop._PLUGIN_VERSION)
        for version in tuple(desktop._LEGACY_RELEASE_SHA256):
            conn = desktop.DesktopConnection()
            legacy = desktop._InstalledPlugin(version, own_legacy=True)
            with self.subTest(version=version), patch.object(desktop, "_desktop_process_running", return_value=False), patch.object(
                desktop, "_plugin_path", return_value=source
            ), patch.object(desktop, "_plugin_install_state", side_effect=[legacy, current]), patch.object(
                desktop, "_install_bundle", return_value="installed"
            ) as install, patch.object(desktop, "_start_desktop") as start, patch.object(
                conn, "_connect", return_value=[]
            ):
                self.assertEqual(conn.install_and_start(), [])
                install.assert_called_once()
                self.assertEqual(install.call_args.args[0], str(self.cli))
                self.assertTrue(install.call_args.args[1].is_file())
                start.assert_called_once_with(str(self.exe))

    def test_unknown_version_or_unverified_legacy_is_not_replaced(self):
        source = self._archive()
        conn = desktop.DesktopConnection()
        for version in (*desktop._LEGACY_RELEASE_SHA256, "3.0.0", "unknown"):
            with self.subTest(version=version), patch.object(desktop, "_desktop_process_running", return_value=False), patch.object(
                desktop, "_plugin_path", return_value=source
            ), patch.object(desktop, "_plugin_install_state", return_value=desktop._InstalledPlugin(version)), patch.object(
                desktop, "_install_bundle"
            ) as install, patch.object(desktop, "_start_desktop") as start:
                with self.assertRaisesRegex(HarnessError, "不会自动覆盖"):
                    conn.install_and_start()
                install.assert_not_called()
                start.assert_not_called()

    def test_no_success_when_official_add_leaves_legacy_installed(self):
        conn = desktop.DesktopConnection()
        source = self._archive()
        legacy = desktop._InstalledPlugin("0.1.1", own_legacy=True)
        with patch.object(desktop, "_desktop_process_running", return_value=False), patch.object(
            desktop, "_plugin_path", return_value=source
        ), patch.object(desktop, "_plugin_install_state", return_value=legacy), patch.object(
            desktop, "_install_bundle", return_value="already-installed"
        ), patch.object(desktop, "_start_desktop") as start:
            with self.assertRaisesRegex(HarnessError, "未确认.*新版"):
                conn.install_and_start()
            start.assert_not_called()

    def test_already_installed_not_enabled_instructions(self):
        source = self._archive()
        conn = desktop.DesktopConnection()
        with patch.object(desktop, "_desktop_process_running", return_value=False), patch.object(
            desktop, "_plugin_path", return_value=source
        ), patch.object(desktop, "_plugin_install_state", return_value=desktop._InstalledPlugin(desktop._PLUGIN_VERSION)), patch.object(
            desktop, "_start_desktop"
        ), patch.object(desktop, "_READY_TIMEOUT", 0):
            with self.assertRaisesRegex(HarnessError, "启用"):
                conn.install_and_start()

    def test_invalid_archive_or_lifecycle_scripts_rejected(self):
        for kwargs in ({"name":"unexpected"}, {"version":"1.0.0"}, {"extra":{"scripts":{"install":"ignored"}}}):
            with self.subTest(kwargs=kwargs):
                source = self._archive(**kwargs)
                with self.assertRaises(HarnessError):
                    desktop._stage_plugin(source)

    def test_official_filtered_cli_list_identifies_existing_without_exposing_paths(self):
        def completed(value):
            return subprocess.CompletedProcess([], 0, json.dumps(value).encode(), b"")
        with patch.object(desktop, "_run_cli", return_value=completed([
            {"path": "synthetic private directory", "dependencies": {desktop._PLUGIN_NAME: {"version": "old-version"}}}
        ])):
            self.assertEqual(desktop._plugin_install_state(str(self.cli)), desktop._InstalledPlugin("old-version"))
        with patch.object(desktop, "_run_cli", return_value=completed([])):
            self.assertIsNone(desktop._plugin_install_state(str(self.cli)))
        with patch.object(desktop, "_run_cli", return_value=subprocess.CompletedProcess([], 0, b"bad data", b"")):
            with self.assertRaisesRegex(HarnessError, "停止安装"):
                desktop._plugin_install_state(str(self.cli))

    def test_legacy_install_provenance_requires_exact_managed_archive_and_digest(self):
        profile = self.root / "synthetic-profile"
        profile.mkdir()
        staging = desktop._discovery_path().parent / "plugins"
        staging.mkdir(parents=True)
        def listing(value):
            result = [{"path": str(profile), "dependencies": {desktop._PLUGIN_NAME: value}}]
            return subprocess.CompletedProcess([], 0, json.dumps(result).encode(), b"")
        for version in tuple(desktop._LEGACY_RELEASE_SHA256):
            source = self._archive(version=version)
            data = source.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            archive = staging / f"{desktop._PLUGIN_NAME}-{version}-{digest}.tgz"
            archive.write_bytes(data)
            entry = {"from": desktop._PLUGIN_NAME, "version": version,
                     "resolved": "file:" + __import__("os").path.relpath(archive, profile).replace("\\", "/")}
            with self.subTest(version=version), patch.dict(desktop._LEGACY_RELEASE_SHA256, {version: digest}):
                with patch.object(desktop, "_run_cli", return_value=listing(entry)):
                    self.assertEqual(desktop._plugin_install_state(str(self.cli)), desktop._InstalledPlugin(version, True))
                for invalid in ({**entry, "resolved": "https://unknown.invalid/plugin.tgz"},
                                {**entry, "from": "other-name"}, {**entry, "resolved": f"file:{source}"}):
                    with patch.object(desktop, "_run_cli", return_value=listing(invalid)):
                        self.assertEqual(desktop._plugin_install_state(str(self.cli)), desktop._InstalledPlugin(version, False))
                archive.write_bytes(b"changed")
                with patch.object(desktop, "_run_cli", return_value=listing(entry)):
                    self.assertEqual(desktop._plugin_install_state(str(self.cli)), desktop._InstalledPlugin(version, False))

    def test_install_version_error_is_normalized_without_hidden_override(self):
        result = subprocess.CompletedProcess([], 1, b"incompatible-version private-path", b"")
        with patch.object(desktop, "_run_cli", return_value=result):
            with self.assertRaisesRegex(HarnessError, "不兼容") as error:
                desktop._install_bundle(str(self.cli), self._archive())
            self.assertNotIn("private-path", str(error.exception))

    def test_bundled_cli_uses_fixed_command_and_env_for_spaces(self):
        source = self._archive()
        cmd = self.root / "Windows" / "System32" / "cmd.exe"
        cmd.parent.mkdir(parents=True)
        cmd.touch()
        with patch.dict("os.environ", {"SystemRoot": str(cmd.parent.parent)}), patch.object(
            desktop.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"", b"")
        ) as run:
            self.assertEqual(desktop._install_bundle(str(self.cli), source), "installed")
        args, kwargs = run.call_args
        self.assertIn('plugin --profile desktop add "%LESSONSCRIBE_DSH_PACKAGE%"', args[0])
        self.assertNotIn(str(source), args[0])
        self.assertEqual(kwargs["env"]["LESSONSCRIBE_DSH_CLI"], str(self.cli.resolve()))
        self.assertEqual(kwargs["env"]["LESSONSCRIBE_DSH_PACKAGE"], str(source.resolve()))

    @unittest.skipUnless(__import__("os").name == "nt", "Windows command-line quoting")
    def test_real_windows_launcher_preserves_synthetic_spaced_arguments(self):
        # A harmless synthetic .cmd prints its argument vector; never executes DSH.
        self.cli.write_bytes(b'@echo off\r\nsetlocal DisableDelayedExpansion\r\necho ARG1=%~1\r\necho ARG2=%~2\r\necho ARG3=%~3\r\necho ARG4=%~4\r\necho ARG5=%~5\r\n')
        source = self._archive()
        result = desktop._run_cli(str(self.cli), package=source)
        self.assertEqual(result.returncode, 0)
        output = result.stdout.decode("utf-8", errors="replace")
        self.assertIn("ARG1=plugin", output)
        self.assertIn("ARG2=--profile", output)
        self.assertIn("ARG3=desktop", output)
        self.assertIn("ARG4=add", output)
        self.assertIn("ARG5=" + str(source.resolve()), output)


if __name__ == "__main__":
    unittest.main()

