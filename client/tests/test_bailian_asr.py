"""Test the native Bailian ASR request and response without network access."""

import base64
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

import httpx

from lesson_scribe import bailian_asr as asr


_HOST = "ws-example.cn-beijing.maas.aliyuncs.com"
_URL = f"https://{_HOST}/api/v1/services/aigc/multimodal-generation/generation"
_KEY = "fake-key-for-test"


def wav_bytes(rate=48_000):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(b"\x00\x00" * 500)
    return stream.getvalue()


class BailianAsrTests(unittest.TestCase):
    def fake_client(self, handle):
        client_class = httpx.Client

        def mock_client(*args, **kwargs):
            self.assertFalse(kwargs["follow_redirects"])
            return client_class(*args, **kwargs, transport=httpx.MockTransport(handle))

        return patch.object(asr.httpx, "Client", mock_client)

    def test_normalizes_compatible_console_url_and_native_endpoint(self):
        for address in (_HOST, f"https://{_HOST}/compatible-mode/v1/", f"https://{_HOST}/api/v1", _URL):
            with self.subTest(address=address):
                self.assertEqual(asr.normalize_bailian_endpoint(address), _URL)
        for host in ("llm-example.cn-beijing.maas.aliyuncs.com", "dashscope.aliyuncs.com"):
            self.assertEqual(asr.normalize_bailian_endpoint(host), _URL.replace(_HOST, host))

    def test_rejects_official_looking_foreign_destinations(self):
        addresses = ("https://example.invalid", f"https://{_HOST}.example.invalid",
                     f"https://{_HOST}@example.invalid", f"https://user@{_HOST}",
                     f"http://{_HOST}", f"https://{_HOST}:443", f"https://{_HOST}/#tag",
                     f"https://{_HOST}/?q=x", f"https://{_HOST}/unrelated",
                     "https://ws-example.ap-southeast-1.maas.aliyuncs.com")
        for address in addresses:
            with self.subTest(address=address), self.assertRaises(asr.CloudTranscriptionError) as caught:
                asr.normalize_bailian_endpoint(address)
            self.assertTrue(caught.exception.terminal)

    def test_posts_path_or_bytes_as_wav_with_english_and_course_context(self):
        audio = wav_bytes()

        def handle(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(str(request.url), _URL)
            self.assertEqual(request.headers["authorization"], f"Bearer {_KEY}")
            self.assertEqual(request.headers["x-dashscope-sse"], "disable")
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], asr.BAILIAN_MODEL)
            self.assertEqual(payload["parameters"], {
                "format": "wav", "sample_rate": "48000", "language_hints": ["en"],
            })
            context, source = payload["input"]["messages"]
            hint = context["content"][0]
            self.assertEqual(hint["type"], "input_text")
            self.assertIn("soil science", hint["text"])
            self.assertIn("pedogenesis", hint["text"])
            self.assertEqual(len(hint["text"]), 400)
            self.assertEqual(source["role"], "user")
            content = source["content"][0]
            self.assertEqual(content["type"], "input_audio")
            prefix, data = content["input_audio"]["data"].split(",", 1)
            self.assertEqual(prefix, "data:audio/wav;base64")
            self.assertEqual(base64.b64decode(data), audio)
            self.assertNotIn(b"private-source-name", request.content)
            return httpx.Response(200, json={"output": {"text": "  Soil formation.  "}})

        with self.fake_client(handle), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private-source-name.wav"
            path.write_bytes(audio)
            for source in (path, audio):
                self.assertEqual(asr.transcribe_bailian_wav(
                    source, _KEY, _HOST, course_topic="soil science",
                    course_keywords=("pedogenesis", "chemical characteristics " * 30),
                ), "Soil formation.")

    def test_sentence_only_response_and_no_course_context(self):
        def handle(request):
            messages = json.loads(request.content)["input"]["messages"]
            self.assertEqual(len(messages), 1)
            return httpx.Response(200, json={"output": {"sentence": {"text": "Lecture."}}})

        with self.fake_client(handle):
            self.assertEqual(asr.transcribe_bailian_wav(wav_bytes(), _KEY, _HOST), "Lecture.")

    def test_reports_expected_safe_errors_without_exposing_response(self):
        cases = ((403, "AllocationQuota.FreeTierOnly", "免费额度", True),
                 (403, "Arrearage", "余额", True),
                 (401, "InvalidApiKey", "密钥", True),
                 (429, "Throttling", "太频繁", False))
        for status, code, message, terminal in cases:
            def handle(_request):
                return httpx.Response(status, json={"code": code, "message": f"private response {_KEY}"})

            with self.subTest(code=code), self.fake_client(handle):
                with self.assertRaisesRegex(asr.CloudTranscriptionError, message) as caught:
                    asr.transcribe_bailian_wav(wav_bytes(), _KEY, _HOST)
                self.assertEqual(caught.exception.terminal, terminal)
                self.assertNotIn(_KEY, str(caught.exception))
                self.assertNotIn("private response", str(caught.exception))

    def test_redirect_is_not_followed(self):
        hosts = []

        def handle(request):
            hosts.append(request.url.host)
            return httpx.Response(307, headers={"Location": "https://example.invalid/audio"})

        with self.fake_client(handle), self.assertRaisesRegex(asr.CloudTranscriptionError, "跳转"):
            asr.transcribe_bailian_wav(wav_bytes(), _KEY, _HOST)
        self.assertEqual(hosts, [_HOST])

    def test_invalid_audio_is_not_sent(self):
        with patch.object(asr.httpx, "Client") as client:
            with self.assertRaisesRegex(asr.CloudTranscriptionError, "WAV"):
                asr.transcribe_bailian_wav(b"not-a-WAV", _KEY, _HOST)
            client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
