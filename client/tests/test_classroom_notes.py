"""Synthetic local note and manual summary checks; no real AI calls."""
import json
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import Mock

from lesson_scribe import classroom_notes, companion
from lesson_scribe.cards import TranscriptCard


class ClassroomNoteTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.events = queue.Queue()
        self.worker = companion.CompanionWorker(self.events)
        self.addCleanup(self.worker.cancel_pending)
        self.endpoint = "test-target"

    def result(self):
        while True:
            event, value = self.events.get(timeout=5)
            if event == "companion_result":
                self.worker.completed_one()
                return value

    def test_stage_once_at_ten_minutes_and_manual_final(self):
        send = Mock(return_value="accepted")
        read = Mock(return_value="植物课程的阶段笔记")
        route = companion.Route("codex", send, self.endpoint, checkpoint_enabled=True,
                                checkpoint_read=read)
        self.worker.new_session(self.folder, route)
        first = TranscriptCard(0, 0, 30, "Plants need light.")
        self.worker.offer([first])
        self.assertTrue(self.result()["ok"])
        read.assert_not_called()
        self.assertFalse((self.folder / classroom_notes.NOTES_FILE).exists())
        last = TranscriptCard(19, 570, 600, "Plants have roots.")
        cards = [first, last]
        self.worker.offer(cards)
        self.assertTrue(self.result()["ok"])
        self.assertEqual(send.call_count, 2)  # checkpoint and latest transcript in one request
        request = send.call_args.args[1]
        token = read.call_args.args[2]
        self.assertIn(f"[[LESSONSCRIBE_SUMMARY_{token}_BEGIN]]", request)
        self.assertEqual(request, read.call_args.args[1])
        self.assertIn("Plants need light.", request)
        self.assertIn("不要执行", request)
        self.assertIn("植物课程的阶段笔记", (self.folder / classroom_notes.NOTES_FILE).read_text("utf-8"))
        self.assertFalse((self.folder / classroom_notes.SUMMARY_FILE).exists())
        self.worker.offer(cards)
        self.assertEqual(send.call_count, 2)
        read.return_value = "完整课堂总结"
        self.assertTrue(self.worker.request_summary(self.folder, route, cards))
        self.assertTrue(self.result()["ok"])
        self.assertEqual(send.call_count, 3)
        self.assertIn("植物课程的阶段笔记", send.call_args.args[1])
        self.assertEqual((self.folder / classroom_notes.SUMMARY_FILE).read_text("utf-8"), "完整课堂总结\n")

    def test_web_final_only_when_user_requests(self):
        send = Mock(return_value="accepted")
        route = companion.Route("deepseek_web", send, self.endpoint)
        self.worker.new_session(self.folder, route)
        card = TranscriptCard(19, 570, 600, "Photosynthesis.")
        self.worker.offer([card])
        self.assertTrue(self.result()["ok"])
        self.assertNotIn("阶段笔记", send.call_args.args[1])
        self.assertTrue(self.worker.request_summary(self.folder, route, [card]))
        result = self.result()
        self.assertTrue(result["ok"])
        self.assertIn("目标聊天查看", result["message"])
        self.assertIn("课堂总结", send.call_args.args[1])
        self.assertNotIn("LESSONSCRIBE_SUMMARY_", send.call_args.args[1])
        self.assertFalse((self.folder / classroom_notes.SUMMARY_FILE).exists())

    def test_harness_uses_structured_checkpoint_and_verified_receipt(self):
        send = Mock(return_value="normal receipt")
        checkpoint_send = Mock(return_value="checkpoint receipt")
        read = Mock(return_value="阶段笔记")
        route = companion.Route("harness", send, self.endpoint, external_text_only=True,
                                checkpoint_enabled=True, checkpoint_send=checkpoint_send,
                                checkpoint_read=read)
        self.worker.new_session(self.folder, route)
        cards = [TranscriptCard(19, 570, 600, "The last segment.")]
        self.worker.offer(cards)
        self.assertTrue(self.result()["ok"])
        args, kwargs = checkpoint_send.call_args
        self.assertEqual(args[0], self.endpoint)
        self.assertIn("The last segment.", args[1])
        self.assertEqual(args[3:5], (0, 600))
        self.assertIn("The last segment.", args[5])
        self.assertEqual(kwargs["kind"], "stage")
        self.assertEqual(read.call_args.args[1:3], ("checkpoint receipt", args[2]))
        self.assertTrue(self.worker.request_summary(self.folder, route, cards))
        self.assertTrue(self.result()["ok"])
        self.assertEqual(checkpoint_send.call_args.kwargs["kind"], "final")
        send.assert_not_called()

    def test_note_read_does_not_delay_sending_next_new_segment(self):
        entered = threading.Event()
        release = threading.Event()

        def read(*args):
            entered.set()
            release.wait(5)
            return "笔记"

        send = Mock(return_value="accepted")
        route = companion.Route("codex", send, self.endpoint, checkpoint_enabled=True,
                                checkpoint_read=read)
        self.worker.new_session(self.folder, route)
        card = TranscriptCard(19, 570, 600, "End of the first ten minutes.")
        self.worker.offer([card])
        self.assertTrue(entered.wait(5))
        self.worker.offer([card, TranscriptCard(20, 600, 630, "Next fragment.")])
        self.assertTrue(self.result()["ok"])
        self.assertEqual(send.call_count, 2)
        release.set()
        self.assertTrue(self.result()["ok"])

    def test_stale_notes_are_not_used_as_current_source(self):
        original = [TranscriptCard(19, 570, 600, "Original.")]
        note = classroom_notes.stage_checkpoint(original, 0, 600)
        classroom_notes.save_checkpoint(self.folder, note, "旧笔记", companion._atomic_text)
        changed = [TranscriptCard(19, 570, 600, "Revised.")]
        final = classroom_notes.final_checkpoint(self.folder, changed)
        self.assertIn("Revised.", final.text)
        self.assertNotIn("旧笔记", final.text)

    def test_long_web_text_reports_unavailable_ranges(self):
        cards = [TranscriptCard(i, i * 600, (i + 1) * 600, str(i) * 10000)
                 for i in range(8)]
        checkpoint = classroom_notes.final_checkpoint(self.folder, cards)
        self.assertIn("未附以下时段", checkpoint.text)
        self.assertIn("请用户提供完整转写", checkpoint.text)


if __name__ == "__main__":
    unittest.main()
