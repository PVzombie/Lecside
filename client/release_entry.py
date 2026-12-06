"""Windows release entry point with an explicitly gated packaging self-test."""
import json
import os
from pathlib import Path
import sys
import traceback


def _self_test(report, audio_path):
    results = {}
    try:
        from lesson_scribe import app, api_key, storage
        from lesson_scribe.engine import ROOT, DEFAULT_MODEL, load_model, local_model_ready
        from lesson_scribe import runtime_paths
        import tkinter as tk
        import av
        import ctranslate2
        import httpx
        import onnxruntime
        import pyaudiowpatch
        import tokenizers
        import websockets

        storage.initialize_release_settings()
        results["frozen"] = bool(getattr(sys, "frozen", False))
        results["resources"] = str(ROOT)
        results["settings"] = str(storage.SETTINGS)
        results["save_root"] = str(storage.get_save_root())
        results["initial_model"] = storage.get_selected_model()
        results["initial_retention"] = storage.get_class_audio_retention()
        results["bundled_model_ready"] = local_model_ready(DEFAULT_MODEL)
        results["runtime_imports"] = True
        if not results["bundled_model_ready"]:
            raise RuntimeError("Bundled small.en is incomplete")
        if results["initial_model"] != "" or results["initial_retention"] != "keep":
            raise RuntimeError("Clean buyer settings are not in the first-use state")
        if api_key.load_api_key():
            raise RuntimeError("Unexpected existing key in the isolated test data")
        dummy = "synthetic-test-key-DO-NOT-USE"
        api_key.save_api_key(dummy)
        if api_key.load_api_key() != dummy:
            raise RuntimeError("Windows encryption round-trip failed")
        results["dpapi_roundtrip"] = True

        model = load_model(DEFAULT_MODEL)
        segments, info = model.transcribe(str(audio_path), language="en", beam_size=1, vad_filter=False)
        text = " ".join(segment.text.strip() for segment in segments).strip()
        if not text:
            raise RuntimeError("Offline test audio produced no transcript")
        results["offline_transcript"] = text
        results["offline_language"] = info.language
        del model

        root = tk.Tk()
        root.withdraw()
        try:
            instance = app.App(root)
            root.update_idletasks()
            results["gui_ready"] = bool(instance.start_button.winfo_exists())
            results["initial_companion"] = instance.companion_config.get("mode")
            template = json.loads((runtime_paths.resource_root() / "release-template" / "settings.json").read_text(encoding="utf-8"))
            expected_mode = template.get("ai_companion", {}).get("mode", "off")
            if results["initial_companion"] != expected_mode:
                raise RuntimeError("Fresh companion selection differs from the release template")
        finally:
            root.destroy()
        results["ok"] = True
    except Exception:
        results["ok"] = False
        results["error"] = traceback.format_exc()
    Path(report).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if results["ok"] else 1


if __name__ == "__main__":
    if (os.environ.get("LESSONSCRIBE_PACKAGING_TEST") == "1"
            and os.environ.get("LESSONSCRIBE_DATA_DIR")
            and len(sys.argv) == 4 and sys.argv[1] == "--packaging-self-test"):
        sys.exit(_self_test(sys.argv[2], sys.argv[3]))
    else:
        from lesson_scribe.app import main
        main()

