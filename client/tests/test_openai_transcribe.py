"""Use only synthetic audio and a mock HTTP transport."""

import io
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave

import httpx

from lesson_scribe import openai_transcribe as cloud


class CloudRequestTests(unittest.TestCase):
    def fake_client(self, handle):
        client_class = httpx.Client

        def mock_client(*args, **kwargs):
            self.assertFalse(kwargs["follow_redirects"])
            return client_class(*args, **kwargs, transport=httpx.MockTransport(handle))

        return patch.object(cloud.httpx, "Client", mock_client)

    def test_transcribes_through_official_endpoint_and_multipart(self):
        def handle(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(str(request.url), "https://api.openai.com/v1/audio/transcriptions")
            self.assertEqual(request.headers["authorization"], "Bearer fake-key-for-test")
            self.assertIn("multipart/form-data", request.headers["content-type"])
            body = request.read()
            self.assertIn(b'name="model"\r\n\r\ngpt-transcribe', body)
            self.assertIn(b'name="languages[]"\r\n\r\nen', body)
            self.assertNotIn(b'name="prompt"', body)
            self.assertNotIn(b'name="keywords[]"', body)
            self.assertIn(b'name="file"; filename="audio.wav"', body)
            self.assertIn(b"synthetic-wave-test", body)
            return httpx.Response(200, json={"text": "  This is a test.  ", "languages": [{"code": "en"}]})

        with self.fake_client(handle):
            self.assertEqual(cloud.transcribe_wav(b"synthetic-wave-test", "fake-key-for-test"),
                             "This is a test.")

    def test_course_hints_use_repeated_multipart_fields_for_wav_and_file(self):
        def handle(request):
            body = request.read()
            self.assertIn(b'name="languages[]"\r\n\r\nen', body)
            self.assertIn(b'name="prompt"\r\n\r\nThe recording is from a classroom lecture about soil science.', body)
            self.assertEqual(body.count(b'name="keywords[]"'), 2)
            self.assertIn(b'name="keywords[]"\r\n\r\ncation exchange capacity\r\n', body)
            self.assertIn(b'name="keywords[]"\r\n\r\npedogenesis\r\n', body)
            return httpx.Response(200, json={"text": "Soil development."})

        hints = {"course_topic": " soil science ",
                 "course_keywords": ("cation exchange capacity ", "", "pedogenesis")}
        with self.fake_client(handle), tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "lecture.wav"
            source.write_bytes(b"synthetic-wave-test")
            self.assertEqual(cloud.transcribe_file(source, "fake-key-for-test", **hints),
                             "Soil development.")
            self.assertEqual(cloud.transcribe_wav(b"synthetic-wave-test", "fake-key-for-test", **hints),
                             "Soil development.")

    def test_invalid_course_keyword_is_not_uploaded(self):
        with patch.object(cloud.httpx, "Client") as client:
            with self.assertRaisesRegex(cloud.CloudTranscriptionError, "课程术语"):
                cloud.transcribe_wav(b"synthetic-audio", "fake-key-for-test",
                                     course_keywords=("redox\npotential",))
        client.assert_not_called()

    def test_file_upload_uses_a_generic_filename(self):
        def handle(request):
            data = request.read()
            self.assertIn(b'filename="audio.wav"', data)
            self.assertIn(b"synthetic-file-test", data)
            self.assertNotIn(b"private-local-name", data)
            return httpx.Response(200, json={"text": ""})

        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "private-local-name.wav"
            audio.write_bytes(b"synthetic-file-test")
            with self.fake_client(handle):
                self.assertEqual(cloud.transcribe_file(audio, "fake-key-for-test"), "")

    def test_auth_and_quota_errors_are_terminal_and_safe(self):
        for status, code, terminal in ((401, "invalid_api_key", True),
                                       (429, "insufficient_quota", True),
                                       (429, "rate_limit_exceeded", False)):
            with self.subTest(status=status, code=code):
                def handle(_request):
                    return httpx.Response(status, json={"error": {
                        "code": code, "message": "fake-key-for-test raw upstream body"}})

                with self.fake_client(handle), self.assertRaises(cloud.CloudTranscriptionError) as caught:
                    cloud.transcribe_wav(b"synthetic-audio", "fake-key-for-test")
                self.assertEqual(caught.exception.terminal, terminal)
                self.assertNotIn("fake-key-for-test", str(caught.exception))
                self.assertNotIn("raw upstream body", str(caught.exception))

    def test_redirect_is_not_followed(self):
        hosts = []

        def handle(request):
            hosts.append(request.url.host)
            return httpx.Response(307, headers={"Location": "https://example.invalid/audio"})

        with self.fake_client(handle), self.assertRaises(cloud.CloudTranscriptionError) as caught:
            cloud.transcribe_wav(b"synthetic-audio", "fake-key-for-test")
        self.assertTrue(caught.exception.terminal)
        self.assertEqual(hosts, ["api.openai.com"])

    def test_oversized_chunk_is_not_sent(self):
        with patch.object(cloud, "_MAX_BYTES", 4), patch.object(cloud.httpx, "Client") as client:
            with self.assertRaises(cloud.CloudTranscriptionError):
                cloud.transcribe_wav(b"12345", "fake-key-for-test")
        client.assert_not_called()


class CloudChunkTests(unittest.TestCase):
    def test_stereo_source_is_resampled_and_final_partial_chunk_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.wav"
            with wave.open(str(path), "wb") as audio:
                audio.setnchannels(2)
                audio.setsampwidth(2)
                audio.setframerate(44_100)
                audio.writeframes(struct.pack("<hh", 1200, 1200) * 55_125)
            chunks = list(cloud.iter_wav_chunks(path, 0.5))

        self.assertEqual([(start, end) for _, start, end in chunks],
                         [(0.0, 0.5), (0.5, 1.0), (1.0, 1.25)])
        for (content, _, _), frames in zip(chunks, (8000, 8000, 4000)):
            with wave.open(io.BytesIO(content), "rb") as audio:
                self.assertEqual(audio.getnchannels(), 1)
                self.assertEqual(audio.getsampwidth(), 2)
                self.assertEqual(audio.getframerate(), 16_000)
                self.assertEqual(audio.getnframes(), frames)
                self.assertEqual(len(audio.readframes(frames)), frames * 2)


if __name__ == "__main__":
    unittest.main()
