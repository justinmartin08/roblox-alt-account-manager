# tests/test_icons.py
import ctypes
import io
import struct
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from roblox_alt_manager import icons


class TestIcons(unittest.TestCase):
    def test_encode_rgba_png_header_and_dimensions(self):
        rgba = bytes([255, 0, 0, 255] * 16)
        png = icons.encode_rgba_png(4, 4, rgba)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        w, h = struct.unpack(">II", png[16:24])
        self.assertEqual((w, h), (4, 4))
        self.assertTrue(icons.png_to_data_uri(png).startswith("data:image/png;base64,"))

    def test_extract_exe_icon_png_from_python_exe(self):
        png = icons.extract_exe_icon_png(sys.executable, size=16)
        self.assertIsNotNone(png)
        assert png is not None
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        w, h = struct.unpack(">II", png[16:24])
        self.assertEqual((w, h), (16, 16))

    def test_extract_exe_icon_png_handles_missing_and_non_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.exe"
            txt = Path(tmp) / "plain.txt"
            txt.write_text("not an exe", encoding="utf-8")
            self.assertIsNone(icons.extract_exe_icon_png(missing))
            self.assertIsNone(icons.extract_exe_icon_png(tmp))
            self.assertIsNone(icons.extract_exe_icon_png(txt))

    def test_make_fallback_icon_png_user_and_launcher(self):
        for kind in ("user", "launcher"):
            png = icons.make_fallback_icon_png(kind=kind, size=16)
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
            w, h = struct.unpack(">II", png[16:24])
            self.assertEqual((w, h), (16, 16))

    def test_app_icon_ico_format_and_win32_load(self):
        ico_path = Path(icons.__file__).resolve().parent / "app_icon.ico"
        data = ico_path.read_bytes()
        reserved, typ, count = struct.unpack_from("<HHH", data, 0)
        self.assertEqual((reserved, typ), (0, 1))
        sizes: dict[int, tuple[int, str]] = {}
        for i in range(count):
            w, h, _, _, _, bpp, sz, off = struct.unpack_from("<BBBBHHII", data, 6 + i * 16)
            rw, rh = (256 if w == 0 else w), (256 if h == 0 else h)
            self.assertEqual(rw, rh)
            fmt = "PNG" if data[off : off + 8] == b"\x89PNG\r\n\x1a\n" else "BMP"
            sizes[rw] = (bpp, fmt)
        for sz in (16, 24, 32, 48, 64, 256):
            self.assertIn(sz, sizes)
            bpp, fmt = sizes[sz]
            self.assertEqual(bpp, 32)
            self.assertEqual(fmt, "PNG" if sz >= 256 else "BMP")

        user32 = ctypes.windll.user32
        for sz in (16, 32, 48, 256):
            hicon = user32.LoadImageW(None, str(ico_path), 1, sz, sz, 0x0010)
            try:
                self.assertTrue(bool(hicon), f"LoadImageW failed for {sz}x{sz}")
            finally:
                if hicon:
                    user32.DestroyIcon(hicon)

    def test_app_icon_256_matches_clean_feather_geometry(self):
        ico_path = Path(icons.__file__).resolve().parent / "app_icon.ico"
        data = ico_path.read_bytes()
        _, _, count = struct.unpack_from("<HHH", data, 0)
        png_256 = None
        for i in range(count):
            w, h, _, _, _, _, sz, off = struct.unpack_from("<BBBBHHII", data, 6 + i * 16)
            if (w or 256) == 256 and (h or 256) == 256:
                png_256 = data[off : off + sz]
                break
        self.assertIsNotNone(png_256)
        assert png_256 is not None
        img = Image.open(io.BytesIO(png_256)).convert("RGBA")
        self.assertEqual(img.size, (256, 256))
        px = img.load()

        for cx, cy in ((0, 0), (255, 0), (0, 255), (255, 255)):
            self.assertEqual(px[cx, cy][3], 0, f"Corner {(cx, cy)} should be transparent")

        glyph_pad = 256 * 0.12
        scale = (256 - 2 * glyph_pad) / 24.0

        def max_rgb_near(sx: float, sy: float) -> tuple[int, int, int, int]:
            gx = int(round(glyph_pad + sx * scale))
            gy = int(round(glyph_pad + sy * scale))
            best = (0, 0, 0, 0)
            for dy in range(-1, 2):
                for dx in range(-1, 2):
                    r, g, b, a = px[gx + dx, gy + dy]
                    if r + g + b > best[0] + best[1] + best[2]:
                        best = (r, g, b, a)
            return best

        def min_rgb_near(sx: float, sy: float) -> tuple[int, int, int, int]:
            gx = int(round(glyph_pad + sx * scale))
            gy = int(round(glyph_pad + sy * scale))
            return px[gx, gy]

        # Tip semicircle apex, horizontal barb midpoint, and quill tip must be crisp bright white
        for label, sx, sy in (
            ("tip_apex", 20.24, 3.75),
            ("horizontal_barb", 13.25, 15.0),
            ("quill_tip", 2.5, 21.5),
        ):
            r, g, b, a = max_rgb_near(sx, sy)
            self.assertGreaterEqual(a, 240, f"{label} alpha={a}")
            self.assertGreaterEqual(min(r, g, b), 200, f"{label} rgb={(r, g, b)} not crisp white")

        # Clean empty interior & no inverted lower-right arc crossing
        for label, sx, sy in (
            ("upper_interior", 15.5, 5.0),
            ("lower_interior", 8.0, 12.0),
            ("outside_lower_right", 19.0, 17.5),
        ):
            r, g, b, a = min_rgb_near(sx, sy)
            self.assertEqual(a, 255, f"{label} should sit on opaque dark tile")
            self.assertLessEqual(max(r, g, b), 30, f"{label} unexpectedly filled/stroked: rgb={(r, g, b)}")


if __name__ == "__main__":
    unittest.main()
