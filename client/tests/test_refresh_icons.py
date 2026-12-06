"""The updated raster icons preserve the geometry at every supported DPI."""
import struct
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from lesson_scribe import refresh_art


class RefreshIconTests(TestCase):
    def test_new_art_has_same_geometry_and_transparent_color_mode(self):
        def header(path):
            data = path.read_bytes()[:29]
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n", str(path))
            return struct.unpack(">IIBB", data[16:26])

        for name in refresh_art._REFRESHED:
            for scale in refresh_art._SCALES:
                filename = f"{name}-{scale}.png"
                old = header(refresh_art._ART / filename)
                new = header(refresh_art._ART / "icons-v2" / filename)
                self.assertEqual(new[:2], old[:2], filename)
                self.assertEqual(new[2:], (8, 6), filename)  # RGBA PNG

    def test_new_icons_are_loaded_without_replacing_brand_or_empty(self):
        with patch.object(refresh_art, "display_scale", return_value=1.25), \
                patch.object(refresh_art.tk, "PhotoImage") as image:
            for name in ("settings-model", "recording", "brand", "transcript-empty"):
                with self.subTest(name=name):
                    refresh_art.load_refresh_image(None, name)
                    path = Path(image.call_args.kwargs["file"])
                    self.assertEqual(path.name, f"{name}-125.png")
                    self.assertEqual(path.parent.name,
                                     "icons-v2" if name in refresh_art._REFRESHED else "refresh")
