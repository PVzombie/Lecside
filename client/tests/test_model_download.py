"""Exercise optional model installation without downloading model weights."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx

from lesson_scribe import model_download as download


NAME = "distil-large-v3.5"
CONTENTS = {
    "config.json": b'{"test": "synthetic"}',
    "model.bin": b"synthetic model weights",
    "tokenizer.json": b"{}",
    "vocabulary.json": b"[]",
    "README.md": b"test model notice",
}
FILES = tuple(download.ModelFile(name, len(data), hashlib.sha256(data).hexdigest())
              for name, data in CONTENTS.items())
SPEC = download.ModelSpec(NAME, "synthetic", "test/repository", "0" * 40, FILES)


class ModelCatalogTests(unittest.TestCase):
    def test_pinned_catalog(self):
        self.assertEqual(set(download.OPTIONAL_MODELS), {"distil-large-v3.5", "large-v3-turbo"})
        for spec in download.OPTIONAL_MODELS.values():
            with self.subTest(model=spec.name):
                self.assertEqual(len(spec.revision), 40)
                self.assertGreater(spec.total_bytes, 1_000_000_000)
                self.assertLess(spec.total_bytes, 2_000_000_000)
                self.assertTrue({"config.json", "tokenizer.json", "vocabulary.json", "model.bin", "README.md"}
                                <= {item.filename for item in spec.files})
                self.assertTrue(all(len(item.sha256) == 64 and item.size > 0 for item in spec.files))

    def test_per_user_optional_and_bundled_paths(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"LOCALAPPDATA": directory}):
            path = download.model_path(NAME)
            self.assertEqual(path, Path(directory) / "LessonScribeCommercial" / "models" / NAME)
            self.assertFalse(download.model_ready(NAME))
            self.assertFalse(path.parent.exists())
            self.assertEqual(download.model_path("small.en"), download.ROOT / "models" / "small.en")
            with self.assertRaises(ValueError):
                download.model_path("../escape")
            with self.assertRaises(download.ModelDownloadError):
                download.download_model("small.en")


class ModelInstallTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name) / "models"
        self.target = self.root / NAME
        self.requests = []
        self.responses = {}
        self.catalog = patch.dict(download.OPTIONAL_MODELS, {NAME: SPEC})
        self.catalog.start()
        self.addCleanup(self.catalog.stop)
        self.location = patch.object(download, "_optional_root", return_value=self.root)
        self.location.start()
        self.addCleanup(self.location.stop)
        self.network = patch.object(download, "_client", side_effect=self.client)
        self.network.start()
        self.addCleanup(self.network.stop)

    def handler(self, request):
        self.requests.append(request)
        part = request.url.path.rsplit("/", 1)[-1]
        if part in self.responses:
            return self.responses[part](request)
        if part not in CONTENTS:
            return httpx.Response(404)
        return httpx.Response(200, content=CONTENTS[part])

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.handler), follow_redirects=False)

    def assert_no_stages(self):
        if self.root.exists():
            self.assertFalse(any(item.is_dir() and item.name.startswith(".download-") for item in self.root.iterdir()))

    def test_installs_verified_files_and_reports_actual_bytes(self):
        progress = []
        self.responses["model.bin"] = lambda request: (
            httpx.Response(302, headers={"Location": "https://cas-bridge.xethub.hf.co/fixture/model.bin"})
            if request.url.host == "huggingface.co" else httpx.Response(200, content=CONTENTS["model.bin"])
        )
        result = download.download_model(NAME, progress=lambda current, total: progress.append((current, total)))
        self.assertEqual(result, self.target)
        self.assertTrue(download.model_ready(NAME))
        for filename, contents in CONTENTS.items():
            self.assertEqual((result / filename).read_bytes(), contents)
        self.assertTrue((result / "LICENSE.txt").is_file())
        self.assertIn("MIT", (result / "MODEL-NOTICE.txt").read_text(encoding="utf-8"))
        self.assertEqual(progress[0], (0, SPEC.total_bytes))
        self.assertEqual(progress[-1], (SPEC.total_bytes, SPEC.total_bytes))
        self.assertEqual(sorted(progress), progress)
        self.assertIn("cas-bridge.xethub.hf.co", {q.url.host for q in self.requests})
        self.assertTrue(all(request.headers.get("authorization") is None for request in self.requests))
        self.assert_no_stages()
        count = len(self.requests)
        self.assertEqual(download.download_model(NAME), result)
        self.assertEqual(len(self.requests), count, "ready model must never redownload")

    def test_wrong_hash_truncated_and_excess_bytes_never_activate(self):
        for data in (b"x" * len(CONTENTS["model.bin"]), b"short", CONTENTS["model.bin"] + b"!"):
            with self.subTest(content=data):
                self.responses["model.bin"] = lambda _, data=data: httpx.Response(200, content=data)
                with self.assertRaises(download.ModelDownloadError):
                    download.download_model(NAME)
                self.assertFalse(download.model_ready(NAME))
                self.assertFalse(self.target.exists())
                self.assert_no_stages()

    def test_cancellation_at_start_and_during_download_is_clean(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(download.ModelDownloadCancelled):
            download.download_model(NAME, cancel=event)
        self.assertFalse(self.root.exists())
        event.clear()

        def progress(current, _):
            if current:
                event.set()

        with self.assertRaises(download.ModelDownloadCancelled):
            download.download_model(NAME, progress=progress, cancel=event)
        self.assertFalse(self.target.exists())
        self.assert_no_stages()

    def test_mirror_is_opt_in_and_cannot_redirect_to_arbitrary_host(self):
        self.responses["model.bin"] = lambda _: httpx.Response(302, headers={"Location": "http://127.0.0.1:445/test"})
        with self.assertRaisesRegex(download.ModelDownloadError, "异常跳转"):
            download.download_model(NAME)
        self.assertNotIn("127.0.0.1", [request.url.host for request in self.requests])
        self.assertTrue(all(request.url.host == "huggingface.co" for request in self.requests))
        self.assert_no_stages()
        self.requests.clear()
        self.responses.clear()
        download.download_model(NAME, mirror=True)
        self.assertTrue(download.model_ready(NAME))
        self.assertTrue(all(request.url.host == "hf-mirror.com" for request in self.requests))

    def test_invalid_previous_model_is_preserved_not_removed(self):
        self.target.mkdir(parents=True)
        (self.target / "old-private-file.txt").write_text("retain", encoding="utf-8")
        self.responses["model.bin"] = lambda _: httpx.Response(500)
        with self.assertRaises(download.ModelDownloadError):
            download.download_model(NAME)
        self.assertTrue((self.target / "old-private-file.txt").exists())
        self.assertFalse(download.model_ready(NAME))
        self.responses.clear()
        download.download_model(NAME)
        self.assertTrue(download.model_ready(NAME))
        backups = list(self.root.glob(".previous-" + NAME + "-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "old-private-file.txt").read_text(encoding="utf-8"), "retain")

    def test_marker_rejects_changed_or_missing_artifacts(self):
        download.download_model(NAME)
        marker = self.target / ".lessonscribe-model.json"
        metadata = json.loads(marker.read_text(encoding="utf-8"))
        path = self.target / "model.bin"
        path.write_bytes(b"x" * len(CONTENTS["model.bin"]))
        original_mtime = metadata["files"]["model.bin"]["mtime_ns"]
        os.utime(path, ns=(original_mtime + 2_000_000_000, original_mtime + 2_000_000_000))
        self.assertFalse(download.model_ready(NAME))

    def test_reports_disk_space_and_concurrent_lock_before_network_request(self):
        with patch.object(download.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(download.ModelDownloadError, "磁盘空间不足"):
                download.download_model(NAME)
        self.assertFalse(self.requests)
        held = download._LOCKS[NAME]
        self.assertTrue(held.acquire(blocking=False))
        try:
            with self.assertRaisesRegex(download.ModelDownloadError, "正在另一个下载任务"):
                download.download_model(NAME)
        finally:
            held.release()
        self.assertFalse(self.requests)
        self.assert_no_stages()


if __name__ == "__main__":
    unittest.main()
