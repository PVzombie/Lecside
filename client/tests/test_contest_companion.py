"""Offline regression coverage of contest companion consent, requests and storage."""
import json
from pathlib import Path
import queue
import tempfile
import threading
import time
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import UUID

import httpx

from lesson_scribe import companion, contest_companion
from lesson_scribe.cards import TranscriptCard
from lesson_scribe.engine import PublishedCards


def quota(companion_remaining, summary_remaining):
    return {"companion_remaining": companion_remaining, "summary_remaining": summary_remaining}


class ContestServiceTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.id_path = Path(self.temp.name) / "id"
        self.service_patch = patch.object(contest_companion, "SERVICE_BASE_URL", "https://example.invalid")
        self.service_patch.start()
        self.addCleanup(self.service_patch.stop)

    def client(self, handler):
        return contest_companion.ContestClient(identity_path=self.id_path, transport=httpx.MockTransport(handler))

    def test_unconfigured_service_does_not_emit_requests_or_create_identity(self):
        handler = Mock()
        for origin in ("", "http://example.invalid", "https://example.invalid/?token=x"):
            with patch.object(contest_companion, "SERVICE_BASE_URL", origin):
                with self.assertRaises(contest_companion.ContestCompanionError) as ctx:
                    self.client(handler).quota()
                self.assertEqual(ctx.exception.code, "service_disabled")
        self.assertFalse(self.id_path.exists())
        handler.assert_not_called()

    def test_identity_is_stable_random_and_payload_has_no_credentials(self):
        calls = []
        def handler(request):
            payload = json.loads(request.content)
            calls.append(payload)
            self.assertEqual(request.url.host, "example.invalid")
            self.assertNotIn("Authorization", request.headers)
            if request.url.path.endswith("/quota"):
                self.assertEqual(set(payload), {"client_id"})
                return httpx.Response(200, json={"ok": True, "quota": quota(20, 2)})
            self.assertEqual(request.url.path, "/v1/contest-ai")
            self.assertEqual(set(payload), {"client_id", "mode", "text"})
            self.assertEqual(payload["mode"], "explain")
            self.assertEqual(payload["text"], "A sample lesson.")
            return httpx.Response(200, json={"ok": True, "text": "翻译与讲解", "quota": quota(19, 2)})
        client = self.client(handler)
        self.assertEqual(client.quota(), (20, 2))
        reply = client.request("A sample lesson.", mode="explain")
        self.assertEqual(reply, contest_companion.ContestReply("翻译与讲解", (19, 2)))
        self.assertEqual(calls[0]["client_id"], calls[1]["client_id"])
        self.assertEqual(UUID(calls[0]["client_id"]).version, 4)
        self.assertEqual(client.quota(), (20, 2))
        self.assertEqual(calls[2]["client_id"], calls[0]["client_id"])

    def test_invalid_identity_does_not_rotate(self):
        self.id_path.write_text("broken", encoding="ascii")
        handler = Mock()
        with self.assertRaises(contest_companion.ContestCompanionError) as ctx:
            self.client(handler).quota()
        self.assertEqual(ctx.exception.code, "identity_unavailable")
        self.assertEqual(self.id_path.read_text(encoding="ascii"), "broken")
        handler.assert_not_called()

    def test_quota_and_timeout_do_not_retry_and_do_not_display_upstream_data(self):
        handler = Mock(return_value=httpx.Response(429, json={"ok": False, "error": "client_quota",
            "quota": quota(0, 1), "upstream_data": "NEVER DISPLAY ME"}))
        with self.assertRaises(contest_companion.ContestCompanionError) as ctx:
            self.client(handler).request("A test.", mode="rapid")
        self.assertEqual(ctx.exception.quota, (0, 1))
        self.assertNotIn("NEVER DISPLAY", str(ctx.exception))
        handler.assert_called_once()
        handler = Mock(side_effect=httpx.ReadTimeout("PRIVATE DATA"))
        with self.assertRaises(contest_companion.ContestCompanionError) as ctx:
            self.client(handler).request("A test.", mode="rapid")
        self.assertEqual(ctx.exception.code, "upstream_timeout")
        self.assertNotIn("PRIVATE DATA", str(ctx.exception))
        handler.assert_called_once()

    def test_invalid_response_and_payload_rejected(self):
        for invalid_quota in (quota(True, 1), quota(21, 1), quota(20, 3), quota(20, -1), None):
            with self.subTest(invalid_quota=invalid_quota):
                client = self.client(lambda _: httpx.Response(200, json={
                    "ok": True, "text": "Reply", "quota": invalid_quota}))
                with self.assertRaises(contest_companion.ContestCompanionError) as ctx:
                    client.request("A test.", mode="rapid")
                self.assertEqual(ctx.exception.code, "invalid_response")
        handler = Mock()
        client = self.client(handler)
        for mode, text in (("custom", "A test."), ("rapid", " "), ("rapid", "x" * 20001),
                           ("summary", "x" * 36001)):
            with self.subTest(mode=mode, length=len(text)):
                with self.assertRaises(contest_companion.ContestCompanionError):
                    client.request(text, mode=mode)
        handler.assert_not_called()

    def test_older_lower_limit_responses_remain_valid(self):
        client = self.client(lambda _: httpx.Response(200, json={"ok": True, "quota": quota(10, 1)}))
        self.assertEqual(client.quota(), (10, 1))

    def test_redirect_no_credentials_or_followup(self):
        handler = Mock(return_value=httpx.Response(302, headers={"Location": "https://example.invalid"}))
        with self.assertRaises(contest_companion.ContestCompanionError):
            self.client(handler).request("A test.", mode="balanced")
        handler.assert_called_once()


class ContestWorkerTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.events = queue.Queue()
        self.worker = companion.CompanionWorker(self.events)
        old_quota = contest_companion.cached_quota()
        contest_companion._remember(None)
        self.addCleanup(contest_companion._remember, old_quota)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.worker.cancel_pending)

    def await_results(self, count):
        results = []
        deadline = time.monotonic() + 5
        while len(results) < count and time.monotonic() < deadline:
            event, value = self.events.get(timeout=max(0.1, deadline - time.monotonic()))
            if event == "companion_result":
                results.append(value)
                self.worker.completed_one()
        self.assertEqual(len(results), count)
        return results

    def test_waits_for_stable_card_and_writes_actual_reply(self):
        operation = Mock(return_value=contest_companion.ContestReply("实际中文回复", (9, 1)))
        route = companion.Route("contest", operation, style="explain")
        self.worker.new_session(self.path, route)
        card = TranscriptCard(0, 0, 30, "Draft")
        self.worker.offer(PublishedCards([card], 29))
        self.assertEqual(self.worker.pending, 0)
        final = TranscriptCard(0, 0, 30, "Settled sentence.")
        self.worker.offer(PublishedCards([final], 30))
        result = self.await_results(1)[0]
        self.assertTrue(result["translated"])
        self.assertEqual(result["quota"], (9, 1))
        operation.assert_called_once_with("[00:00:00 — 00:00:30]\nSettled sentence.", mode="explain")
        records = companion.read_translations(self.path)
        self.assertEqual(records[0]["translation"], "实际中文回复")
        self.assertEqual(records[0]["mode"], "contest")
        self.assertEqual(records[0]["style"], "explain")
        # No second automatic spend when original recognition is revised.
        self.worker.offer(PublishedCards([TranscriptCard(0, 0, 30, "Corrected.")], 31))
        self.assertEqual(self.worker.pending, 0)
        self.assertEqual(companion.read_translations(self.path), {})
        operation.assert_called_once()

    def test_pacing_caps_enqueue_and_summary_is_independent(self):
        contest_companion._remember((2, 2))
        responses = iter([
            contest_companion.ContestReply("第一段回复", (1, 2)),
            contest_companion.ContestReply("第二段回复", (0, 2)),
            contest_companion.ContestReply("课堂总结回复", (0, 1)),
            contest_companion.ContestReply("第二次课堂总结回复", (0, 0)),
        ])
        def reply(text, *, mode):
            value = next(responses)
            contest_companion._remember(value.quota)
            return value
        operation = Mock(side_effect=reply)
        route = companion.Route("contest", operation, style="balanced")
        self.worker.new_session(self.path, route)
        cards = [TranscriptCard(i, i * 30, (i + 1) * 30, f"Segment {i}.") for i in range(30)]
        self.worker.offer(PublishedCards(cards, 900))
        self.assertEqual(self.worker.pending, 2)
        self.assertTrue(all(result["translated"] for result in self.await_results(2)))
        self.worker.offer(PublishedCards(cards, 900))
        self.assertEqual(self.worker.pending, 0)
        self.assertEqual(operation.call_count, 2)
        self.assertFalse((self.path / "classroom_summary.txt").exists())
        self.assertTrue(self.worker.request_summary(self.path, route, cards))
        result = self.await_results(1)[0]
        self.assertTrue(result["summary_saved"])
        self.assertEqual(result["quota"], (0, 1))
        self.assertEqual(operation.call_args.kwargs, {"mode": "summary"})
        self.assertIn("Segment 29.", operation.call_args.args[0])
        self.assertEqual((self.path / "classroom_summary.txt").read_text(encoding="utf-8"), "课堂总结回复\n")
        self.assertTrue(self.worker.request_summary(self.path, route, cards))
        result = self.await_results(1)[0]
        self.assertTrue(result["summary_saved"])
        self.assertEqual(result["quota"], (0, 0))
        self.assertEqual((self.path / "classroom_summary.txt").read_text(encoding="utf-8"), "第二次课堂总结回复\n")
        with self.assertRaises(contest_companion.ContestCompanionError):
            self.worker.request_summary(self.path, route, cards)

    def test_model_failure_halts_remaining_requests_but_leaves_english(self):
        operation = Mock(side_effect=contest_companion.ContestCompanionError("upstream_timeout"))
        self.worker.new_session(self.path, companion.Route("contest", operation))
        cards = [TranscriptCard(i, i * 30, (i + 1) * 30, f"Segment {i}.") for i in range(3)]
        self.worker.offer(cards)
        results = self.await_results(3)
        self.assertTrue(all("可能已计次" in result["message"] for result in results))
        operation.assert_called_once()
        self.assertEqual(companion.read_translations(self.path), {})

    def test_unknown_quota_admits_at_most_twenty_and_last_request_has_nineteen_references(self):
        remaining = contest_companion.COMPANION_LIMIT
        def reply(text, *, mode):
            nonlocal remaining
            remaining -= 1
            value = contest_companion.ContestReply("中文回复", (remaining, 2))
            contest_companion._remember(value.quota)
            return value
        operation = Mock(side_effect=reply)
        self.worker.new_session(self.path, companion.Route("contest", operation))
        cards = [TranscriptCard(i, i * 30, (i + 1) * 30, f"Segment {i}.") for i in range(30)]
        self.worker.offer(PublishedCards(cards, 900))
        self.assertEqual(self.worker.pending, 20)
        self.await_results(20)
        self.worker.offer(PublishedCards(cards, 900))
        self.assertEqual(self.worker.pending, 0)
        self.assertEqual(operation.call_count, 20)
        before, current = operation.call_args.args[0].split("【本次英文段（翻译及讲解）】\n")
        for i in range(19):
            self.assertIn(f"Segment {i}.", before)
        self.assertNotIn("Segment 20.", before)
        self.assertIn("Segment 19.", current)

    def test_context_contains_all_queued_stable_preceding_cards_from_same_session(self):
        operation = Mock(return_value=contest_companion.ContestReply("中文回复", (9, 1)))
        route = companion.Route("contest", operation, style="balanced")
        self.worker.new_session(self.path, route)
        cards = [TranscriptCard(i, i * 30, (i + 1) * 30, f"Card {i}.") for i in range(5)]
        self.worker.offer(PublishedCards(cards, 120))
        self.await_results(4)
        values = [call.args[0] for call in operation.call_args_list]
        self.assertEqual(values[0], "[00:00:00 — 00:00:30]\nCard 0.")
        before, current = values[3].split("【本次英文段（翻译及讲解）】\n")
        self.assertIn("【前文参考（仅辅助理解，请勿重复翻译）】", before)
        self.assertIn("Card 1.", before)
        self.assertIn("Card 2.", before)
        self.assertIn("Card 0.", before)
        self.assertLess(before.index("Card 0."), before.index("Card 1."))
        self.assertLess(before.index("Card 1."), before.index("Card 2."))
        self.assertNotIn("Card 4.", values[3])
        self.assertEqual(current, "[00:01:30 — 00:02:00]\nCard 3.")
        operation.reset_mock()
        new = self.path / "new"
        new.mkdir()
        self.worker.new_session(new, route)
        self.worker.offer([TranscriptCard(0, 0, 30, "Different classroom.")])
        self.await_results(1)
        operation.assert_called_once_with("[00:00:00 — 00:00:30]\nDifferent classroom.", mode="balanced")

    def test_context_budget_does_not_truncate_current_card(self):
        route = companion.Route("contest", Mock())
        prev = TranscriptCard(0, 0, 30, "a" * 15000)
        current = TranscriptCard(1, 30, 60, "b" * 5700)
        job = companion.Job(self.path, route, current, current.text)
        payload, partial = companion.contest_payload(job, (prev,))
        self.assertFalse(partial)
        self.assertLessEqual(len(payload), 20000)
        self.assertTrue(payload.endswith(current.text))
        self.assertIn("…", payload)
        prior, _ = payload.split("【本次英文段（翻译及讲解）】\n")
        self.assertLessEqual(len(prior), 12050)
        almost_full = TranscriptCard(1, 30, 60, "b" * 5960)
        payload, partial = companion.contest_payload(
            companion.Job(self.path, route, almost_full, almost_full.text), (prev,))
        self.assertFalse(partial)
        self.assertIn("前文参考", payload)
        self.assertTrue(payload.endswith(almost_full.text))
        over = TranscriptCard(1, 30, 60, "b" * 6010)
        payload, partial = companion.contest_payload(companion.Job(self.path, route, over, over.text), (prev,))
        self.assertTrue(partial)
        self.assertIn("前文参考", payload)
        self.assertLessEqual(len(payload), 20000)
        _, current = payload.split("【本次英文段（翻译及讲解）】\n")
        self.assertEqual(len(current), 6000)
        self.assertIn("已截取", current)

    def test_recent_context_has_priority_and_caps_at_nineteen(self):
        route = companion.Route("contest", Mock())
        history = [TranscriptCard(i, i * 30, (i + 1) * 30, f"Earlier {i}.") for i in range(22)]
        current = TranscriptCard(22, 660, 690, "Current.")
        job = companion.Job(self.path, route, current, current.text)
        payload, _ = companion.contest_payload(job, tuple(history))
        self.assertNotIn("Earlier 2.", payload)
        self.assertIn("Earlier 3.", payload)
        self.assertIn("Earlier 21.", payload)
        self.assertLess(payload.index("Earlier 3."), payload.index("Earlier 21."))
        history = [TranscriptCard(i, i * 30, (i + 1) * 30, f"{i}:" + "x" * 5800 + f":end-{i}")
                   for i in range(22)]
        payload, _ = companion.contest_payload(job, tuple(history))
        self.assertNotIn(":end-18", payload)
        self.assertIn(":end-21", payload)
        self.assertLess(payload.index(":end-20"), payload.index(":end-21"))
        self.assertLessEqual(len(payload), 20000)

    def test_preceding_but_never_queued_card_is_not_context(self):
        operation = Mock(return_value=contest_companion.ContestReply("中文回复", (9, 1)))
        route = companion.Route("contest", operation)
        self.worker.new_session(self.path, route)
        # Even if a caller supplied older material out of order, only cards
        # previously admitted to this queue are used as references.
        previous = TranscriptCard(0, 0, 30, "Never queued before current.")
        current = TranscriptCard(1, 30, 60, "Current sentence.")
        self.worker.offer([current, previous])
        self.await_results(2)
        self.assertEqual(operation.call_args_list[0].args[0], "[00:00:30 — 00:01:00]\nCurrent sentence.")

    def test_revised_preceding_card_is_not_sent_as_stale_context(self):
        first_started, first_release = threading.Event(), threading.Event()
        def reply(text, *, mode):
            if "Original previous." in text:
                first_started.set()
                first_release.wait(3)
            return contest_companion.ContestReply("中文回复", (9, 1))
        operation = Mock(side_effect=reply)
        route = companion.Route("contest", operation)
        self.worker.new_session(self.path, route)
        card1 = TranscriptCard(0, 0, 30, "Original previous.")
        card2 = TranscriptCard(1, 30, 60, "Current sentence.")
        self.worker.offer(PublishedCards([card1, card2], 60))
        try:
            self.assertTrue(first_started.wait(3))
            self.worker.offer(PublishedCards([TranscriptCard(0, 0, 30, "Revised previous."), card2], 60))
        finally:
            first_release.set()
        self.await_results(2)
        self.assertEqual(operation.call_count, 2)
        self.assertEqual(operation.call_args.args[0], "[00:00:30 — 00:01:00]\nCurrent sentence.")


class ContestAppTests(TestCase):
    def setUp(self):
        from lesson_scribe.app import App
        self.app_type = App
        old_quota = contest_companion.cached_quota()
        contest_companion._remember(None)
        self.addCleanup(contest_companion._remember, old_quota)

    def test_first_time_consent_is_saved_and_not_repeated(self):
        from lesson_scribe import app
        config = dict(companion.config_defaults(), mode="contest")
        ui = Mock(root=Mock(), companion_config=config)
        with patch.object(app.messagebox, "askyesno", return_value=False) as confirm, \
             patch.object(companion, "save_config", side_effect=lambda values: values) as save:
            self.assertFalse(app.App.confirm_contest_companion(ui, importing=True))
            self.assertEqual(confirm.call_args.kwargs["default"], "no")
            self.assertIn("原始音频", confirm.call_args.args[1])
            self.assertIn("这份录音", confirm.call_args.args[1])
            self.assertIn("20 次陪读和 2 次手动总结", confirm.call_args.args[1])
            self.assertEqual(ui.companion_config["contest_consent"], "off")
            self.assertFalse(app.App.confirm_contest_companion(ui))
            confirm.assert_called_once()
            save.assert_called_once()
            ui.companion_config["contest_consent"] = "unset"
            confirm.return_value = True
            self.assertTrue(app.App.confirm_contest_companion(ui))
            self.assertEqual(confirm.call_count, 2)
            self.assertTrue(app.App.confirm_contest_companion(ui, importing=True))
            self.assertEqual(ui.companion_config["contest_consent"], "on")
            self.assertEqual(confirm.call_count, 2)
        contest_companion._remember((0, 1))
        with patch.object(app.messagebox, "askyesno") as confirm:
            self.assertFalse(app.App.confirm_contest_companion(ui))
            confirm.assert_not_called()

    def test_failed_consent_persistence_does_not_send(self):
        from lesson_scribe import app
        config = dict(companion.config_defaults(), mode="contest")
        ui = Mock(root=Mock(), companion_config=config)
        with patch.object(app.messagebox, "askyesno", return_value=True), \
             patch.object(app.messagebox, "showwarning") as warning, \
             patch.object(companion, "save_config", side_effect=PermissionError("read-only")):
            self.assertFalse(app.App.confirm_contest_companion(ui))
            self.assertEqual(ui.companion_config["contest_consent"], "unset")
            warning.assert_called_once()

    def test_consent_invalid_and_other_mode_are_fail_closed(self):
        from lesson_scribe import storage
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / "settings.json"
            with patch.object(storage, "SETTINGS", settings):
                for mode, value, expected in (("contest", True, "unset"), ("contest", "on", "on"),
                                              ("contest", "off", "off"), ("local", "on", "unset"),
                                              ("contest", "yes", "unset")):
                    settings.write_text(json.dumps({"ai_companion": {
                        "mode": mode, "contest_consent": value}}), encoding="utf-8")
                    self.assertEqual(companion.get_config()["contest_consent"], expected)
                result = companion.save_config(dict(companion.config_defaults(),
                    mode="codex", contest_consent="on"))
                self.assertEqual(result["contest_consent"], "unset")

    def test_summary_on_import_requires_explicit_confirmation_and_has_no_chat_target(self):
        from lesson_scribe import app
        ui = app.App.__new__(app.App)
        ui.root = Mock()
        ui.active = ui.closing = ui.recording = ui._summary_request_open = False
        ui.directory = Path("synthetic")
        ui._summary_session_is_class = False
        ui._summary_session_is_import = True
        ui.cards = [TranscriptCard(0, 0, 30, "Example lesson.")]
        ui.lines = []
        ui.companion_config = companion.config_defaults()
        ui.companion_config.update(mode="contest")
        ui.companion_worker = Mock(pending=0)
        ui.companion_status = Mock()
        self.assertTrue(ui.can_request_summary())
        with patch.object(app.messagebox, "askyesno", return_value=False) as confirm:
            ui.request_classroom_summary()
            self.assertIn("1 次赛事总结额度", confirm.call_args.args[1])
            ui.companion_worker.request_summary.assert_not_called()
            confirm.return_value = True
            ui.request_classroom_summary()
            self.assertEqual(ui.companion_worker.request_summary.call_args.args[1].mode, "contest")
        contest_companion._remember((1, 0))
        self.assertFalse(ui.can_request_summary())

    def test_start_and_import_attach_route_only_after_consent_and_never_trial_recording(self):
        from lesson_scribe import app
        route = companion.Route("contest", Mock())
        for kind, allowed in (("class", False), ("class", True), ("test", True),
                              ("import", False), ("import", True)):
            with self.subTest(kind=kind, allowed=allowed):
                ui = Mock(active=False, closing=False, devices=[Mock()])
                ui.companion_config = dict(companion.config_defaults(), mode="contest")
                ui.confirm_contest_companion.return_value = allowed
                ui.companion_route.return_value = route
                ui.require_model.return_value = True
                ui.device_box.current.return_value = 0
                ui.model.get.return_value = "small.en"
                ui.cloud_credentials.return_value = (None, "")
                ui.interval.get.return_value = 30
                ui.pause.get.return_value = 1
                ui.new_session.return_value = Path("synthetic")
                ui.recognition_options.return_value = {}
                with patch.object(app, "Recorder"), patch.object(app.threading, "Thread"), \
                     patch.object(app.filedialog, "askopenfilename", return_value="synthetic.wav"):
                    if kind == "import":
                        app.App.import_file(ui)
                    else:
                        app.App.start(ui, test=kind == "test")
                if kind == "test":
                    ui.confirm_contest_companion.assert_not_called()
                    ui.companion_route.assert_not_called()
                    ui.companion_worker.new_session.assert_called_once_with(Path("synthetic"), None)
                else:
                    self.assertEqual(ui.confirm_contest_companion.call_count, 1)
                    if kind == "import":
                        ui.confirm_contest_companion.assert_called_once_with(importing=True)
                    if allowed:
                        ui.companion_route.assert_called_once()
                        ui.companion_worker.new_session.assert_called_once_with(Path("synthetic"), route)
                    else:
                        ui.companion_route.assert_not_called()
                        if kind == "class":
                            ui.companion_worker.new_session.assert_called_once_with(Path("synthetic"), None)
                        else:
                            ui.companion_worker.new_session.assert_not_called()
