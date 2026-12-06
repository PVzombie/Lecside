"""Offline regressions for precise gap recovery and capture-health indicators."""
import json
import os
from pathlib import Path
import queue
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave

from lesson_scribe import engine, gap_retry
from lesson_scribe.audio import AudioHealthMonitor
from lesson_scribe.transcript import TranscriptLine, Word


def wav(path, blocks):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 1000, 0, "NONE", "not compressed"))
        for value in blocks:
            out.writeframes(struct.pack("<h", value) * 1000)


def pcm_values(path):
    with wave.open(str(path), "rb") as source:
        return struct.unpack("<" + "h" * source.getnframes(), source.readframes(source.getnframes()))


class GapRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        # Local-model tests mock recognition and need no real model weights.
        install = self.root / "mock_install"
        model_dir = install / "models" / "small.en"
        model_dir.mkdir(parents=True)
        for filename in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
            (model_dir / filename).touch()
        model_root = patch.object(engine, "ROOT", install)
        model_root.start()
        self.addCleanup(model_root.stop)
        self.events = queue.Queue()
        self.audio = self.root / "recording.wav"
        wav(self.audio, [10, 20, 30, 40, 50, 60])
        self.audio_before = self.audio.read_bytes()
        self.metadata = {"kind": "class", "model": engine.CLOUD_MODEL,
                         "chunk_seconds": 2, "pause_seconds": 1.0}
        self.write_metadata()
        transcript = engine.SessionTranscript(self.root, interval_seconds=2, cloud=True)
        transcript.cloud_lines = [TranscriptLine(0, 2, "First.")]
        transcript.save()
        self.write_gaps([{"start": 2, "end": 6, "kind": "failed", "detail": "network"}])

    def write_metadata(self):
        (self.root / "session.json").write_text(json.dumps(self.metadata), encoding="utf-8")

    def write_gaps(self, items):
        (self.root / "transcription_gaps.json").write_text(json.dumps({"ranges": items}), encoding="utf-8")

    def gaps(self):
        return gap_retry.list_retryable_gaps(self.root)

    def read_json(self, name):
        return json.loads((self.root / name).read_text(encoding="utf-8"))

    def test_preview_is_exact_audio_and_never_changes_source(self):
        selected = self.gaps()[0]
        self.assertEqual((selected["start"], selected["end"]), (2, 4))
        preview = gap_retry.preview_gap(self.root, selected)
        self.assertEqual(pcm_values(preview), (30,) * 1000 + (40,) * 1000)
        self.assertEqual(self.audio.read_bytes(), self.audio_before)
        self.assertTrue(preview.resolve().is_relative_to(self.root.resolve()))

    def test_cloud_requires_explicit_upload_authorization(self):
        with patch.object(engine, "transcribe_file") as network:
            self.assertFalse(gap_retry.retry_gap(self.root, self.gaps()[0], self.events, api_key="dummy"))
        network.assert_not_called()
        self.assertTrue(any(k == "warning" for k, v in self.events.queue))
        self.assertEqual(list(self.events.queue)[-2:], [("retry_complete", False), ("finished", str(self.root))])
        self.assertFalse((self.root / "gap_previews").exists())

    def test_cloud_retry_only_selected_gap_and_no_duplicate_on_stale_request(self):
        selected = self.gaps()[0]
        def fake_transcribe(path, key, **options):
            self.assertEqual(pcm_values(path), (30,) * 1000 + (40,) * 1000)
            return "Recovered."
        with patch.object(engine, "transcribe_file", side_effect=fake_transcribe) as request, \
                patch.object(engine, "has_speech") as vad:
            self.assertTrue(gap_retry.retry_gap(self.root, selected, self.events,
                           api_key="synthetic", allow_upload=True))
            self.assertFalse(gap_retry.retry_gap(self.root, selected, self.events,
                           api_key="synthetic", allow_upload=True))
        request.assert_called_once()
        vad.assert_not_called()
        transcript = self.read_json("transcript.json")
        self.assertEqual([(x["start"], x["end"], x["text"]) for x in transcript["lines"]],
                         [(0, 2, "First."), (2, 4, "Recovered.")])
        self.assertEqual([(g["start"], g["end"]) for g in self.gaps()], [(4, 6)])
        self.assertEqual(self.audio.read_bytes(), self.audio_before)
        backups = list(self.root.glob("gap_retry_backup_*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "transcript.txt").read_text(encoding="utf-8"), "First.\n")
        self.assertNotIn("synthetic", (backups[0] / "retry_request.json").read_text(encoding="utf-8"))

    def test_local_fallback_for_cloud_retains_window_identity(self):
        selected = self.gaps()[-1]
        with patch.object(engine, "load_model", return_value=object()), \
                patch.object(engine, "recognize", return_value=[Word(4.1, 4.5, "Found.")]) as local:
            self.assertTrue(gap_retry.retry_gap(self.root, selected, self.events, model_name="small.en"))
        self.assertTrue(local.call_args.kwargs["manual_retry"])
        self.assertEqual([item["key"] for item in self.read_json("cards.json")], [0, 2])
        self.assertEqual([(g["start"], g["end"]) for g in self.gaps()], [(2, 4)])

    def test_optional_local_fallback_for_cloud_uses_ready_user_model(self):
        selected = self.gaps()[-1]
        model = "distil-large-v3.5"
        with patch.object(engine.model_download, "model_ready", return_value=True) as ready, \
                patch.object(engine, "load_model", return_value=object()) as load, \
                patch.object(engine, "recognize", return_value=[Word(4.1, 4.5, "Recovered.")]), \
                patch.object(engine.model_download, "download_model") as download:
            self.assertTrue(gap_retry.retry_gap(self.root, selected, self.events, model_name=model))
        ready.assert_called_with(model)
        load.assert_called_once_with(model)
        download.assert_not_called()
        self.assertEqual([item["key"] for item in self.read_json("cards.json")], [0, 2])
        self.assertEqual([(g["start"], g["end"]) for g in self.gaps()], [(2, 4)])

    def test_uninstalled_optional_model_keeps_gap_and_original_untouched(self):
        selected = self.gaps()[0]
        snapshot = {f.name: f.read_bytes() for f in self.root.iterdir() if f.is_file()}
        with patch.object(engine.model_download, "model_ready", return_value=False), \
                patch.object(engine, "load_model") as load, \
                patch.object(engine.model_download, "download_model") as download:
            self.assertFalse(gap_retry.retry_gap(self.root, selected, self.events,
                                               model_name="large-v3-turbo"))
        load.assert_not_called()
        download.assert_not_called()
        self.assertTrue(any(name == "warning" and "尚未下载完成" in value for name, value in self.events.queue))
        self.assertEqual({f.name: f.read_bytes() for f in self.root.iterdir() if f.is_file()}, snapshot)

    def test_doubao_gap_retry_requires_upload_and_uses_selected_clip_only(self):
        self.metadata["model"] = engine.DOUBAO_MODEL
        self.write_metadata()
        selected = self.gaps()[0]
        def fake_voice(path, key, **kwargs):
            self.assertEqual(pcm_values(path), (30,) * 1000 + (40,) * 1000)
            return "Recovered voice."
        with patch.object(engine, "transcribe_doubao_wav", side_effect=fake_voice) as request, \
                patch.object(engine, "transcribe_file") as other, \
                patch.object(engine, "has_speech") as vad:
            self.assertFalse(gap_retry.retry_gap(self.root, selected, self.events, api_key="dummy"))
            request.assert_not_called()
            self.assertTrue(gap_retry.retry_gap(self.root, selected, self.events,
                                               api_key="dummy", allow_upload=True))
        request.assert_called_once()
        other.assert_not_called()
        vad.assert_not_called()
        self.assertEqual(self.read_json("transcript.json")["words"], [])
        self.assertEqual([(x["start"], x["end"], x["text"]) for x in self.read_json("transcript.json")["lines"]],
                         [(0, 2, "First."), (2, 4, "Recovered voice.")])
        self.assertEqual(self.audio.read_bytes(), self.audio_before)

    def test_existing_text_overlap_and_conflict_only_allow_preview(self):
        self.write_gaps([{"start": 0, "end": 2, "kind": "failed", "detail": ""},
                         {"start": 2, "end": 4, "kind": "overlap_conflict", "detail": "not/now"}])
        for entry in self.gaps():
            self.assertTrue(entry["previewable"])
            self.assertFalse(entry["retryable"])
            self.assertFalse(entry["reviewable"])
            with patch.object(engine, "transcribe_file") as network:
                self.assertFalse(gap_retry.retry_gap(self.root, entry, self.events,
                                                   api_key="dummy", allow_upload=True))
            network.assert_not_called()

    def local_conflict(self):
        self.metadata["model"] = "small.en"
        self.write_metadata()
        local = engine.SessionTranscript(self.root, interval_seconds=2, cloud=False)
        local.words = [Word(.5, 1, "Earlier."), Word(1.6, 2.1, "Previous"),
                       Word(2.35, 2.6, " wrong"), Word(3.0, 3.4, " text"),
                       Word(3.9, 4.3, "Following."), Word(5.1, 5.4, "Later.")]
        local.save()
        self.write_gaps([{"start": 2, "end": 6, "kind": "overlap_conflict", "detail": "seam"},
                         {"start": 2, "end": 4, "kind": "overlap_conflict", "detail": "another conflict"},
                         {"start": 3, "end": 4, "kind": "failed", "detail": "unreviewed"}])
        return self.gaps()[0]

    def prepare_local_conflict(self, selected):
        def recognize(model, clip, offset, **kwargs):
            # One second of local context on either side, no broad reprocessing.
            self.assertEqual(offset, 1.0)
            self.assertEqual(pcm_values(clip), (20,) * 1000 + (30,) * 1000 + (40,) * 1000 + (50,) * 1000)
            self.assertTrue(kwargs["manual_retry"])
            return [Word(1.6, 2.1, "Previous"), Word(1.95, 2.35, " corrected"),
                    Word(3.2, 3.6, " words"), Word(3.9, 4.3, "Following."),
                    Word(4.6, 4.9, "outside")]
        with patch.object(engine, "load_model", return_value=object()), \
                patch.object(engine, "recognize", side_effect=recognize), \
                patch.object(engine, "transcribe_file") as network:
            review = gap_retry.prepare_conflict_review(self.root, selected)
        network.assert_not_called()
        return review

    def test_local_conflict_previews_candidate_then_explicitly_replaces_only_selected_words(self):
        selected = self.local_conflict()
        self.assertTrue(selected["previewable"])
        self.assertTrue(selected["reviewable"])
        self.assertFalse(selected["retryable"])
        snapshot = {name: (self.root / name).read_bytes() for name in gap_retry._EXPORTS}
        review = self.prepare_local_conflict(selected)
        self.assertEqual((review.start, review.end), (2, 4))
        self.assertEqual(review.previous_text, "wrong text")
        self.assertEqual(review.candidate_text, "corrected words")
        self.assertEqual({name: (self.root / name).read_bytes() for name in snapshot}, snapshot)
        self.assertEqual(list(self.root.glob("gap_retry_backup_*")), [])
        self.assertEqual(self.audio.read_bytes(), self.audio_before)

        self.assertTrue(gap_retry.apply_conflict_review(review, self.events))
        self.assertEqual(self.read_json("transcript.json")["words"], [
            {"start": .5, "end": 1, "text": "Earlier."},
            {"start": 1.6, "end": 2.1, "text": "Previous"},
            {"start": 2.1, "end": 2.35, "text": " corrected"},
            {"start": 3.2, "end": 3.6, "text": " words"},
            {"start": 3.9, "end": 4.3, "text": "Following."},
            {"start": 5.1, "end": 5.4, "text": "Later."},
        ])
        self.assertEqual(self.read_json("transcription_gaps.json")["ranges"], [
            {"start": 4, "end": 6, "kind": "overlap_conflict", "detail": "seam"},
            {"start": 2, "end": 4, "kind": "overlap_conflict", "detail": "another conflict"},
            {"start": 3, "end": 4, "kind": "failed", "detail": "unreviewed"},
        ])
        backups = list(self.root.glob("gap_retry_backup_*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual({name: (backups[0] / name).read_bytes() for name in snapshot}, snapshot)
        self.assertEqual(self.audio.read_bytes(), self.audio_before)
        self.assertEqual(list(self.events.queue)[-2:], [("retry_complete", True), ("finished", str(self.root))])

    def test_correction_invalidates_affected_exports_and_late_ai_replies(self):
        from lesson_scribe import classroom_notes as notes, companion
        selected = self.local_conflict()
        cards = notes.saved_cards(self.root)
        route = companion.Route("local", None)
        good = companion.Job(self.root, route, cards[0], cards[0].text)
        changed = companion.Job(self.root, route, cards[1], cards[1].text)
        for job, text in ((good, "保留的译文"), (changed, "错误旧译文")):
            self.assertTrue(companion.save_translation(job, text))
        old_stage = notes.stage_checkpoint(cards, 0, 600)
        old_final = notes.final_checkpoint(self.root, cards)
        notes.save_checkpoint(self.root, old_stage, "旧阶段笔记", companion._atomic_text)
        notes.save_checkpoint(self.root, old_final, "旧课堂总结", companion._atomic_text)
        review = self.prepare_local_conflict(selected)
        self.assertTrue(gap_retry.apply_conflict_review(review, self.events))
        kept = (self.root / "translation_zh.txt").read_text("utf-8")
        self.assertIn("保留的译文", kept)
        self.assertNotIn("错误旧译文", kept)
        self.assertTrue(notes.notes_records(self.root)["0"]["stale"])
        self.assertIn("旧笔记", (self.root / notes.NOTES_FILE).read_text("utf-8"))
        self.assertIn("【旧版课堂总结】", (self.root / notes.SUMMARY_FILE).read_text("utf-8"))
        self.assertFalse(companion.save_translation(changed, "迟到旧译文"))
        for note in (old_stage, old_final):
            with self.assertRaises(notes.OutdatedClassroomSource):
                notes.save_checkpoint(self.root, note, "迟到旧总结", companion._atomic_text)
        updated = notes.final_checkpoint(self.root, notes.saved_cards(self.root))
        self.assertIn("corrected words", updated.text)
        self.assertNotIn("旧阶段笔记", updated.text)
        notes.save_checkpoint(self.root, updated, "更新后的总结", companion._atomic_text)
        self.assertEqual((self.root / notes.SUMMARY_FILE).read_text("utf-8"), "更新后的总结\n")

    def test_locked_translation_export_keeps_index_and_repairs_legacy_text_on_next_correction(self):
        from lesson_scribe import classroom_notes as notes, companion
        selected = self.local_conflict()
        card = notes.saved_cards(self.root)[0]
        job = companion.Job(self.root, companion.Route("local", None), card, card.text)
        self.assertTrue(companion.save_translation(job, "当前译文"))
        index = self.root / "translations.json"
        exported = self.root / "translation_zh.txt"
        before = index.read_bytes(), exported.read_bytes()
        write = companion._atomic_text

        def locked(path, text):
            if path == exported:
                raise PermissionError("synthetic locked translation")
            write(path, text)

        with patch.object(companion, "_atomic_text", side_effect=locked):
            with self.assertRaises(PermissionError):
                companion.save_translation(job, "写入失败的译文")
        self.assertEqual((index.read_bytes(), exported.read_bytes()), before)

        exported.write_bytes(bytes([255, 254, 255]))
        repaired = companion.revised_companion_exports(self.root, notes.saved_cards(self.root), 2, 4)
        self.assertEqual(repaired["translation_zh.txt"], companion._translation_text(companion.read_translations(self.root)))
        exported.write_text("早期版本残留的旧译文", encoding="utf-8")
        review = self.prepare_local_conflict(selected)
        self.assertTrue(gap_retry.apply_conflict_review(review, self.events))
        self.assertEqual((index.read_bytes(), exported.read_bytes()), before)

    def test_locked_summary_rolls_back_prepared_note_changes(self):
        from lesson_scribe import classroom_notes as notes, companion
        selected = self.local_conflict()
        cards = notes.saved_cards(self.root)
        notes.save_checkpoint(self.root, notes.stage_checkpoint(cards, 0, 600), "原笔记", companion._atomic_text)
        notes.save_checkpoint(self.root, notes.final_checkpoint(self.root, cards), "原总结", companion._atomic_text)
        names = (*gap_retry._EXPORTS, notes.SUMMARY_FILE, notes.NOTES_FILE, notes.RECORDS_FILE)
        original = {name: (self.root / name).read_bytes() for name in names}
        review = self.prepare_local_conflict(selected)
        replace = os.replace
        def locked(source, dest):
            if Path(dest) == self.root / notes.SUMMARY_FILE:
                raise PermissionError("synthetic locked summary")
            return replace(source, dest)
        with patch.object(gap_retry.os, "replace", side_effect=locked):
            self.assertFalse(gap_retry.apply_conflict_review(review, self.events))
        self.assertEqual(original, {name: (self.root / name).read_bytes() for name in names})

    def test_conflict_review_rejects_if_any_export_changes_after_preview(self):
        selected = self.local_conflict()
        review = self.prepare_local_conflict(selected)
        (self.root / "transcript.txt").write_text("Manually edited.", encoding="utf-8")
        snapshot = {name: (self.root / name).read_bytes() for name in gap_retry._EXPORTS}
        self.assertFalse(gap_retry.apply_conflict_review(review, self.events))
        self.assertEqual({name: (self.root / name).read_bytes() for name in snapshot}, snapshot)
        self.assertEqual(list(self.events.queue)[-2:], [("retry_complete", False), ("finished", str(self.root))])

    def test_conflict_review_rejects_if_original_audio_is_gone_by_confirmation(self):
        selected = self.local_conflict()
        review = self.prepare_local_conflict(selected)
        self.audio.unlink()
        snapshot = {name: (self.root / name).read_bytes() for name in gap_retry._EXPORTS}
        self.assertFalse(gap_retry.apply_conflict_review(review, self.events))
        self.assertEqual({name: (self.root / name).read_bytes() for name in snapshot}, snapshot)

    def test_conflict_empty_candidate_cannot_erase_original(self):
        selected = self.local_conflict()
        snapshot = {name: (self.root / name).read_bytes() for name in gap_retry._EXPORTS}
        with patch.object(engine, "load_model", return_value=object()), \
                patch.object(engine, "recognize", return_value=[Word(4.5, 4.8, "outside")]):
            with self.assertRaisesRegex(ValueError, "未识别到文字"):
                gap_retry.prepare_conflict_review(self.root, selected)
        self.assertEqual({name: (self.root / name).read_bytes() for name in snapshot}, snapshot)

    def test_conflict_review_never_accepts_cloud_or_automatic_overwrite(self):
        selected = self.local_conflict()
        with patch.object(engine, "transcribe_file") as network, patch.object(engine, "load_model") as local:
            with self.assertRaisesRegex(ValueError, "仅支持本机"):
                gap_retry.prepare_conflict_review(self.root, selected, model_name=engine.CLOUD_MODEL)
            self.assertFalse(gap_retry.retry_gap(self.root, selected, self.events, model_name="small.en"))
        network.assert_not_called()
        local.assert_not_called()

    def test_conflict_review_rolls_back_partial_export_failure(self):
        selected = self.local_conflict()
        review = self.prepare_local_conflict(selected)
        snapshot = {name: (self.root / name).read_bytes() for name in gap_retry._EXPORTS}
        original = os.replace
        def fail_once(source, dest, *args, **kwargs):
            if Path(dest) == self.root / "transcript.json":
                raise PermissionError("simulated locked file")
            return original(source, dest, *args, **kwargs)
        with patch.object(gap_retry.os, "replace", side_effect=fail_once):
            self.assertFalse(gap_retry.apply_conflict_review(review, self.events))
        self.assertEqual({name: (self.root / name).read_bytes() for name in snapshot}, snapshot)

    def test_failure_does_not_change_any_original_export(self):
        snapshot = {f.name: f.read_bytes() for f in self.root.iterdir() if f.is_file()}
        with patch.object(engine, "transcribe_file", return_value=""):
            self.assertFalse(gap_retry.retry_gap(self.root, self.gaps()[0], self.events,
                                                api_key="synthetic", allow_upload=True))
        self.assertEqual({name: (self.root / name).read_bytes() for name in snapshot}, snapshot)

    def test_partial_export_replace_failure_rolls_back(self):
        snapshot = {f.name: f.read_bytes() for f in self.root.iterdir() if f.is_file()}
        retry = self.gaps()[0]
        original = os.replace
        def fail_once(source, dest, *args, **kwargs):
            if Path(dest) == self.root / "transcript.json":
                raise PermissionError("simulated locked file")
            return original(source, dest, *args, **kwargs)
        with patch.object(engine, "transcribe_file", return_value="Recovered."), \
                patch.object(gap_retry.os, "replace", side_effect=fail_once):
            self.assertFalse(gap_retry.retry_gap(self.root, retry, self.events,
                                                api_key="synthetic", allow_upload=True))
        self.assertEqual({name: (self.root / name).read_bytes() for name in snapshot}, snapshot)

    def test_legacy_warning_ranges_and_terminal_remainder(self):
        (self.root / "transcription_gaps.json").unlink()
        (self.root / "warnings.txt").write_text("2–4 秒未返回英文文本，录音已保留。", encoding="utf-8")
        self.assertEqual([(g["start"], g["end"], g["kind"]) for g in self.gaps()],
                         [(2, 4, "empty_result")])
        self.write_gaps([{"start": 2, "end": None, "kind": "halted", "detail": "quota"}])
        self.assertEqual([(g["start"], g["end"]) for g in self.gaps()], [(2, 4), (4, 6)])

    def test_cloud_session_local_retry_resolves_only_last_remaining_interval(self):
        self.write_gaps([{"start": 2, "end": 4, "kind": "failed", "detail": "network"}])
        with patch.object(engine, "load_model", return_value=object()), \
                patch.object(engine, "recognize", return_value=[Word(2.1, 2.5, "Recovered.")]):
            self.assertTrue(gap_retry.retry_gap(self.root, self.gaps()[0], self.events, model_name="small.en"))
        self.assertEqual(self.gaps(), [])
        self.assertEqual(self.read_json("transcription_gaps.json"), {"ranges": []})
        self.assertIn(("asr_gap", ""), self.events.queue)
        self.assertTrue(self.audio.is_file())

    def test_existing_local_words_remain_and_retry_adds_precise_timestamps(self):
        self.metadata["model"] = "small.en"
        self.write_metadata()
        local = engine.SessionTranscript(self.root, interval_seconds=2, cloud=False)
        local.words = [Word(.5, 1, "Original.")]
        local.save()
        selected = self.gaps()[0]
        with patch.object(engine, "load_model", return_value=object()), \
                patch.object(engine, "recognize", return_value=[
                    Word(1.9, 2.3, " New"), Word(3.7, 4.0, " word."),
                    Word(4.5, 4.8, "outside")]):
            self.assertTrue(gap_retry.retry_gap(self.root, selected, self.events))
        self.assertEqual(self.read_json("transcript.json")["words"], [
            {"start": .5, "end": 1, "text": "Original."},
            {"start": 2, "end": 2.3, "text": " New"},
            {"start": 3.7, "end": 4, "text": " word."},
        ])

    def test_failed_local_chunk_with_edge_words_retries_only_missing_audio(self):
        self.metadata.update(model="small.en", chunk_seconds=30)
        self.write_metadata()
        wav(self.audio, range(90))
        local = engine.SessionTranscript(self.root, interval_seconds=30)
        local.words = [Word(29.5, 30.2, "Before."), Word(58, 58.5, " the"),
                       Word(58.5, 58.7, " written"), Word(58.7, 59.2, " assignments."),
                       Word(59.96, 60.22, " So,"), Word(62, 63, " next.")]
        local.save()
        self.write_gaps([{"start": 30, "end": 60, "kind": "failed", "detail": ""}])
        original = self.read_json("transcript.json")
        selected = self.gaps()[0]
        self.assertTrue(selected["retryable"])
        self.assertEqual((selected["start"], selected["end"]), (30, 60))
        self.assertEqual(len(pcm_values(gap_retry.preview_gap(self.root, selected))), 30000)

        def recognize(model, clip, offset, **kwargs):
            self.assertEqual(offset, 30.2)
            self.assertEqual(pcm_values(clip), pcm_values(self.audio)[30200:58000])
            self.assertTrue(kwargs["manual_retry"])
            return [Word(29.8, 30.2, "before"), Word(31, 32, "Missing."),
                    Word(56.8, 58.1, " Recovered."), Word(58, 58.7, "duplicate")]

        with patch.object(engine, "load_model", return_value=object()), \
                patch.object(engine, "recognize", return_value=[]) as decoder:
            self.assertFalse(gap_retry.retry_gap(self.root, selected, self.events))
            self.assertTrue(self.gaps()[0]["retryable"])
            self.assertEqual(original, self.read_json("transcript.json"))
            self.assertEqual(list(self.root.glob("gap_retry_backup_*")), [])
            decoder.side_effect = recognize
            self.assertTrue(gap_retry.retry_gap(self.root, selected, self.events))
            self.assertFalse(gap_retry.retry_gap(self.root, selected, self.events))
            self.assertEqual(decoder.call_count, 2)
        updated = self.read_json("transcript.json")["words"]
        self.assertEqual(updated[:1] + updated[3:], original["words"])
        self.assertEqual([(w["text"], w["start"], w["end"]) for w in updated[1:3]],
                         [("Missing.", 31, 32), (" Recovered.", 56.8, 58)])
        backup, = self.root.glob("gap_retry_backup_*")
        self.assertEqual(json.loads((backup / "transcript.json").read_text("utf-8")), original)
        self.assertEqual(self.gaps(), [])

    def test_existing_interior_local_words_still_require_review(self):
        self.metadata.update(model="small.en", chunk_seconds=6)
        self.write_metadata()
        self.write_gaps([{"start": 0, "end": 6, "kind": "failed", "detail": ""}])
        local = engine.SessionTranscript(self.root, interval_seconds=6)
        for w in (Word(3, 3.4, "Saved."), Word(3, 3, "Saved.")):
            local.words = [w]
            local.save()
            selected = self.gaps()[0]
            self.assertTrue(selected["previewable"])
            self.assertFalse(selected["retryable"])

    def test_old_line_only_class_retains_timestamps_and_remaining_gaps_in_new_summary(self):
        from lesson_scribe import classroom_notes as notes, companion
        self.metadata["model"] = "small.en"
        self.write_metadata()
        (self.root / "cards.json").unlink()
        old_lines = [{"start": .1, "end": .4, "text": "First."},
                     {"start": .8, "end": 1.3, "text": "Second."}]
        (self.root / "transcript.json").write_text(json.dumps({"lines": old_lines}), encoding="utf-8")
        self.write_gaps([{"start": 0, "end": 2, "kind": "overlap_conflict", "detail": ""},
                         {"start": 0, "end": 2, "kind": "failed", "detail": ""},
                         {"start": 2, "end": None, "kind": "halted", "detail": ""}])
        original = notes.saved_cards(self.root)
        old_summary = notes.final_checkpoint(self.root, original)
        notes.save_checkpoint(self.root, notes.stage_checkpoint(original, 0, 600), "旧阶段", companion._atomic_text)
        notes.save_checkpoint(self.root, old_summary, "旧总结", companion._atomic_text)
        conflict, occupied, selected, _ = self.gaps()
        self.assertTrue(conflict["previewable"])
        self.assertFalse(conflict["reviewable"])
        self.assertFalse(occupied["retryable"])
        with patch.object(engine, "load_model", return_value=object()), patch.object(engine, "recognize",
                          return_value=[Word(2.1, 2.5, "Recovered.")]):
            self.assertTrue(gap_retry.retry_gap(self.root, selected, self.events))
        transcript = self.read_json("transcript.json")
        self.assertEqual(transcript["lines"], old_lines + [{"start": 2.1, "end": 2.5, "text": "Recovered."}])
        self.assertEqual(transcript["words"], [])
        self.assertEqual((self.root / "transcript.txt").read_text("utf-8"), "First.\nSecond.\nRecovered.\n")
        self.assertIn("00:00:00,800 --> 00:00:01,300", (self.root / "transcript.srt").read_text("utf-8"))
        cards = notes.saved_cards(self.root)
        self.assertEqual([c.text for c in cards], ["First.\nSecond.", "Recovered."])
        self.assertTrue(notes.notes_records(self.root)["0"]["stale"])
        self.assertIn("旧版课堂总结", (self.root / notes.SUMMARY_FILE).read_text("utf-8"))
        with self.assertRaises(notes.OutdatedClassroomSource):
            notes.save_checkpoint(self.root, old_summary, "迟到旧总结", companion._atomic_text)
        final = notes.final_checkpoint(self.root, cards)
        self.assertIn("First.\nSecond.", final.text)
        self.assertIn("Recovered.", final.text)
        self.assertIn("00:00:04 — 00:00:06（未转写）", final.text)
        self.assertNotIn("00:00:02 — 00:00:06（未转写）", final.text)
        notes.save_checkpoint(self.root, final, "新总结", companion._atomic_text)
        self.assertEqual((self.root / notes.SUMMARY_FILE).read_text("utf-8"), "新总结\n")

    def test_partial_history_with_only_display_exports_is_preview_only(self):
        (self.root / "transcript.json").unlink()
        before = {f.name: f.read_bytes() for f in self.root.iterdir() if f.is_file()}
        selected = self.gaps()[0]
        self.assertTrue(selected["previewable"])
        self.assertFalse(selected["retryable"])
        with patch.object(engine, "transcribe_file") as network:
            self.assertFalse(gap_retry.retry_gap(self.root, selected, self.events, api_key="synthetic", allow_upload=True))
        network.assert_not_called()
        self.assertEqual(before, {name: (self.root / name).read_bytes() for name in before})

    def test_concurrent_new_text_during_recognition_is_not_overwritten(self):
        selected = self.gaps()[0]
        def fake_network(path, key, **kwargs):
            local = engine.SessionTranscript(self.root, interval_seconds=2, cloud=True)
            local.cloud_lines = [TranscriptLine(0, 2, "First."),
                                 TranscriptLine(4, 6, "Concurrently saved.")]
            local.save()
            return "Recovered."
        with patch.object(engine, "transcribe_file", side_effect=fake_network):
            self.assertFalse(gap_retry.retry_gap(self.root, selected, self.events,
                                                api_key="synthetic", allow_upload=True))
        self.assertEqual([line["text"] for line in self.read_json("transcript.json")["lines"]],
                         ["First.", "Concurrently saved."])

    def test_imported_flac_preview_decodes_exact_requested_window(self):
        import av
        import numpy as np
        self.audio.unlink()
        path = self.root / "imported.flac"
        self.metadata["kind"] = "import"
        self.write_metadata()
        with av.open(str(path), "w", format="flac") as container:
            stream = container.add_stream("flac", rate=16000)
            stream.layout = "mono"
            data = np.concatenate([np.full(16000, v, dtype=np.int16)
                                   for v in (10, 20, 30, 40, 50, 60)])
            frame = av.AudioFrame.from_ndarray(data.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = 16000
            for packet in stream.encode(frame):
                container.mux(packet)
            for packet in stream.encode(None):
                container.mux(packet)
        source = path.read_bytes()
        (self.root / "source.txt").write_text(str(path.resolve()), encoding="utf-8")
        clip = gap_retry.preview_gap(self.root, self.gaps()[0])
        self.assertEqual(pcm_values(clip), (30,) * 16000 + (40,) * 16000)
        self.assertEqual(path.read_bytes(), source)

    def test_no_source_is_not_retryable(self):
        self.audio.unlink()
        self.assertTrue(all(not g["previewable"] and not g["retryable"] for g in self.gaps()))


class HealthTests(unittest.TestCase):
    def test_sustained_zero_alert_once_and_recover_with_actual_duration(self):
        monitor = AudioHealthMonitor(1000, 1)
        sample = bytes(200)
        alerts = [monitor.observe(sample) for _ in range(40)]
        self.assertEqual(sum(bool(x) for x in alerts), 1)
        self.assertIn("全零", alerts[29])
        healthy = struct.pack("<h", 1000) * 100
        updates = [monitor.observe(healthy) for _ in range(22)]
        self.assertIn("恢复", updates[19])

    def test_weak_nonzero_is_distinguished_from_digital_zero(self):
        monitor = AudioHealthMonitor(1000, 1)
        weak = struct.pack("<h", 20) * 1000
        self.assertTrue(all(monitor.observe(weak) is None for _ in range(7)))
        self.assertIn("-45 dBFS", monitor.observe(weak))

    def test_sustained_clip_not_single_peak(self):
        monitor = AudioHealthMonitor(1000, 1)
        clipped = struct.pack("<h", 32767) * 100
        self.assertTrue(all(monitor.observe(clipped) is None for _ in range(9)))
        self.assertIn("削波", monitor.observe(clipped))
        self.assertIsNone(monitor.observe(clipped))

    def test_stereo_duration_does_not_double_trigger(self):
        monitor = AudioHealthMonitor(1000, 2)
        block = bytes(2000)
        self.assertTrue(all(monitor.observe(block) is None for _ in range(5)))
        self.assertIn("全零", monitor.observe(block))


if __name__ == "__main__":
    unittest.main()
