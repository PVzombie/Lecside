"""Offline classroom-summary checks, including the recognizer's real event path."""
import json
from dataclasses import asdict
from pathlib import Path
import queue
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from lesson_scribe import classroom_notes as notes, companion, engine
from lesson_scribe.cards import TranscriptCard
from lesson_scribe.transcript import Word


class SummaryCoverageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.first = TranscriptCard(0, 0, 30, "The first topic.")

    def write(self, name, data):
        (self.folder / name).write_text(json.dumps(data), encoding="utf-8")

    def test_late_excerpt_cannot_replace_stale_label_after_omitted_words_change(self):
        first = TranscriptCard(0, 0, 30, "A" * 9500)
        last = TranscriptCard(2, 60, 90, "Z" * 9500)
        old = [first, TranscriptCard(1, 30, 60, "Due Friday."), last]
        new = [first, TranscriptCard(1, 30, 60, "Due Monday."), last]
        self.write("cards.json", [asdict(card) for card in old])
        pending = notes.stage_checkpoint(old, 0, 600, directory=self.folder)
        notes.save_checkpoint(self.folder, pending, "首次笔记", companion._atomic_text)
        self.write("cards.json", [asdict(card) for card in new])
        for name, text in notes.revised_note_exports(self.folder, new, 30, 60).items():
            companion._atomic_text(self.folder / name, text)
        replacement = notes.stage_checkpoint(new, 0, 600, directory=self.folder)
        self.assertEqual(replacement.text, pending.text)
        self.assertEqual(pending.source_digest, "")
        with self.assertRaises(notes.OutdatedClassroomSource):
            notes.save_checkpoint(self.folder, pending, "迟到的旧回复", companion._atomic_text)
        self.assertTrue(notes.notes_records(self.folder)["0"]["stale"])
        notes.save_checkpoint(self.folder, replacement, "新回复", companion._atomic_text)
        self.assertNotIn("stale", notes.notes_records(self.folder)["0"])

    def test_stage_reply_is_only_invalidated_by_changes_to_its_own_gap_window(self):
        cards = [self.first, TranscriptCard(19, 570, 600, "Last word.")]
        self.write("cards.json", [asdict(card) for card in cards])
        gap = {"start": 580, "end": None, "kind": "halted"}
        self.write("transcription_gaps.json", {"ranges": [gap]})
        worker = companion.CompanionWorker(queue.Queue())
        self.addCleanup(worker.cancel_pending)
        worker.new_session(self.folder, companion.Route("codex", Mock(), "fixture", checkpoint_enabled=True,
                                                       checkpoint_read=Mock()))
        with patch.object(worker, "_ensure_worker"):
            worker.offer(cards)
        pending = worker.queue.get_nowait().checkpoint
        self.assertTrue(pending.stage_gaps_digest)
        self.write("transcription_gaps.json", {"ranges": [dict(gap, end=600),
                {"start": 605, "end": 610, "kind": "failed"}]})
        notes.save_checkpoint(self.folder, pending, "仍有效", companion._atomic_text)
        self.write("transcription_gaps.json", {"ranges": []})
        with self.assertRaises(notes.OutdatedClassroomSource):
            notes.save_checkpoint(self.folder, pending, "旧回复", companion._atomic_text)
        self.assertEqual(notes.notes_records(self.folder)["0"]["body"], "仍有效")

    def test_legacy_saved_stage_still_participates_in_final_review(self):
        cards = [TranscriptCard(19, 570, 600, "Old final topic.")]
        self.write(notes.RECORDS_FILE, {"0": {"id": "old", "start": 0, "end": 600,
                   "source_digest": notes.digest(notes.source_text(cards)), "body": "旧版已存阶段笔记"}})
        self.assertIn("旧版已存阶段笔记", notes.final_checkpoint(self.folder, cards).text)

    def test_old_class_without_card_file_verifies_late_stage_and_final_against_saved_text(self):
        from lesson_scribe.app import _read_saved_session
        for word_times in (False, True):
            with self.subTest(word_times=word_times):
                def save_transcript(text):
                    line = {"start": 31, "end": 33, "text": text}
                    self.write("transcript.json", {"lines": [line], "words": [line] if word_times else []})
                self.write("session.json", {"kind": "class", "chunk_seconds": 30})
                save_transcript("Due Friday.")
                cards = _read_saved_session(self.folder / "transcript.json")[1]
                self.assertEqual(cards, notes.saved_cards(self.folder))
                self.assertEqual(cards[0].start, 30)
                stage = notes.stage_checkpoint(cards, 0, 600, directory=self.folder)
                final = notes.final_checkpoint(self.folder, cards)
                notes.save_checkpoint(self.folder, stage, "旧阶段", companion._atomic_text)
                notes.save_checkpoint(self.folder, final, "旧总结", companion._atomic_text)
                save_transcript("Due Monday.")
                for pending in (stage, final):
                    with self.assertRaises(notes.OutdatedClassroomSource):
                        notes.save_checkpoint(self.folder, pending, "迟到回执", companion._atomic_text)
                self.assertEqual((self.folder / notes.SUMMARY_FILE).read_text("utf-8"), "旧总结\n")
                updated = notes.final_checkpoint(self.folder, notes.saved_cards(self.folder))
                self.assertIn("Due Monday.", updated.text)
                notes.save_checkpoint(self.folder, updated, "新总结", companion._atomic_text)

    def test_old_class_with_only_failed_windows_restores_known_gaps_from_warnings(self):
        from lesson_scribe.app import _read_saved_session
        self.write("transcript.json", {"lines": []})
        (self.folder / "warnings.txt").write_text("2–4 秒未返回英文文本，录音已保留。", encoding="utf-8")
        loaded = _read_saved_session(self.folder / "transcript.json")
        self.assertEqual(loaded[:2], ([], []))
        self.assertIn("2 秒", loaded[3])
        self.assertIn("warnings.txt", loaded[3])
        self.write("transcription_gaps.json", {"ranges": []})
        self.assertIsNone(_read_saved_session(self.folder / "transcript.json"))

    def test_next_stage_keeps_older_utf8_bom_note_index(self):
        cards = [self.first, TranscriptCard(20, 600, 630, "Second topic.")]
        notes.save_checkpoint(self.folder, notes.stage_checkpoint(cards, 0, 600), "前段笔记", companion._atomic_text)
        index = self.folder / notes.RECORDS_FILE
        index.write_text(index.read_text(encoding="utf-8"), encoding="utf-8-sig")
        notes.save_checkpoint(self.folder, notes.stage_checkpoint(cards, 600, 1200), "后段笔记", companion._atomic_text)
        self.assertEqual(set(notes.notes_records(self.folder)), {"0", "600"})
        exported = (self.folder / notes.NOTES_FILE).read_text(encoding="utf-8")
        self.assertIn("前段笔记", exported)
        self.assertIn("后段笔记", exported)

    def test_locked_stage_text_rolls_back_new_or_existing_index(self):
        pending = notes.stage_checkpoint([self.first], 0, 600, directory=self.folder)
        index = self.folder / notes.RECORDS_FILE
        txt = self.folder / notes.NOTES_FILE
        def locked(path, text):
            if path == txt:
                raise PermissionError("simulated open document")
            companion._atomic_text(path, text)
        with self.assertRaises(PermissionError):
            notes.save_checkpoint(self.folder, pending, "第一个回执", locked)
        self.assertFalse(index.exists())
        self.assertFalse(txt.exists())
        notes.save_checkpoint(self.folder, pending, "先前已写好的笔记", companion._atomic_text)
        before = (index.read_bytes(), txt.read_bytes())
        with self.assertRaises(PermissionError):
            notes.save_checkpoint(self.folder, pending, "更新的回执", locked)
        self.assertEqual((index.read_bytes(), txt.read_bytes()), before)

    def test_unrelated_retry_restores_visible_stage_text_from_existing_index(self):
        pending = notes.stage_checkpoint([self.first], 0, 600, directory=self.folder)
        notes.save_checkpoint(self.folder, pending, "正确的笔记", companion._atomic_text)
        txt = self.folder / notes.NOTES_FILE
        correct = txt.read_text("utf-8")
        for previous in (None, b"OLD", b"\xff"):
            if previous is None:
                txt.unlink()
            else:
                txt.write_bytes(previous)
            repaired = notes.revised_note_exports(self.folder, [self.first], 640, 650)
            self.assertEqual(repaired, {notes.NOTES_FILE: correct})

    def test_recording_duration_and_known_gaps_accompany_the_text(self):
        self.write("session.json", {"audio_duration_seconds": 3600})
        self.write("transcription_gaps.json", {"ranges": [
            {"start": 28, "end": 30, "kind": "overlap_conflict", "detail": "PRIVATE"},
            {"start": 30, "end": None, "kind": "halted", "detail": "PRIVATE"}]})
        final = notes.final_checkpoint(self.folder, [self.first])
        self.assertEqual(final.end, 3600)
        self.assertIn("00:00:28 — 00:00:30（待核对）", final.text)
        self.assertIn("00:00:30 — 01:00:00（未转写）", final.text)
        self.assertNotIn("PRIVATE", final.text)
        self.write("transcription_gaps.json", {"ranges": []})
        updated = notes.final_checkpoint(self.folder, [self.first])
        self.assertNotEqual(updated.source_digest, final.source_digest)
        self.assertNotIn("未转写", updated.text)
        self.assertEqual(updated.end, 3600)

    def test_old_session_keeps_unknown_end_and_known_gap(self):
        self.write("transcription_gaps.json", {"ranges": [
            {"start": 1800, "end": None, "kind": "halted"}]})
        final = notes.final_checkpoint(self.folder, [self.first])
        self.assertIn("00:30:00 — 录音结束（时间未知）", final.text)
        self.assertIn("时间戳估计", final.text)
        self.assertEqual(final.end, 1800)
        self.assertIsNone(notes.final_checkpoint(self.folder, []))

    def test_old_class_duration_falls_back_to_wav_header_without_marking_silence_as_lost(self):
        with wave.open(str(self.folder / "recording.wav"), "wb") as audio:
            audio.setparams((1, 1, 100, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(7500))
        final = notes.final_checkpoint(self.folder, [self.first])
        self.assertEqual(final.end, 75)
        self.assertNotIn("估计", final.text)
        self.assertNotIn("未转写", final.text)

    def test_dense_windows_send_real_excerpts_from_across_the_class(self):
        (self.folder / "warnings.txt").write_text("37–40 秒未返回英文文本", encoding="utf-8")
        cards = [TranscriptCard(i, i * 30, (i + 1) * 30,
                 f"Topic{i}. " + "The leaves need sunlight. " * 30) for i in range(60)]
        final = notes.final_checkpoint(self.folder, cards)
        self.assertLessEqual(len(final.text), notes.MAX_SOURCE_CHARS)
        for sample in ("Topic0.", "Topic19.", "Topic20.", "Topic39.", "Topic40.", "Topic59."):
            self.assertIn(sample, final.text)
        self.assertIn("【摘录】", final.text)
        self.assertIn("00:00:37 — 00:00:40（未转写）", final.text)

    def test_sparse_class_reports_long_empty_intervals_without_calling_them_failures(self):
        self.write("session.json", {"audio_duration_seconds": 3600})
        cards = [self.first, TranscriptCard(60, 1800, 1830, "The second topic.")]
        final = notes.final_checkpoint(self.folder, cards)
        self.assertIn("00:00:30 — 00:30:00", final.text)
        self.assertIn("00:30:30 — 01:00:00", final.text)
        self.assertIn("可能含静音", final.text)
        self.assertNotIn("（未转写）", final.text)
        for card in cards:
            self.assertIn(card.text, final.text)

    def test_escaped_material_still_fits_the_real_codex_preflight_with_content(self):
        for char in ('"', "\x07"):
            cards = [TranscriptCard(i, i * 30, (i + 1) * 30,
                     f"Topic{i}. " + char * 1000) for i in range(120)]
            for note in (notes.stage_checkpoint(cards, 0, 600), notes.final_checkpoint(self.folder, cards)):
                with self.subTest(char=repr(char), kind=note.kind):
                    request = notes.summary_prompt(note)
                    size = len(subprocess.list2cmdline([request]).encode("utf-16-le")) // 2
                    self.assertLess(size, 30000)
                    self.assertIn("Topic", note.text)
            self.assertIn("【摘录】", notes.final_checkpoint(self.folder, cards).text)

    def test_cloud_quiet_or_failed_tail_publishes_ten_minute_watermark_during_class(self):
        for tail in (None, "", engine.CloudTranscriptionError("synthetic")):
            with self.subTest(tail=repr(tail)):
                jobs, events = queue.Queue(), queue.Queue()
                for start, end in [(0, 30), (570, 600), (600, 630)]:
                    jobs.put(SimpleNamespace(start=start, commit_start=start, end=end, path=Path("synthetic.wav")))
                jobs.put(None)
                responses = Mock(side_effect=["First topic.", tail, "Next topic."])
                with patch.object(engine, "_cloud_transcriber", return_value=responses), patch.object(
                        engine, "is_digital_silence", return_value=True):
                    engine.transcription_worker(jobs, events, self.folder, model_name=engine.CLOUD_MODEL,
                                                api_key="fixture", interval_seconds=30)
                snapshots = [value for event, value in events.queue if event == "cards"]
                self.assertEqual([snapshot.committed_through for snapshot in snapshots], [30, 600, 630, 630])
                self.assertEqual([card.text for card in snapshots[1]], ["First topic."])

    def test_checkpoint_waits_for_last_second_and_final_flush(self):
        def check(chunks, results, *, delayed_stop=False):
            jobs, events = queue.Queue(), queue.Queue()
            for start, end in chunks:
                jobs.put(SimpleNamespace(start=start, end=end, path=Path("synthetic.wav")))
            jobs.put(None)
            # With no lookahead result, the engine sees the stop sentinel on
            # its next blocking read and commits the final second on flush.
            peek = Mock(side_effect=queue.Empty) if delayed_stop else jobs.get_nowait
            with patch.object(engine, "load_model", return_value=object()), patch.object(
                    engine, "recognize", side_effect=results), patch.object(jobs, "get_nowait", peek):
                engine.transcription_worker(jobs, events, self.folder, interval_seconds=30)
            snapshots = [value for event, value in events.queue if event == "cards"]
            send = Mock(return_value="receipt")
            worker = companion.CompanionWorker(queue.Queue())
            self.addCleanup(worker.cancel_pending)
            worker.new_session(self.folder, companion.Route("codex", send, "fixture",
                               checkpoint_enabled=True, checkpoint_read=lambda *args: "Saved stage"))
            for snapshot in snapshots:
                worker.offer(snapshot)
            worker.queue.join()
            worker._note_queue.join()
            stages = [call.args[1] for call in send.call_args_list if "【课畔 · 阶段笔记】" in call.args[1]]
            self.assertEqual(len(stages), 1)
            self.assertIn("Homework!", stages[0])
            self.assertIn("Saved stage", notes.final_checkpoint(self.folder, snapshots[-1]).text)
            return snapshots

        boundary = [Word(572, 573, "Plants."), Word(599.4, 599.8, "Homework!")]
        snapshots = check([(570, 600), (598, 630)], [boundary, [boundary[-1], Word(602, 603, "New.")]])
        self.assertEqual(snapshots[0].committed_through, 599)
        self.assertNotIn("Homework!", snapshots[0][0].text)
        stopped = check([(570, 600)], [boundary], delayed_stop=True)
        self.assertEqual([snapshot.committed_through for snapshot in stopped], [599, 600])
