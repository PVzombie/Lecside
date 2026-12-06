"""Card persistence/event regressions with no live audio or model."""
import json
from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lesson_scribe import companion, engine
from lesson_scribe.transcript import Word


class CardEngineTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(tempfile.gettempdir()) / "lecside-source-test-work"
        scratch.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="card-engine-test-", dir=str(scratch))
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)

    def read_cards(self):
        return json.loads((self.directory / "cards.json").read_text(encoding="utf-8"))

    def collect(self, events):
        result = []
        while not events.empty():
            result.append(events.get_nowait())
        for index, (kind, _) in enumerate(result):
            if kind == "transcript":
                self.assertEqual(result[index + 1][0], "cards")
        return result

    def worker(self, chunks, results, interval=60):
        jobs, events = queue.Queue(), queue.Queue()
        for chunk in chunks:
            start, end = chunk[:2]
            jobs.put(SimpleNamespace(start=start, end=end, final=bool(chunk[2:3] and chunk[2]),
                                     path=Path("synthetic.wav")))
        jobs.put(None)
        with patch.object(engine, "load_model", return_value=object()), \
                patch.object(engine, "recognize", side_effect=results):
            engine.transcription_worker(jobs, events, self.directory, interval_seconds=interval)
        self.assertEqual(jobs.unfinished_tasks, 0)
        return self.collect(events)

    def harness_messages(self, snapshots):
        """Exercise the actual recognition-to-desktop queue, without real sends."""
        send = Mock(return_value="synthetic-receipt")
        worker = companion.CompanionWorker(queue.Queue())
        worker.new_session(self.directory, companion.Route("harness", send, "synthetic-chat",
                                                           external_text_only=True))
        for snapshot in snapshots:
            worker.offer(snapshot)
        worker.queue.join()
        return [call.args[1] for call in send.call_args_list]

    def test_overlapped_chunks_keep_stable_cards_and_final_tail(self):
        events = self.worker([(0, 60), (58, 120)], [
            [Word(1, 1.4, "First."), Word(59.2, 59.7, "Tail.")],
            [Word(59.2, 59.7, "Tail."), Word(60.2, 60.7, "Next."),
             Word(119.2, 119.7, "End.")],
        ])
        cards = self.read_cards()
        self.assertEqual([(card["key"], card["start"], card["end"]) for card in cards],
                         [(0, 0, 60), (1, 60, 120)])
        self.assertEqual([card["text"] for card in cards], ["First.\nTail.", "Next.\nEnd."])
        snapshots = [value for kind, value in events if kind == "cards"]
        self.assertEqual([card.key for card in snapshots[0]], [0])
        self.assertEqual(snapshots[0][0].text, "First.")
        self.assertEqual([card.key for card in snapshots[-1]], [0, 1])
        self.assertEqual(snapshots[-1][1].text, "Next.\nEnd.")
        self.assertEqual(events[-1][0], "finished")

    def test_short_recording_caps_card_and_flushes_pending_word(self):
        events = self.worker([(0, 0.7)], [[Word(0.1, 0.6, "Hello.")]], interval=30)
        self.assertEqual(self.read_cards(), [{"key": 0, "start": 0, "end": 0.7, "text": "Hello."}])
        snapshots = [value for kind, value in events if kind == "cards"]
        self.assertEqual(len(snapshots[0]), 1)
        self.assertEqual(snapshots[0], snapshots[-1])

    def test_final_partial_interval_is_published_whole_only(self):
        events = self.worker([(0, 3, True)], [[
            Word(0.2, 0.8, "Good"), Word(2.4, 2.9, " morning."),
        ]], interval=30)
        snapshots = [value for kind, value in events if kind == "cards"]
        self.assertEqual([card.text for card in snapshots[0]], ["Good\nmorning."])
        self.assertTrue(all(snapshot == snapshots[0] for snapshot in snapshots))
        self.assertEqual(self.harness_messages(snapshots), ["时间：00:00:00 — 00:00:03\nGood\nmorning."])

    def test_final_second_interval_includes_previous_tail_and_own_tail_without_third_snapshot(self):
        events = self.worker([(0, 30), (28, 38, True)], [
            [Word(27.8, 28.4, "quality"), Word(29.1, 29.3, " of"),
             Word(29.5, 29.8, " grapes.")],
            [Word(29.1, 29.3, " of"), Word(29.5, 29.8, " grapes."),
             Word(34, 34.4, "Thank"), Word(34.5, 34.8, " you"),
             Word(37.5, 37.8, " all.")],
        ], interval=30)
        snapshots = [value for kind, value in events if kind == "cards"]
        self.assertEqual([card.text for card in snapshots[0]], ["quality"])
        self.assertEqual([card.text for card in snapshots[1]], ["quality of grapes.", "Thank you\nall."])
        self.assertTrue(all(snapshot == snapshots[1] for snapshot in snapshots[2:]))
        messages = self.harness_messages(snapshots)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0], "时间：00:00:00 — 00:00:30\nquality")
        self.assertEqual(messages[1], "时间：00:00:00 — 00:00:30（该段转写为续接）\nof grapes.\n\n"
                                      "时间：00:00:30 — 00:00:38\nThank you\nall.")

    def test_import_publishes_cards_without_deleting_source_audio(self):
        events = queue.Queue()
        source = Path("synthetic-source.wav")
        with patch.object(engine, "load_model", return_value=object()), \
                patch.object(engine, "recognize", return_value=[
                    Word(1, 1.5, "One."), Word(65, 65.5, "Two.")]), \
                patch.object(engine, "cleanup_session_audio") as cleanup:
            engine.import_audio(source, self.directory, events, interval_seconds=30)
        cleanup.assert_not_called()
        cards = self.read_cards()
        self.assertEqual([(card["key"], card["start"], card["end"]) for card in cards],
                         [(0, 0, 30), (2, 60, 65.5)])
        self.assertEqual([card["text"] for card in cards], ["One.", "Two."])
        self.assertEqual(self.collect(events)[-1][0], "finished")

    def test_empty_cards_are_additive_to_existing_transcript_files(self):
        transcript = engine.SessionTranscript(self.directory, interval_seconds=120)
        self.assertEqual(transcript.save(), [])
        self.assertEqual(self.read_cards(), [])
        for name in ("transcript.txt", "transcript_timed.txt", "transcript.srt", "transcript.json"):
            self.assertTrue((self.directory / name).is_file())


if __name__ == "__main__":
    unittest.main()
