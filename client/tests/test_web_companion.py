"""Isolated tests: only the test listener at localhost is contacted."""
import http.client
import json
import queue
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from lesson_scribe import api_key, companion, web_companion as web
from lesson_scribe.cards import TranscriptCard


_TOKEN = "a" * 64
_OTHER_TOKEN = "b" * 64
_ID = "synthetic-bound-tab-id"


def binding(identifier=_ID, provider="doubao", title="合成课堂", ready=True):
    return {"id": identifier, "provider": provider, "title": title, "ready": ready}


class WebBridgeTest(unittest.TestCase):
    def setUp(self):
        self.saved = []
        self.bridge = web.WebBridge(0, load_token=lambda: _TOKEN, save_token=self.saved.append,
                                    send_timeout=10.0, binding_ttl=3.0).start()
        self.addCleanup(self.bridge.close)

    def request(self, path, value=None, token=_TOKEN, origin=web.EXTENSION_ORIGIN,
                *, host=None, method="POST", raw=None, content_type="application/json"):
        headers = {"Host": host or f"127.0.0.1:{self.bridge.port}", "Content-Type": content_type}
        if origin is not None:
            headers["Origin"] = origin
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        body = raw if raw is not None else json.dumps(value, ensure_ascii=False).encode("utf-8")
        with self.connection() as connection:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read().decode("utf-8")), dict(response.getheaders())

    def connection(self):
        # HTTPConnection does not support context managers. Wrap it to ensure
        # sockets are always closed, without consulting proxy settings.
        from contextlib import closing
        return closing(http.client.HTTPConnection("127.0.0.1", self.bridge.port, timeout=3))

    def poll(self, *bindings, token=_TOKEN):
        status, data, _ = self.request("/v2/poll", {"bindings": list(bindings)}, token)
        self.assertEqual(status, 200, data)
        return data["job"]

    def send_in_thread(self, provider="doubao", target=_ID, text="合成课堂文字\nHello"):
        result = queue.Queue()

        def run():
            try:
                result.put(self.bridge.send(provider, target, text))
            except Exception as exc:
                result.put(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        # Wait until this operation is queued; not dependent on poll timing.
        with self.bridge._cv:
            self.assertTrue(self.bridge._cv.wait_for(lambda: self.bridge._job is not None or not result.empty(),
                                                     timeout=1))
        return result, thread

    def completed(self, work):
        result, thread = work
        value = result.get(timeout=2.5)
        thread.join(timeout=1)
        self.assertFalse(thread.is_alive())
        return value

    def test_defaults_do_not_surface_bindings_until_authenticated_poll(self):
        self.assertTrue(self.bridge.paired)
        self.assertFalse(self.bridge.connected)
        self.assertEqual(self.bridge.list_targets("doubao"), [])
        self.assertEqual(self.bridge.list_targets("doubao", include_stale=True), [])
        self.assertIsNone(self.poll(binding(), binding("test2", "deepseek", "第二个合成课堂", False)))
        self.assertTrue(self.bridge.connected)
        self.assertEqual(self.bridge.list_targets("doubao"), [(_ID, "合成课堂")])
        self.assertEqual(self.bridge.list_targets("doubao", include_stale=True), [(_ID, "合成课堂")])
        self.assertEqual(self.bridge.list_targets("deepseek"), [("test2", "第二个合成课堂")])
        self.assertEqual(self.bridge.list_targets("gemini"), [])

    def test_pair_needs_explicit_code_and_returns_new_persisted_token_once(self):
        status, _, _ = self.request("/v1/pair", {"code": "00000000", "client_id": "test-client"}, None)
        self.assertEqual(status, 403)
        code = self.bridge.begin_pairing()
        self.assertRegex(code, r"^\d{8}$")
        status, data, _ = self.request("/v1/pair", {"code": code, "client_id": "test-client"}, None)
        self.assertEqual(status, 200)
        token = data["token"]
        self.assertRegex(token, r"^[a-f0-9]{64}$")
        self.assertEqual(self.saved, [token])
        self.assertNotEqual(token, _TOKEN)
        self.assertEqual(self.request("/v1/pair", {"code": code, "client_id": "test-client"}, None)[0], 403)
        self.assertEqual(self.request("/v1/poll", {"bindings": []}, _TOKEN)[0], 401)
        self.assertIsNone(self.poll(binding(), token=token))

    def test_pairing_rate_limit_and_expiration(self):
        code = self.bridge.begin_pairing()
        wrong = "00000000" if code != "00000000" else "11111111"
        for attempt in range(web.MAX_PAIR_ATTEMPTS):
            expected = 429 if attempt == web.MAX_PAIR_ATTEMPTS - 1 else 403
            self.assertEqual(self.request("/v1/pair", {"code": wrong, "client_id": "test"}, None)[0], expected)
        self.assertEqual(self.request("/v1/pair", {"code": code, "client_id": "test"}, None)[0], 403)
        new_code = self.bridge.begin_pairing()
        with self.bridge._cv:
            self.bridge._code_until = time.monotonic() - 1
        self.assertEqual(self.request("/v1/pair", {"code": new_code, "client_id": "test"}, None)[0], 403)
        self.assertEqual(self.saved, [])

    def test_auto_pair_requires_explicitly_armed_window_and_exact_origin(self):
        request = {"client_id": "test-client"}
        self.assertEqual(self.request("/v1/pair-auto", request, None)[0], 403)
        code = self.bridge.begin_pairing()
        self.assertEqual(self.request("/v1/pair-auto", request, None)[0], 403)
        # The code-only action remains a working backup path.
        self.assertEqual(self.request("/v1/pair", {**request, "code": code}, None)[0], 200)
        self.bridge.begin_pairing(allow_auto=True)
        for origin in (None, "null", "https://unrelated.invalid", "chrome-extension://wrong"):
            with self.subTest(origin=origin):
                self.assertEqual(self.request("/v1/pair-auto", request, None, origin)[0], 403)
        for body in ({}, {"client_id": "bad id"}, {**request, "extra": True}):
            self.assertEqual(self.request("/v1/pair-auto", body, None)[0], 400)
        self.assertEqual(len(self.saved), 1)
        status, data, _ = self.request("/v1/pair-auto", request, None)
        self.assertEqual(status, 200, data)
        self.assertRegex(data["token"], r"^[a-f0-9]{64}$")
        self.assertEqual(self.saved[-1], data["token"])
        self.assertEqual(len(self.saved), 2)
        self.assertEqual(self.request("/v1/pair-auto", request, None)[0], 403)

    def test_auto_pair_and_code_pair_consume_same_window_in_both_orders(self):
        request = {"client_id": "test-client"}
        code = self.bridge.begin_pairing(allow_auto=True)
        status, response, _ = self.request("/v1/pair-auto", request, None)
        self.assertEqual(status, 200)
        auto_token = response["token"]
        self.assertNotEqual(auto_token, _TOKEN)
        self.assertEqual(self.request("/v1/pair", {**request, "code": code}, None)[0], 403)
        self.assertEqual(self.request("/v1/poll", {"bindings": []}, _TOKEN)[0], 401)
        self.poll(binding(), token=auto_token)
        code = self.bridge.begin_pairing(allow_auto=True)
        status, response, _ = self.request("/v1/pair", {**request, "code": code}, None)
        self.assertEqual(status, 200)
        code_token = response["token"]
        self.assertNotEqual(code_token, auto_token)
        self.assertEqual(self.request("/v1/pair-auto", request, None)[0], 403)
        self.assertEqual(self.request("/v1/poll", {"bindings": []}, auto_token)[0], 401)
        self.assertFalse(self.bridge.connected)
        self.assertEqual(self.bridge.list_targets("doubao"), [])
        self.assertIsNone(self.poll(token=code_token))
        self.assertEqual(self.saved, [auto_token, code_token])

    def test_auto_pair_stale_window_and_code_lock_revoke_auto_pair(self):
        request = {"client_id": "test-client"}
        code = self.bridge.begin_pairing(allow_auto=True)
        with self.bridge._cv:
            self.bridge._code_until = time.monotonic() - 1
        self.assertEqual(self.request("/v1/pair-auto", request, None)[0], 403)
        self.assertEqual(self.request("/v1/pair", {**request, "code": code}, None)[0], 403)
        code = self.bridge.begin_pairing(allow_auto=True)
        wrong = "00000000" if code != "00000000" else "11111111"
        for _ in range(web.MAX_PAIR_ATTEMPTS):
            self.request("/v1/pair", {**request, "code": wrong}, None)
        self.assertEqual(self.request("/v1/pair-auto", request, None)[0], 403)
        self.assertEqual(self.saved, [])

    def test_revoked_token_gets_401_even_when_headers_arrive_before_body(self):
        headers_seen = threading.Event()
        replied = threading.Event()
        original_check, original_reply = web._Handler._check_origin, web._Handler._reply

        def check_headers(handler):
            original_check(handler)
            headers_seen.set()

        def reply(handler, status, payload):
            original_reply(handler, status, payload)
            replied.set()

        raw = b'{"bindings":[]}'
        with mock.patch.object(web._Handler, "_check_origin", check_headers), mock.patch.object(
                web._Handler, "_reply", reply), self.connection() as conn:
            conn.putrequest("POST", "/v1/poll")
            conn.putheader("Authorization", "Bearer " + _OTHER_TOKEN)
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(raw)))
            conn.endheaders()
            self.assertTrue(headers_seen.wait(2))
            self.assertFalse(replied.wait(0.05))
            conn.send(raw)
            response = conn.getresponse()
            self.assertEqual((response.status, json.loads(response.read())), (401, {"error": "unauthorized"}))
        self.assertFalse(self.bridge.connected)

    def test_concurrent_auto_pair_cannot_reuse_same_window(self):
        self.bridge.begin_pairing(allow_auto=True)
        gate = threading.Barrier(3)
        statuses = queue.Queue()

        def attempt():
            gate.wait(timeout=2)
            statuses.put(self.request("/v1/pair-auto", {"client_id": "test-client"}, None)[0])

        threads = [threading.Thread(target=attempt, daemon=True) for _ in range(2)]
        for thread in threads:
            thread.start()
        gate.wait(timeout=2)
        for thread in threads:
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sorted([statuses.get(timeout=1), statuses.get(timeout=1)]), [200, 403])
        self.assertEqual(len(self.saved), 1)

    def test_wrong_origin_host_token_and_preflight_cannot_publish_bindings(self):
        data = {"bindings": [binding()]}
        for bad_origin in ("https://unrelated.invalid", "null", "chrome-extension://wrong"):
            status, _, headers = self.request("/v1/poll", data, origin=bad_origin)
            self.assertEqual(status, 403)
            self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.assertEqual(self.request("/v1/poll", data, host="unrelated.invalid")[0], 403)
        self.assertEqual(self.request("/v1/poll", data, token=_OTHER_TOKEN)[0], 401)
        self.assertEqual(self.request("/v1/poll", data, token=None)[0], 401)
        self.assertEqual(self.request("/v1/poll", data, method="OPTIONS")[0], 403)
        self.assertFalse(self.bridge.connected)
        self.assertEqual(self.bridge.list_targets("doubao"), [])

    def test_privileged_fetch_without_origin_uses_same_token_authentication(self):
        status, data, _ = self.request("/v1/poll", {"bindings": [binding()]}, origin=None)
        self.assertEqual((status, data), (200, {"job": None}))
        self.assertEqual(self.request("/v1/poll", {"bindings": []}, token=None, origin=None)[0], 401)

    def test_strict_binding_and_json_validation_preserves_previous_bindings(self):
        self.poll(binding())
        invalid = [
            {"bindings": [binding(), binding()]},
            {"bindings": [binding(provider="elsewhere")]},
            {"bindings": [binding(ready=1)]},
            {"bindings": [binding(title="含\n换行")]},
            {"bindings": [binding(title="x" * 129)]},
            {"bindings": [dict(binding(), url="https://unrelated.invalid")]},
            {"bindings": [binding(identifier="bad id")]},
            {"bindings": [], "extra": True},
        ]
        for value in invalid:
            with self.subTest(value=str(value)[:40]):
                self.assertEqual(self.request("/v1/poll", value)[0], 400)
        self.assertEqual(self.request("/v1/poll", raw=b'{"bindings": [], "bindings": []}')[0], 400)
        self.assertEqual(self.request("/v1/poll", raw=b"x" * (web._MAX_BODY + 1))[0], 413)
        self.assertEqual(self.request("/v1/poll", {"bindings": []}, content_type="text/plain")[0], 415)
        self.assertEqual(self.bridge.list_targets("doubao"), [(_ID, "合成课堂")])

    def test_busy_bound_chat_waits_until_ready_and_claims_at_most_once(self):
        self.poll(binding(ready=False), binding("other", "deepseek", "另一课堂"))
        work = self.send_in_thread()
        self.assertIsNone(self.poll(binding(ready=False), binding("other", "deepseek", "另一课堂")))
        job = self.poll(binding(ready=True), binding("other", "deepseek", "另一课堂"))
        self.assertEqual(job["target"], _ID)
        self.assertEqual(job["provider"], "doubao")
        self.assertEqual(job["text"], "合成课堂文字\nHello")
        self.assertIsNone(self.poll(binding(ready=True)))
        self.assertEqual(self.request("/v1/ack", {"id": job["id"], "ok": True})[:2], (200, {"ok": True}))
        self.assertEqual(self.completed(work), job["id"])
        self.assertEqual(self.request("/v1/ack", {"id": job["id"], "ok": True})[0], 409)
        self.assertIsNone(self.poll(binding()))

    def test_ack_not_accepted_and_no_automatic_resend(self):
        self.poll(binding())
        work = self.send_in_thread()
        job = self.poll(binding())
        self.assertEqual(self.request("/v1/ack", {"id": job["id"], "ok": False})[0], 200)
        outcome = self.completed(work)
        self.assertIsInstance(outcome, web.WebCompanionError)
        self.assertIn("不会自动重试", str(outcome))
        self.assertIsNone(self.poll(binding()))

    def test_unbound_chat_provider_switch_or_navigation_is_never_a_new_target(self):
        self.poll(binding(), binding("g", "gemini"))
        with self.assertRaises(web.WebCompanionError):
            self.bridge.send("deepseek", _ID, "never sent")
        with self.assertRaises(web.WebCompanionError):
            self.bridge.send("doubao", "unbound", "never sent")
        work = self.send_in_thread()
        self.assertIsNone(self.poll(binding("new-conversation", "doubao"), binding("g", "gemini")))
        self.assertIsInstance(self.completed(work), web.WebCompanionError)

    def test_claim_timeout_is_not_reoffered_to_extension(self):
        self.poll(binding())
        work = self.send_in_thread()
        job = self.poll(binding())
        self.assertIsNotNone(job)
        self.assertGreaterEqual(job["remainingMs"], web._MIN_CLAIM_MS)
        with self.bridge._cv:
            self.bridge._job.deadline = time.monotonic() - 1
            self.bridge._cv.notify_all()
        outcome = self.completed(work)
        self.assertIsInstance(outcome, web.WebCompanionError)
        self.assertNotIsInstance(outcome, web.WebJobNotSubmitted)
        self.assertIn("不会自动重试", str(outcome))
        self.assertIsNone(self.poll(binding()))
        self.assertEqual(self.request("/v1/ack", {"id": job["id"], "ok": True})[0], 409)

    def test_stale_bound_chat_waits_for_same_ready_target_then_claims_once(self):
        self.poll(binding())
        with self.bridge._cv:
            self.bridge._last_poll -= self.bridge._binding_ttl + 1
        self.assertFalse(self.bridge.connected)
        self.assertEqual(self.bridge.list_targets("doubao"), [])
        self.assertEqual(self.bridge.list_targets("doubao", include_stale=True), [(_ID, "合成课堂")])
        self.assertEqual(self.bridge.list_targets("gemini", include_stale=True), [])
        # Never infer a destination from a stale snapshot, but the user may
        # queue one pending send for their known explicit binding.
        with self.assertRaises(web.WebCompanionError):
            self.bridge.send("doubao", "unknown-target", "not sent")
        work = self.send_in_thread(text="pending during sleep")
        self.assertFalse(self.bridge.connected)
        with self.bridge._cv:
            self.assertFalse(self.bridge._job.claimed)
        with self.assertRaises(web.WebCompanionError):
            self.bridge.send("doubao", _ID, "second message")
        self.assertIsNone(self.poll(binding(ready=False)))
        self.assertTrue(self.bridge.connected)
        self.assertEqual(self.bridge.list_targets("doubao"), [(_ID, "合成课堂")])
        job = self.poll(binding())
        self.assertEqual(job["provider"], "doubao")
        self.assertEqual(job["target"], _ID)
        self.assertEqual(job["text"], "pending during sleep")
        self.assertIsNone(self.poll(binding()))
        self.assertEqual(self.request("/v1/ack", {"id": job["id"], "ok": True})[0], 200)
        self.assertEqual(self.completed(work), job["id"])
        self.assertIsNone(self.poll(binding()))

    def test_stale_pending_job_aborts_when_bridge_closes(self):
        self.poll(binding())
        with self.bridge._cv:
            self.bridge._last_poll -= self.bridge._binding_ttl + 1
        work = self.send_in_thread()
        self.bridge.close()
        self.assertIsInstance(self.completed(work), web.WebCompanionError)
        self.assertEqual(self.bridge.list_targets("doubao"), [])
        self.assertEqual(self.bridge.list_targets("doubao", include_stale=True), [])

    def test_stale_display_cache_is_revoked_only_by_authorized_snapshot(self):
        self.poll(binding(), binding("g", "gemini"))
        with self.bridge._cv:
            self.bridge._last_poll -= self.bridge._binding_ttl + 1
        self.assertFalse(self.bridge.connected)
        self.assertEqual(self.request("/v1/poll", {"bindings": []}, token=_OTHER_TOKEN)[0], 401)
        self.assertEqual(self.bridge.list_targets("doubao", include_stale=True), [(_ID, "合成课堂")])
        # A real unbind is reported in the next complete authenticated poll.
        work = self.send_in_thread(text="must not reach a different chat")
        self.assertIsNone(self.poll(binding("g", "gemini")))
        self.assertIsInstance(self.completed(work), web.WebCompanionError)
        self.assertTrue(self.bridge.connected)
        self.assertEqual(self.bridge.list_targets("doubao", include_stale=True), [])
        self.assertEqual(self.bridge.list_targets("gemini"), [("g", "合成课堂")])
        with self.assertRaises(web.WebCompanionError):
            self.bridge.send("doubao", _ID, "not sent")
        self.assertIsNone(self.poll())
        self.assertEqual(self.bridge.list_targets("gemini", include_stale=True), [])

    def test_stale_pending_send_expires_without_late_delivery(self):
        self.poll(binding())
        self.bridge._send_timeout = 0.25
        with self.bridge._cv:
            self.bridge._last_poll -= self.bridge._binding_ttl + 1
        work = self.send_in_thread(text="expired message")
        outcome = self.completed(work)
        self.assertIsInstance(outcome, web.WebCompanionError)
        self.assertIn("不会自动重试", str(outcome))
        self.assertFalse(self.bridge.connected)
        self.assertEqual(self.bridge.list_targets("doubao", include_stale=True), [(_ID, "合成课堂")])
        self.assertIsNone(self.poll(binding()))
        self.assertTrue(self.bridge.connected)

    def test_expired_claimed_send_cannot_be_revived_by_reconnect(self):
        self.poll(binding())
        work = self.send_in_thread()
        previous = self.poll(binding())
        self.assertIsNotNone(previous)
        with self.bridge._cv:
            self.bridge._last_poll -= self.bridge._binding_ttl + 1
        # No matter whether the sender or reconnect notices the expired
        # heartbeat first, this poll must never re-offer the old message.
        self.assertIsNone(self.poll(binding()))
        self.assertIsInstance(self.completed(work), web.WebCompanionError)
        self.assertEqual(self.request("/v1/ack", {"id": previous["id"], "ok": True})[0], 409)
        self.assertEqual(self.bridge.list_targets("doubao"), [(_ID, "合成课堂")])
        new = self.send_in_thread(text="new message")
        job = self.poll(binding())
        self.assertEqual(job["target"], _ID)
        self.assertEqual(job["text"], "new message")
        self.assertEqual(self.request("/v1/ack", {"id": job["id"], "ok": True})[0], 200)
        self.assertEqual(self.completed(new), job["id"])

    def test_repair_aborts_old_inflight_jobs(self):
        self.poll(binding())
        work = self.send_in_thread()
        job = self.poll(binding())
        code = self.bridge.begin_pairing()
        status, response, _ = self.request("/v1/pair", {"code": code, "client_id": "new-profile"}, None)
        self.assertEqual(status, 200)
        self.assertIsInstance(self.completed(work), web.WebCompanionError)
        self.assertEqual(self.bridge.list_targets("doubao", include_stale=True), [])
        new_token = response["token"]
        self.assertIsNone(self.poll(binding(), token=new_token))
        self.assertEqual(self.request("/v1/ack", {"id": job["id"], "ok": True}, token=new_token)[0], 409)

    def test_concurrent_send_rejected_no_overwrite(self):
        self.poll(binding())
        work = self.send_in_thread(text="first")
        with self.assertRaises(web.WebCompanionError):
            self.bridge.send("doubao", _ID, "second")
        job = self.poll(binding())
        self.assertEqual(job["text"], "first")
        self.request("/v1/ack", {"id": job["id"], "ok": True})
        self.assertEqual(self.completed(work), job["id"])

    def test_short_time_left_never_hands_text_to_page(self):
        self.poll(binding(ready=False))
        work = self.send_in_thread()
        with self.bridge._cv:
            self.bridge._job.deadline = time.monotonic() + 0.15
            self.bridge._cv.notify_all()
        self.assertIsNone(self.poll(binding()))
        self.assertIsInstance(self.completed(work), web.WebJobNotSubmitted)

    def test_legacy_extension_keeps_binding_but_receives_no_text_until_reload(self):
        self.poll(binding())
        work = self.send_in_thread()
        self.assertEqual(self.request("/v1/poll", {"bindings":[binding()]})[:2], (200, {"job":None}))
        self.assertIn("重新加载", str(self.completed(work)))
        self.assertEqual(self.bridge.list_targets("doubao"), [(_ID, "合成课堂")])
        new = self.send_in_thread()
        job = self.poll(binding())
        self.request("/v1/ack", {"id": job["id"], "ok": True})
        self.assertEqual(self.completed(new), job["id"])

    def test_unclaimed_timeout_does_not_stop_later_classroom_segments_or_resend_old_text(self):
        self.poll(binding(ready=False))
        events = queue.Queue()
        worker = companion.CompanionWorker(events)
        self.addCleanup(worker.cancel_pending)
        with tempfile.TemporaryDirectory() as folder:
            route = companion.Route("doubao_web", lambda target, text: self.bridge.send("doubao", target, text), _ID)
            worker.new_session(folder, route)
            first = TranscriptCard(0, 0, 30, "First sentence while busy.")
            second = TranscriptCard(1, 30, 60, "Next sentence once ready.")
            worker.offer([first])
            with self.bridge._cv:
                self.assertTrue(self.bridge._cv.wait_for(lambda: self.bridge._job is not None, timeout=1))
                self.bridge._job.deadline = time.monotonic() - 1
                self.bridge._cv.notify_all()
            result = events.get(timeout=2)[1]
            worker.completed_one()
            self.assertFalse(result["ok"])
            self.assertIn("未提交", result["message"])
            self.assertNotIn(Path(folder), worker.failed)
            self.assertIsNone(self.poll(binding()))
            worker.offer([first, second])
            with self.bridge._cv:
                self.assertTrue(self.bridge._cv.wait_for(lambda: self.bridge._job is not None, timeout=1))
            job = self.poll(binding())
            self.assertNotIn(first.text, job["text"])
            self.assertIn(second.text, job["text"])
            self.request("/v1/ack", {"id":job["id"], "ok":True})
            self.assertTrue(events.get(timeout=2)[1]["ok"])
            worker.completed_one()

    def test_explicit_preclick_skip_is_recoverable_but_ambiguous_nack_is_not(self):
        self.poll(binding())
        for ack, recoverable in (({"skipped":True}, True), ({"ok":False}, False)):
            with self.subTest(ack=ack):
                work = self.send_in_thread()
                job = self.poll(binding())
                self.assertEqual(self.request("/v1/ack", {"id":job["id"], **ack})[0], 200)
                outcome = self.completed(work)
                self.assertIsInstance(outcome, web.WebCompanionError)
                self.assertEqual(isinstance(outcome, web.WebJobNotSubmitted), recoverable)

    def test_safe_persistent_token_loading_and_encryption_path(self):
        with mock.patch.object(api_key, "_save_protected") as save:
            web._save_token(_TOKEN)
            save.assert_called_once_with(web.PAIRING_FILE, _TOKEN.encode("ascii"))
        with mock.patch.object(api_key, "_load_protected", return_value=_TOKEN.encode("ascii")) as load:
            self.assertEqual(web._load_token(), _TOKEN)
            load.assert_called_once_with(web.PAIRING_FILE)
        with mock.patch.object(api_key, "_load_protected", return_value=b"invalid"):
            self.assertIsNone(web._load_token())
        with mock.patch.object(api_key, "_load_protected", side_effect=api_key.KeyStorageError("hidden")):
            self.assertIsNone(web._load_token())


if __name__ == "__main__":
    unittest.main()
