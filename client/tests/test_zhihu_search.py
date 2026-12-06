"""Contest Zhihu lookup tests never make real network requests or read user settings."""
import json
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
import unittest
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx

from lesson_scribe.card_view import TranscriptCards
from lesson_scribe.cards import TranscriptCard
from lesson_scribe.zhihu_search import (SearchError, ZhihuSearchClient, load_client_id,
                                         normalize_query, official_result_url, parse_results, search_web_url)
from lesson_scribe.zhihu_search_dialog import ZhihuSearchDialog


RESULT = {"title": "LayerNorm 与 BatchNorm", "author": "示例作者", "summary": "相关术语的简短解释。",
          "url": "https://www.zhihu.com/question/123/answer/456"}


class SearchClientTests(unittest.TestCase):
    def test_query_validation_and_url_encoding(self):
        self.assertEqual(normalize_query("  LayerNorm\n 区别  "), "LayerNorm 区别")
        for value, code in [("\t", "empty_query"), ("a" * 121, "long_query"), ("\x00x", "bad_request"),
                            (None, "bad_request"), ("😀" * 61, "long_query")]:
            with self.subTest(value=value), self.assertRaises(SearchError) as error:
                normalize_query(value)
            self.assertEqual(error.exception.code, code)
        parts = urlsplit(search_web_url("LayerNorm & BatchNorm 中文"))
        self.assertEqual(parts.netloc, "www.zhihu.com")
        self.assertEqual(parts.path, "/search")
        self.assertEqual(parse_qs(parts.query), {"type": ["content"], "q": ["LayerNorm & BatchNorm 中文"]})

    def test_search_result_links_only_permitted_official_content(self):
        self.assertEqual(official_result_url(RESULT["url"] + "?tracking=value#section"), RESULT["url"])
        self.assertEqual(official_result_url(RESULT["url"] + "?utm_medium=openapi_platform&utm_source=contest&other=1"),
                         RESULT["url"] + "?utm_medium=openapi_platform&utm_source=contest")
        self.assertEqual(official_result_url(RESULT["url"] + "?utm_medium=a&utm_medium=b&utm_source=%2Fbad"), RESULT["url"])
        self.assertEqual(official_result_url("https://zhuanlan.zhihu.com/p/123"), "https://zhuanlan.zhihu.com/p/123")
        for value in (None, "http://www.zhihu.com/question/123", "https://www.zhihu.com.evil.test/question/1",
                      "https://www.zhihu.com@evil.test/question/1", "https://evil.test@www.zhihu.com/question/1",
                      "https://www.zhihu.com:444/question/1", "https://www.zhihu.com/api/v4/me",
                      "https://www.zhihu.com/question/1/../../api", "https://zhuanlan.zhihu.com/p/%31",
                      "https://www.zhihu.com/question/1\n", "file:///C:/test.txt"):
            with self.subTest(value=value):
                self.assertIsNone(official_result_url(value))

    def test_results_sanitized_deduplicated_and_capped(self):
        data = [RESULT, RESULT, {**RESULT, "url": RESULT["url"] + "?utm_source=abc"},
                {**RESULT, "url": "https://example.org/"}, {"url": RESULT["url"]}]
        data += [{**RESULT, "url": f"https://www.zhihu.com/question/{i}", "summary": "a" * 1000} for i in range(1, 10)]
        results = parse_results({"ok": True, "results": data})
        self.assertEqual(len(results), 5)
        self.assertEqual(results[0], RESULT)
        self.assertTrue(results[1]["summary"].endswith("…"))
        self.assertLessEqual(len(results[1]["summary"]), 96)

    def test_id_persists_and_is_random_uuid(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "id.txt"
            first, second = load_client_id(path), load_client_id(path)
            self.assertEqual(first, second)
            self.assertEqual(UUID(first).version, 4)
            self.assertEqual(path.read_text(encoding="ascii"), first)
            self.assertNotEqual(first, load_client_id(Path(folder) / "other.txt"))

    def test_no_service_never_requests_or_creates_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "id.txt"
            def fail(_request):
                self.fail("No service should ever mean no network access")
            client = ZhihuSearchClient("", identity_path=path, transport=httpx.MockTransport(fail))
            self.assertFalse(client.available)
            with self.assertRaises(SearchError) as error:
                client.search("stomata")
            self.assertEqual(error.exception.code, "service_disabled")
            self.assertFalse(path.exists())

    def test_real_request_shape_and_only_explicit_query(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "id.txt"
            requests = []
            def respond(request):
                requests.append(request)
                return httpx.Response(200, json={"ok": True, "results": [RESULT]})
            client = ZhihuSearchClient("https://service.example", identity_path=path, transport=httpx.MockTransport(respond))
            self.assertTrue(client.available)
            self.assertEqual(client.search("  stomata   气孔  "), [RESULT])
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0].method, "POST")
            self.assertEqual(str(requests[0].url), "https://service.example/v1/zhihu-search")
            body = json.loads(requests[0].content)
            self.assertEqual(body, {"query": "stomata 气孔", "client_id": path.read_text(encoding="ascii")})

    def test_error_codes_and_invalid_response(self):
        cases = [(httpx.Response(429, json={"ok": False, "error": "quota_exhausted"}), "quota_exhausted"),
                 (httpx.Response(503, json={"ok": False, "error": "service_expired"}), "service_expired"),
                 (httpx.Response(302, headers={"Location": "https://evil.test"}), "invalid_response"),
                 (httpx.Response(500, content=b"not JSON"), "invalid_response"),
                 (httpx.Response(200, json={"ok": True}), "invalid_response"),
                 (httpx.Response(200, content=b"x" * 70000), "invalid_response")]
        with tempfile.TemporaryDirectory() as folder:
            for response, code in cases:
                with self.subTest(code=code):
                    client = ZhihuSearchClient("https://service.example", identity_path=Path(folder) / "id.txt",
                                               transport=httpx.MockTransport(lambda _request: response))
                    with self.assertRaises(SearchError) as error:
                        client.search("LayerNorm")
                    self.assertEqual(error.exception.code, code)


class CardSearchTests(unittest.TestCase):
    def cleanup_root(self):
        self.root.update_idletasks()
        self.root.destroy()

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display not available")
        self.root.withdraw()
        self.addCleanup(self.cleanup_root)

    def test_selection_only_and_existing_actions(self):
        drafts, copies, plays = [], [], []
        pane = TranscriptCards(self.root, copies.append, on_play=plays.append, on_search=drafts.append)
        pane.set_cards([TranscriptCard(0, 0, 15, "Use LayerNorm here."),
                        TranscriptCard(1, 15, 30, "The next point.")], {})
        first, second = pane.nodes[0], pane.nodes[1]
        first["search_button"].invoke()
        first["body"].tag_add("sel", "1.4", "1.13")
        first["search_button"].invoke()
        second["search_button"].invoke()
        first["play_button"].invoke()
        second["button"].invoke()
        self.assertEqual(drafts, ["", "LayerNorm", ""])
        self.assertEqual(plays, [0])
        self.assertEqual(copies, [1])
        self.assertTrue(second["latest"])
        pane.destroy()

    def test_narrow_header_wraps_actions_without_losing_time(self):
        pane = TranscriptCards(self.root, lambda _key: None, on_play=lambda _key: None,
                               on_search=lambda _selection: None)
        pane.pack(fill="both", expand=True)
        pane.set_cards([TranscriptCard(0, 0, 15, "Use LayerNorm here.")], {})
        scale = pane._display_scale
        self.root.geometry(f"{round(800*scale)}x{round(250*scale)}")
        self.root.deiconify()
        self.root.update()
        node = pane.nodes[0]
        self.assertEqual(int(node["actions"].grid_info()["row"]), 0)
        self.root.geometry(f"{round(410*scale)}x{round(250*scale)}")
        self.root.update_idletasks()
        self.root.update()
        self.assertEqual(int(node["actions"].grid_info()["row"]), 1)
        header_right = node["header"].winfo_rootx() + node["header"].winfo_width()
        self.assertLessEqual(node["stamp"].winfo_rootx() + node["stamp"].winfo_width(), header_right)
        self.assertLessEqual(node["actions"].winfo_rootx() + node["actions"].winfo_width(), header_right)
        self.root.geometry(f"{round(800*scale)}x{round(250*scale)}")
        self.root.update_idletasks()
        self.root.update()
        self.assertEqual(int(node["actions"].grid_info()["row"]), 0)
        pane.destroy()


class FakeSearch:
    def __init__(self, available=True, result=None, gate=None):
        self.available = available
        self.result = [RESULT] if result is None else result
        self.requests = []
        self.gate = gate

    def search(self, query):
        self.requests.append(query)
        if self.gate is not None:
            self.gate.wait(2)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class SearchDialogTests(unittest.TestCase):
    def cleanup_root(self):
        self.root.update_idletasks()
        self.root.destroy()

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display not available")
        self.root.withdraw()
        self.addCleanup(self.cleanup_root)

    def wait_response(self, dialog):
        deadline = time.monotonic() + 3
        while dialog._pending and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.015)
        self.assertFalse(dialog._pending)

    def test_explicit_async_search_once(self):
        client = FakeSearch()
        dialog = ZhihuSearchDialog(self.root, "LayerNorm", client=client)
        self.assertEqual(dialog.query.get(), "LayerNorm")
        self.assertEqual(client.requests, [], "The draft must not cause automatic search")
        dialog.query.set("LayerNorm 区别")
        dialog.start_search()
        dialog.start_search()
        self.wait_response(dialog)
        self.assertEqual(client.requests, ["LayerNorm 区别"])
        self.assertIn("找到 1 条", dialog.status.get())
        self.assertEqual(dialog.search_button.cget("state"), "normal")
        dialog.close()

    def test_offline_web_copy_buttons(self):
        opened, copied = [], []
        client = FakeSearch(available=False)
        dialog = ZhihuSearchDialog(self.root, "", client=client,
                                   open_browser=lambda url, **_kwargs: opened.append(url) or True,
                                   clipboard=lambda _root, query: copied.append(query) or True)
        self.assertEqual(dialog.query.get(), "")
        self.assertEqual(dialog.search_button.cget("state"), "disabled")
        dialog.start_search()
        self.assertEqual(client.requests, [])
        dialog.query.set("stomata 气孔")
        dialog.web_search()
        dialog.copy_query()
        self.assertEqual(opened, [search_web_url("stomata 气孔")])
        self.assertEqual(copied, ["stomata 气孔"])
        dialog.open_result("https://evil.test/question/1")
        self.assertEqual(len(opened), 1)
        dialog.close()

    def test_keyboard_submit_and_escape(self):
        client = FakeSearch()
        self.root.deiconify()
        dialog = ZhihuSearchDialog(self.root, "LayerNorm", client=client)
        self.root.update()
        dialog.entry.focus_force()
        self.root.update()
        dialog.entry.event_generate("<Return>", when="tail")
        self.root.update()
        self.wait_response(dialog)
        self.assertEqual(client.requests, ["LayerNorm"])
        dialog.entry.focus_force()
        self.root.update()
        dialog.entry.event_generate("<Escape>", when="tail")
        self.root.update()
        self.assertTrue(dialog._closed)

    def test_error_and_empty_state(self):
        for result, expected in (([], "未找到"), (SearchError("rate_limit"), "频繁")):
            dialog = ZhihuSearchDialog(self.root, "terms", client=FakeSearch(result=result))
            dialog.start_search()
            self.wait_response(dialog)
            self.assertIn(expected, dialog.status.get())
            dialog.close()

    def test_quota_and_service_states_direct_to_web_without_retry(self):
        cases = (("client_daily_quota", True), ("daily_quota", False), ("quota_exhausted", False),
                 ("service_expired", False), ("service_disabled", False), ("upstream_auth", False))
        for code, tomorrow in cases:
            with self.subTest(code=code):
                dialog = ZhihuSearchDialog(self.root, "terms", client=FakeSearch(result=SearchError(code)))
                dialog.start_search()
                self.wait_response(dialog)
                message = dialog.surface.content.winfo_children()[0].cget("text")
                self.assertIn("网页搜索", message)
                self.assertNotIn("重试", message)
                self.assertEqual("明日恢复" in message, tomorrow)
                self.assertEqual(dialog.web_button.variant, "secondary")
                dialog.close()

    def test_close_while_request_runs(self):
        gate = threading.Event()
        dialog = ZhihuSearchDialog(self.root, "terms", client=FakeSearch(gate=gate))
        dialog.start_search()
        self.assertIsNotNone(dialog._poll_job)
        dialog.close()
        gate.set()
        self.assertTrue(dialog._closed)
        self.assertIsNone(dialog._poll_job)
        self.root.update()


if __name__ == "__main__":
    unittest.main()
