"""Keep release inputs separate from the developer's live classroom data."""
import json
import base64
import hashlib
from pathlib import Path
import unittest


class ReleaseManifestTests(unittest.TestCase):
    def test_illustrated_manual_and_all_images_are_offline_release_assets(self):
        from html.parser import HTMLParser
        class Images(HTMLParser):
            def __init__(self):
                super().__init__()
                self.sources=[]
            def handle_starttag(self,tag,attrs):
                if tag=="img":
                    self.sources.append(dict(attrs)["src"])
        root=Path(__file__).resolve().parents[1]
        data=json.loads((root/"release-manifest.json").read_text(encoding="utf-8"))["required_data"]
        self.assertIn("使用说明.html",data)
        self.assertIn("assets/",data)
        parser=Images()
        parser.feed((root/"使用说明.html").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(parser.sources),10)
        for src in parser.sources:
            self.assertTrue(src.startswith("assets/"))
            self.assertTrue((root/src).is_file(),src)

    def test_setup_shortcut_is_generated_for_the_installed_directory(self):
        import base64
        import os
        import subprocess
        import tempfile
        from prepare import create_start_shortcut
        if os.name!="nt":
            self.skipTest("Windows shortcut test")
        with tempfile.TemporaryDirectory(prefix="随堂听写-快捷方式-") as directory:
            root=Path(directory).resolve()
            target=root/".venv"/"Scripts"/"pythonw.exe"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"MZ")  # synthetic file; never executed
            entry=root/"run.py"
            entry.write_text("# synthetic test",encoding="utf-8")
            path=create_start_shortcut(root)
            self.assertEqual(path.name,"Lecside · 课畔.lnk")
            quoted=str(path).replace("'","''")
            command=(f"$ProgressPreference='SilentlyContinue';"
                     f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{quoted}');"
                     "$o=@{target=$s.TargetPath;arguments=$s.Arguments;working=$s.WorkingDirectory}|ConvertTo-Json -Compress;"
                     "[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($o))")
            code=base64.b64encode(command.encode("utf-16le")).decode("ascii")
            response=subprocess.check_output(["powershell.exe","-NoProfile","-NonInteractive","-EncodedCommand",code],
                                             creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            data=json.loads(base64.b64decode(response.strip()))
            self.assertEqual(Path(data["target"]),target)
            self.assertEqual(data["arguments"],'"'+str(entry)+'"')
            self.assertEqual(Path(data["working"]),root)

    def test_manifest_includes_offline_model_and_desktop_bridge(self):
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / "release-manifest.json").read_text(encoding="utf-8"))
        self.assertIn("extensions/harness-desktop/lessonscribe-harness-bridge.tgz", manifest["required_data"])
        self.assertIn("extensions/web-companion/manifest.json", manifest["required_data"])
        self.assertIn("extensions/web-companion/tests/", manifest["exclude_runtime_data"])
        self.assertIn("models/small.en/model.bin", manifest["required_data"])
        self.assertFalse(any("distil-large-v3.5" in name or "large-v3-turbo" in name for name in manifest["required_data"]))
        self.assertIn("_vendor/",manifest["exclude_runtime_data"])
        generated = set(manifest["generated_inputs"])
        self.assertEqual(generated, {"models/small.en/model.bin", "extensions/harness-desktop/lessonscribe-harness-bridge.tgz"})
        for name in manifest["required_data"]:
            if name not in generated:
                self.assertTrue((root / name).exists(), f"Missing required source input: {name}")
        self.assertEqual(manifest["settings"]["source"], "release-template/settings.json")
        self.assertIn("settings.json", manifest["exclude_runtime_data"])
        for name in ("sessions/", "logs/", "backups/", "*.dpapi"):
            self.assertIn(name, manifest["exclude_runtime_data"])

    def test_buyer_settings_have_no_user_path_or_chat_binding(self):
        root = Path(__file__).resolve().parents[1]
        config = json.loads((root / "release-template" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(config["recognition_model"], "")
        self.assertEqual(config["ai_companion"], {"mode": "off", "style": "balanced"})
        self.assertEqual(config["course_profiles"], {})
        self.assertEqual(config["course_vocabulary"], {"keywords": [], "topic": ""})
        self.assertTrue(config["delete_audio_after_transcription"])
        self.assertNotIn("save_root", config)

    def test_browser_extension_stable_id_matches_bridge_and_runtime_allowlist(self):
        from lesson_scribe.web_companion import EXTENSION_ID
        root = Path(__file__).resolve().parents[1]
        data=json.loads((root/"release-manifest.json").read_text(encoding="utf-8"))["required_data"]
        prefix="extensions/web-companion/"
        manifest=json.loads((root/prefix/"manifest.json").read_text(encoding="utf-8"))
        digest=hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()[:32]
        self.assertEqual("".join(chr(ord("a")+int(c,16)) for c in digest),EXTENSION_ID)
        self.assertIn(prefix+manifest["background"]["service_worker"],data)
        self.assertIn(prefix+manifest["action"]["default_popup"],data)
        for icons in (manifest["icons"], manifest["action"]["default_icon"]):
            for name in icons.values():
                self.assertIn(prefix+name,data)
        for script in manifest["content_scripts"]:
            for name in script["js"]:
                self.assertIn(prefix+name,data)
        self.assertFalse(any(name.startswith(prefix+"tests/") for name in data))


if __name__ == "__main__":
    unittest.main()
