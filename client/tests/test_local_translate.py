import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from lesson_scribe import local_translate as lt


class LocalTranslateTest(unittest.TestCase):
    def tearDown(self):
        lt.close()

    def test_detection_distinguishes_installed_from_enabled(self):
        with tempfile.TemporaryDirectory() as d, patch.object(lt, "discover", return_value="msedge.exe"), patch.object(lt, "_profile", return_value=Path(d)):
            with patch.object(lt._OwnedEdgeProcess, "launch") as launch:
                self.assertEqual(lt.availability(), lt.STATUS_DOWNLOADABLE)
                self.assertFalse(lt.is_ready())
                launch.assert_not_called()
            model = Path(d) / "EdgeTranslateKitLanguagePack" / "en-zh" / "model"
            model.mkdir(parents=True)
            (model / "manifest.json").write_text("{}")
            with patch.object(lt._OwnedEdgeProcess, "launch") as launch:
                self.assertEqual(lt.availability(), lt.STATUS_NEEDS_ENABLE)
                self.assertFalse(lt.is_ready())
                launch.assert_not_called()

    def test_explicit_preparation_and_reused_worker(self):
        with tempfile.TemporaryDirectory() as d, patch.object(lt, "discover", return_value="msedge.exe"), patch.object(lt, "_profile", return_value=Path(d)), patch.object(lt, "_Worker") as worker_type:
            worker = worker_type.return_value
            worker.ready.return_value = True
            worker.wait_ready.return_value = "available"
            self.assertEqual(lt.prepare(timeout=45), lt.STATUS_AVAILABLE)
            worker.wait_ready.assert_called_once_with(45)
            self.assertTrue(lt.is_ready())
            self.assertEqual(lt.availability(), lt.STATUS_AVAILABLE)
            self.assertEqual(lt.prepare(), lt.STATUS_AVAILABLE)
            worker_type.assert_called_once()
            worker.translate.side_effect = ["大家好。", "第一节课。"]
            self.assertEqual(lt.translate("Hello, everyone."), "大家好。")
            self.assertEqual(lt.translate("The first lesson."), "第一节课。")
            self.assertEqual(worker.translate.call_count, 2)
            lt.close()
            worker.close.assert_called_once()
            self.assertFalse(lt.is_ready())

    def test_no_edge_has_clear_diagnostic(self):
        with patch.object(lt, "discover", return_value=None):
            self.assertIn("Microsoft Edge", lt.availability())
            self.assertFalse(lt.is_ready())
            with self.assertRaisesRegex(lt.LocalTranslationError, "Microsoft Edge"):
                lt.translate("Hello")

    def test_translation_requires_live_session_and_no_fallback(self):
        with patch.object(lt, "discover", return_value="msedge.exe"), patch.object(lt._OwnedEdgeProcess, "launch") as launch:
            self.assertFalse(lt.is_ready())
            self.assertEqual(lt.translate("   "), "")
            with self.assertRaisesRegex(lt.LocalTranslationError, "未启用"):
                lt.translate("Hello")
            with self.assertRaises(lt.LocalTranslationError):
                lt.translate("a" * (lt._MAX_TEXT_BYTES + 1))
            launch.assert_not_called()

    def test_real_loopback_worker_handles_multiple_private_jobs(self):
        opener = build_opener(ProxyHandler({}))
        with tempfile.TemporaryDirectory() as d, patch.object(lt._OwnedEdgeProcess, "launch") as launch:
            process = launch.return_value
            process.poll.return_value = None
            worker = lt._Worker("msedge.exe", Path(d))
            worker.start()
            self.addCleanup(worker.close)
            url = worker.url
            page = opener.open(url, timeout=5)
            self.assertEqual(page.headers["Cache-Control"], "no-store")
            self.assertIn("connect-src 'self'", page.headers["Content-Security-Policy"])
            self.assertNotIn(b"private classroom text", page.read())
            def post(path, value):
                req = Request(url + path, data=json.dumps(value).encode(), headers={"Content-Type": "application/json"})
                with opener.open(req, timeout=5) as r:
                    self.assertEqual(r.status, 200)
            post("ready", {"status": "available"})
            self.assertTrue(worker.ready())
            for i in range(2):
                source = f"private classroom text {i}"
                result = []
                thread = threading.Thread(target=lambda: result.append(worker.translate(source, 10)))
                thread.start()
                bad = Request(url + "task", headers={"Origin": "https://example.com"})
                with self.assertRaises(HTTPError) as error:
                    opener.open(bad, timeout=5)
                self.assertEqual(error.exception.code, 404)
                with opener.open(url + "task", timeout=5) as r:
                    task = json.load(r)
                self.assertEqual(task["text"], source)
                post("result", {"id": task["id"], "status": "translated", "text": "示例" + str(i)})
                thread.join(timeout=3)
                self.assertEqual(result, ["示例" + str(i)])
            launch.assert_called_once()
            worker.close()
            self.assertFalse(worker.ready())
            process.close.assert_called_once()

    def test_offline_arguments_for_downloaded_pack(self):
        args = lt._browser_arguments("edge", Path("profile"), "http://127.0.0.1:1234/token/", True)
        self.assertIn("--proxy-server=http://127.0.0.1:9", args)
        self.assertIn("--disable-quic", args)
        self.assertTrue(any("MAP * ~NOTFOUND" in arg for arg in args))
        self.assertFalse(any("remote-debugging" in arg for arg in args))

    def test_cancelled_ticket_cannot_launch_a_late_background_request(self):
        ticket = lt.reserve_prepare()
        self.assertTrue(lt.cancel_prepare(ticket))
        with patch.object(lt, "discover") as discover, patch.object(lt._OwnedEdgeProcess, "launch") as launch:
            with self.assertRaisesRegex(lt.LocalTranslationError, "取消"):
                lt.prepare(ticket=ticket)
            discover.assert_not_called()
            launch.assert_not_called()

    def test_cancel_preserves_existing_enabled_session(self):
        existing = Mock()
        existing.ready.return_value = True
        with lt._STATE_LOCK:
            lt._WORKER = existing
        ticket = lt.reserve_prepare()
        self.assertTrue(lt.cancel_prepare(ticket))
        self.assertTrue(lt.is_ready())
        existing.close.assert_not_called()

    def test_cancel_while_discovering_cannot_move_a_new_worker_into_global_state(self):
        entered, proceed = threading.Event(), threading.Event()
        ticket = lt.reserve_prepare()
        errors = []
        def discover():
            entered.set()
            proceed.wait(2)
            return "msedge.exe"
        def action():
            try:
                lt.prepare(ticket=ticket)
            except lt.LocalTranslationError as error:
                errors.append(str(error))
        with tempfile.TemporaryDirectory() as d, patch.object(lt, "discover", side_effect=discover), patch.object(lt, "_profile", return_value=Path(d)), patch.object(lt, "_Worker") as worker_type:
            thread = threading.Thread(target=action)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(lt.cancel_prepare(ticket))
            finally:
                proceed.set()
                thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
            self.assertIn("取消", errors[0])
            self.assertIsNone(lt._WORKER)
            worker_type.return_value.start.assert_not_called()

    def test_prepare_timeout_closes_owned_worker_and_forgets_it(self):
        with tempfile.TemporaryDirectory() as d, patch.object(lt, "discover", return_value="msedge.exe"), patch.object(lt, "_profile", return_value=Path(d)), patch.object(lt, "_Worker") as worker_type:
            worker = worker_type.return_value
            worker.wait_ready.return_value = None
            worker.ready.return_value = False
            with self.assertRaisesRegex(lt.LocalTranslationError, "超时"):
                lt.prepare(timeout=0)
            worker.close.assert_called_once()
            self.assertIsNone(lt._WORKER)

    def test_cancel_during_live_preparation_stops_server_and_owned_process(self):
        ticket = lt.reserve_prepare()
        launched = threading.Event()
        process = Mock()
        process.poll.return_value = None
        errors = []
        def launch(_):
            launched.set()
            return process
        def action():
            try:
                lt.prepare(timeout=30, ticket=ticket)
            except lt.LocalTranslationError as error:
                errors.append(str(error))
        with tempfile.TemporaryDirectory() as d, patch.object(lt, "discover", return_value="msedge.exe"), patch.object(lt, "_profile", return_value=Path(d)), patch.object(lt._OwnedEdgeProcess, "launch", side_effect=launch):
            thread = threading.Thread(target=action)
            thread.start()
            self.assertTrue(launched.wait(3))
            worker = lt._WORKER
            self.assertIsNotNone(worker)
            self.assertTrue(lt.cancel_prepare(ticket))
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
            self.assertIn("取消", errors[0])
            self.assertIsNone(lt._WORKER)
            self.assertFalse(worker.server_thread.is_alive())
            process.close.assert_called_once()

    def test_shutdown_invalidates_tickets_and_prevents_new_launches(self):
        with patch.object(lt, "_SHUTTING_DOWN", False):
            ticket = lt.reserve_prepare()
            lt.shutdown()
            with patch.object(lt._OwnedEdgeProcess, "launch") as launch:
                with self.assertRaisesRegex(lt.LocalTranslationError, "取消"):
                    lt.prepare(ticket=ticket)
                with self.assertRaisesRegex(lt.LocalTranslationError, "关闭"):
                    lt.reserve_prepare()
                launch.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows private job process")
    def test_failed_job_assignment_terminates_suspended_child_without_resume(self):
        import _winapi
        kernel = Mock()
        kernel.AssignProcessToJobObject.return_value = False
        with patch.object(lt, "_make_job", return_value=(kernel, 100)), patch.object(_winapi, "CreateProcess", return_value=(200, 300, 400, 500)) as create, patch.object(_winapi, "TerminateProcess") as terminate, patch.object(_winapi, "CloseHandle") as close_handle:
            with self.assertRaises(OSError):
                lt._OwnedEdgeProcess.launch(["msedge.exe", "--user-data-dir=isolated"])
            self.assertTrue(create.call_args.args[5] & 4)  # CREATE_SUSPENDED
            kernel.AssignProcessToJobObject.assert_called_once_with(100, 200)
            kernel.ResumeThread.assert_not_called()
            terminate.assert_called_once_with(200, 1)
            close_handle.assert_any_call(300)
            close_handle.assert_any_call(200)
            kernel.CloseHandle.assert_called_once_with(100)

    @unittest.skipUnless(os.name == "nt", "Windows private job process")
    def test_job_closes_even_when_main_process_already_exited(self):
        import _winapi
        kernel = Mock()
        owned = lt._OwnedEdgeProcess(kernel, 100, 200, 400)
        with patch.object(_winapi, "WaitForSingleObject", return_value=_winapi.WAIT_OBJECT_0), patch.object(_winapi, "GetExitCodeProcess", return_value=0), patch.object(_winapi, "CloseHandle") as close_handle, patch.object(lt, "_request_window_close") as request_close:
            owned.close()
            owned.close()
            self.assertEqual(owned.poll(), 0)
            request_close.assert_not_called()
            kernel.CloseHandle.assert_called_once_with(100)
            close_handle.assert_called_once_with(200)


if __name__ == "__main__":
    unittest.main()
