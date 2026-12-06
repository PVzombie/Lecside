"""Mocked official Doubao protocol tests; never call a cloud service."""

import gzip
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID
import wave

from lesson_scribe import api_key, doubao_asr as asr
from lesson_scribe.openai_transcribe import CloudTranscriptionError


_KEY = "example-test-key-only"


def _wav(pcm, *, rate=16000, channels=1):
    out = io.BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(pcm)
    return out.getvalue()


def _reply(body, *, flags=1, sequence=1, compressed=True):
    payload = json.dumps(body).encode("utf-8")
    if compressed:
        payload = gzip.compress(payload)
    header = bytes((0x11, 0x90 | flags, 0x11 if compressed else 0x10, 0))
    if flags & 1:
        header += struct.pack(">i", sequence)
    return header + struct.pack(">I", len(payload)) + payload


def _error(code, private_message="DO NOT SHOW credentials or private speech"):
    payload = private_message.encode("utf-8")
    return b"\x11\xf0\x10\x00" + struct.pack(">II", code, len(payload)) + payload


def _payload(packet):
    size = struct.unpack(">I", packet[4:8])[0]
    assert size == len(packet) - 8
    return gzip.decompress(packet[8:])


class DoubaoASRTests(unittest.TestCase):
    def _session(self, replies, *, audio=None, topic="", keywords=()):
        client = MagicMock()
        client.__enter__.return_value = client
        client.recv.side_effect = replies
        if audio is None:
            audio = _wav(b"\x01\x00" * 3300)  # 200 ms packet + partial packet
        with patch.object(asr, "_connect", return_value=client) as connect, patch.object(asr.time, "sleep"):
            result = asr.transcribe_doubao_wav(audio, _KEY, course_topic=topic, course_keywords=keywords)
        return result, client, connect

    def test_exact_endpoint_english_headers_and_packetized_audio(self):
        pcm = bytes(range(256)) * 26
        result, client, connect = self._session([
            _reply({}), _reply({"result": {"text": "Good"}}),
            _reply({"result": {"text": "Good morning."}}, flags=3, sequence=-3),
        ], audio=_wav(pcm), topic="Agriculture", keywords=("soil", "viticulture"))
        self.assertEqual(result, "Good morning.")
        arguments = connect.call_args
        self.assertEqual(arguments.args, ("wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream",))
        options = arguments.kwargs
        self.assertEqual(options["additional_headers"]["X-Api-Key"], _KEY)
        self.assertEqual(options["additional_headers"]["X-Api-Resource-Id"], "volc.seedasr.sauc.duration")
        self.assertEqual(options["additional_headers"]["X-Api-Sequence"], "-1")
        request_id = UUID(options["additional_headers"]["X-Api-Request-Id"])
        self.assertEqual(request_id.version, 4)
        self.assertEqual(options["additional_headers"]["X-Api-Connect-Id"], str(request_id))
        self.assertIsNone(options["proxy"])
        packets = [call.args[0] for call in client.send.call_args_list]
        self.assertEqual(len(packets), 3)
        self.assertEqual(packets[0][:4], b"\x11\x10\x11\x00")
        self.assertEqual(packets[1][:4], b"\x11\x20\x01\x00")
        self.assertEqual(packets[2][:4], b"\x11\x22\x01\x00")
        config = json.loads(_payload(packets[0]))
        self.assertEqual(config["audio"], {"format": "pcm", "codec": "raw", "rate": 16000,
                                         "channel": 1, "bits": 16, "language": "en-US"})
        self.assertEqual(config["request"]["model_name"], "bigmodel")
        self.assertEqual(config["request"]["result_type"], "full")
        self.assertEqual(json.loads(config["request"]["corpus"]["context"]),
                         {"hotwords": [{"word": "soil"}, {"word": "viticulture"}]})
        self.assertNotIn("user", config)
        self.assertNotIn(_KEY, json.dumps(config))
        self.assertEqual(_payload(packets[1]), pcm[:6400])
        self.assertEqual(_payload(packets[2]), pcm[6400:])
        connect.assert_called_once()

    def test_file_input_and_final_result_after_last_ack(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "do-not-upload-my-filename.wav"
            path.write_bytes(_wav(b"\x01\x00" * 400))
            result, client, _ = self._session([
                _reply({}, flags=0, compressed=False),
                _reply({"result": {"text": "Turn"}}),
                _reply({"result": [{"text": "  Turn right.  "}]}, flags=2, compressed=False),
            ], audio=path, topic="plant science")
            self.assertEqual(result, "Turn right.")
            self.assertEqual(client.send.call_count, 2)
            config = json.loads(_payload(client.send.call_args_list[0].args[0]))
            self.assertNotIn(path.name, json.dumps(config))
            self.assertEqual(json.loads(config["request"]["corpus"]["context"]), {
                "context_type": "dialog_ctx", "context_data": [
                    {"text": "The recording is from a classroom lecture about plant science"}]
            })

    def test_native_capture_sample_rate_and_channels_are_converted(self):
        pcm = struct.pack("<hh", 1024, 1024) * 4800
        converted = asr._read_pcm(_wav(pcm, rate=48000, channels=2))
        self.assertEqual(len(converted), 3200)
        values = struct.unpack("<1600h", converted)
        self.assertGreater(max(values), 0)
        self.assertLess(abs(values[len(values) // 2] - 1024), 500)

    def test_empty_audio_and_truncated_wav_validation_happens_before_network(self):
        for data in (_wav(b""), _wav(b"\x01\x00" * 10)[:-4], b"not a wav"):
            with self.subTest(data=data), patch.object(asr, "_connect") as connect:
                with self.assertRaises(CloudTranscriptionError):
                    asr.transcribe_doubao_wav(data, _KEY)
                connect.assert_not_called()

    def test_missing_or_masked_key_is_terminal_without_network(self):
        for key in (None, "", "example****", "a b", "a\nb"):
            with self.subTest(key=key), patch.object(asr, "_connect") as connect:
                with self.assertRaises(CloudTranscriptionError) as error:
                    asr.transcribe_doubao_wav(b"audio", key)
                self.assertTrue(error.exception.terminal)
                connect.assert_not_called()

    def test_silence_final_empty_text_is_allowed(self):
        result, _, _ = self._session([
            _reply({}), _reply({}), _reply({"result": {"text": ""}}, flags=3, sequence=-3)
        ])
        self.assertEqual(result, "")

    def test_auth_and_quota_errors_pause_without_echoing_provider_body_or_retry(self):
        for code in (401, 402, 403, 404, 429, 45000001, 45000999):
            client = MagicMock()
            client.__enter__.return_value = client
            client.recv.return_value = _error(code, _KEY)
            with self.subTest(code=code), patch.object(asr, "_connect", return_value=client) as connect:
                with self.assertRaises(CloudTranscriptionError) as error:
                    asr.transcribe_doubao_wav(_wav(b"\x01\x00" * 50), _KEY)
                self.assertTrue(error.exception.terminal)
                self.assertNotIn(_KEY, str(error.exception))
                self.assertEqual(client.send.call_count, 1)
                connect.assert_called_once()

    def test_audio_error_is_nonterminal(self):
        for code in (45000002, 45000151, 45000081, 45000091, 55000000):
            with self.subTest(code=code), self.assertRaises(CloudTranscriptionError) as error:
                asr._parse_reply(_error(code))
            self.assertFalse(error.exception.terminal)
            self.assertNotIn("DO NOT SHOW", str(error.exception))

    def test_handshake_http_status_maps_to_terminal_failure(self):
        class HandshakeError(Exception):
            response = type("Response", (), {"status_code": 403})()

        with patch.object(asr, "_connect", side_effect=HandshakeError(_KEY)) as connect:
            with self.assertRaises(CloudTranscriptionError) as error:
                asr.transcribe_doubao_wav(_wav(b"\x01\x00" * 50), _KEY)
        self.assertTrue(error.exception.terminal)
        self.assertNotIn(_KEY, str(error.exception))
        connect.assert_called_once()

    def test_timeout_does_not_retry_or_return_partial_text(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.recv.side_effect = [_reply({}), _reply({"result": {"text": "part"}}), TimeoutError(_KEY)]
        with patch.object(asr, "_connect", return_value=client) as connect, patch.object(asr.time, "sleep"):
            with self.assertRaises(CloudTranscriptionError) as error:
                asr.transcribe_doubao_wav(_wav(b"\x01\x00" * 3300), _KEY)
        self.assertFalse(error.exception.terminal)
        self.assertNotIn(_KEY, str(error.exception))
        connect.assert_called_once()

    def test_response_truncation_invalid_result_and_early_final_fail(self):
        malformed = [_reply({})[:-1], "invalid text frame", b"", _reply({"result": {"text": ["not a string"]}})]
        for data in malformed:
            with self.subTest(data=data), self.assertRaises(CloudTranscriptionError):
                asr._parse_reply(data)
        with self.assertRaises(CloudTranscriptionError):
            self._session([_reply({}), _reply({"result": {"text": "premature"}}, flags=3)])
        with self.assertRaises(CloudTranscriptionError):
            self._session([_reply({}), _reply({}), _reply({}, flags=3)])

    def test_missing_dependency_is_terminal(self):
        with patch.object(asr, "_connect", side_effect=ImportError("ignored")):
            with self.assertRaises(CloudTranscriptionError) as error:
                asr.transcribe_doubao_wav(_wav(b"\x01\x00" * 50), _KEY)
        self.assertTrue(error.exception.terminal)


class DoubaoKeyTests(unittest.TestCase):
    def test_separate_dpapi_filename_and_masked_key_rejection(self):
        with patch.object(api_key, "_save_protected") as save:
            api_key.save_doubao_key(_KEY)
            save.assert_called_once_with("doubao-asr.dpapi", _KEY.encode("ascii"))
            with self.assertRaises(api_key.KeyStorageError):
                api_key.save_doubao_key("a****b")
            save.assert_called_once()

    def test_load_only_the_doubao_file_and_missing(self):
        with patch.object(api_key, "_load_protected", return_value=_KEY.encode("ascii")) as load:
            self.assertEqual(api_key.load_doubao_key(), _KEY)
            load.assert_called_once_with("doubao-asr.dpapi")
        with patch.object(api_key, "_load_protected", return_value=None):
            self.assertIsNone(api_key.load_doubao_key())
        with patch.object(api_key, "_load_protected", return_value=b"masked****"):
            with self.assertRaises(api_key.KeyStorageError):
                api_key.load_doubao_key()


if __name__ == "__main__":
    unittest.main()
