import json
from pathlib import Path
import queue
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from lesson_scribe import storage
from lesson_scribe.app import App
from lesson_scribe.classroom import (MODES, MODE_PRESETS, add_mark, parse_glossary,
                                     read_marks, save_marks_report)
from lesson_scribe.transcript import TranscriptLine


class ClassroomTests(unittest.TestCase):
    def test_glossary_legacy_and_bilingual(self):
        self.assertEqual(parse_glossary("Terroir, clay\nanthocyanins = 花青素\nWater deficit＝水分亏缺"), (
            ("Terroir", ""), ("clay", ""), ("anthocyanins", "花青素"), ("Water deficit", "水分亏缺")))
        self.assertEqual(parse_glossary("soil = 土\nSoil = 土壤"), (("Soil", "土壤"),))
        for bad in ("= no term", "term = <bad>", "x"*81):
            with self.assertRaises(ValueError):
                parse_glossary(bad)

    def test_course_profiles_migrate_legacy_and_do_not_erase_other_courses(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.json"
            path.write_text(json.dumps({"course_vocabulary": {"topic":"Old", "keywords":["clay"]},
                                         "delete_audio_after_transcription": False}))
            with patch.object(storage, "SETTINGS", path):
                self.assertEqual(storage.get_course_profiles(), ("Old", {"Old":(("clay", ""),)}))
                self.assertEqual(storage.get_classroom_mode(), "standard")
                storage.set_course_profile("Wine", (("terroir", "风土"),))
                storage.set_course_profile("Soil", (("clay", "黏土"),))
                self.assertEqual(storage.get_course_vocabulary(), ("Soil", ("clay",)))
                self.assertEqual(storage.get_course_profiles()[1]["Wine"], (("terroir", "风土"),))
                self.assertEqual(storage.get_course_profiles()[1]["Old"], (("clay", ""),))
                storage.set_classroom_mode("fast")
                self.assertEqual(storage.get_classroom_mode(), "fast")
                self.assertFalse(storage.delete_audio_after_transcription())

    def test_mark_report_preserves_nearby_times_and_no_invented_content(self):
        with tempfile.TemporaryDirectory() as d:
            add_mark(d, 35.2, "考试")
            add_mark(d, 220, "截止日期")
            report = save_marks_report(d, [TranscriptLine(0, 30, "Early"),
                                             TranscriptLine(30, 60, "Example term"),
                                             TranscriptLine(65, 75, "Unrelated")])
            self.assertEqual(read_marks(d)[0]["time"],35.2)
            self.assertIn("Example term", report)
            self.assertIn("附近没有已保存的文字", report)
            self.assertNotIn("Unrelated", report)
            self.assertEqual((Path(d)/"class_marks.md").read_text(encoding="utf8"), report)

    def test_fast_15s_cloud_cards_and_final_fragment_with_mocked_asr(self):
        from lesson_scribe import engine
        from lesson_scribe.audio import AudioDevice, Recorder
        import threading
        import wave
        import struct
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)
            (path/"audio").mkdir()
            events,jobs=queue.Queue(),queue.Queue()
            rec=Recorder(AudioDevice(0,"Synthetic",16000,1),path,
                         threading.Event(),jobs.put,chunk_seconds=15,overlap_seconds=0)
            pcm=struct.pack("<h",1000)
            for seconds in (15,15,3):
                rec._emit_chunk(pcm*(16000*seconds))
            jobs.put(None)
            with patch.object(engine,"has_speech",return_value=True),patch.object(engine,"transcribe_file",side_effect=["a","b","c"]) as fake:
                engine.transcription_worker(jobs,events,path,model_name=engine.CLOUD_MODEL,
                                            api_key="synthetic",interval_seconds=15,
                                            delete_audio_after_transcription=False)
            self.assertEqual(fake.call_count,3)
            cards=json.loads((path/"cards.json").read_text(encoding="utf-8"))
            self.assertEqual([(c["key"],c["start"],c["end"]) for c in cards],
                             [(0,0,15),(1,15,30),(2,30,33)])
            for i, seconds in enumerate((15,15,3),1):
                with wave.open(str(path/"audio"/f"chunk_{i:04}.wav"),"rb") as audio:
                    self.assertEqual(audio.getnframes(),16000*seconds)

    def test_cloud_cadence_presets(self):
        from lesson_scribe.openai_transcribe import CLOUD_MODEL
        app=App.__new__(App)
        app.active=False
        app.mode=MagicMock()
        app.model=MagicMock()
        app.model.get.return_value=CLOUD_MODEL
        app.interval=MagicMock()
        app.pause=MagicMock()
        app.interval_box=app.pause_box=app.key_button=app.model_note=MagicMock()
        app.start_button=app.test_button=app.import_button=MagicMock()
        for label, mode in MODES.items():
            app.mode.get.return_value=label
            app.sync_model_controls()
            app.interval.set.assert_called_with(MODE_PRESETS[mode][0])
            app.pause.set.assert_called_with(MODE_PRESETS[mode][1])


if __name__ == "__main__":
    unittest.main()
