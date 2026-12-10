"""_media helpers: an image's size from its header, Google's field type from its shape, a YouTube id from a link.

Run with: ``uv run python -m pytest tests/test_media.py``
"""

from __future__ import annotations

import struct
import unittest

from google_ads_mcp.tools import _media


def png(width: int, height: int) -> bytes:
    ihdr = struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"


def jpeg(width: int, height: int) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


class ImageSizeTests(unittest.TestCase):
    def test_png_and_jpeg_sizes(self):
        self.assertEqual(_media.image_size(png(1200, 628)), (1200, 628))
        self.assertEqual(_media.image_size(jpeg(300, 300)), (300, 300))

    def test_unreadable_header_gives_none(self):
        self.assertIsNone(_media.image_size(b"GIF89a\x01\x00\x01\x00"))
        self.assertIsNone(_media.image_size(b""))
        self.assertIsNone(_media.image_size(png(1200, 628)[:20]))
        self.assertIsNone(_media.image_size(b"\xff\xd8\xff\xe0\x00"))


class FieldTypeTests(unittest.TestCase):
    def test_field_type_for_each_shape_and_place(self):
        cases = [
            ("IMAGE", "SEARCH", 1200, 1200, "AD_IMAGE"),
            ("IMAGE", "SEARCH", 1200, 628, "AD_IMAGE"),
            ("LOGO", "SEARCH", 128, 128, "BUSINESS_LOGO"),
            ("IMAGE", "ASSET_GROUP", 1200, 628, "MARKETING_IMAGE"),
            ("IMAGE", "ASSET_GROUP", 1190, 628, "MARKETING_IMAGE"),
            ("IMAGE", "ASSET_GROUP", 1200, 1200, "SQUARE_MARKETING_IMAGE"),
            ("IMAGE", "ASSET_GROUP", 960, 1200, "PORTRAIT_MARKETING_IMAGE"),
            ("LOGO", "ASSET_GROUP", 800, 800, "LOGO"),
            ("LOGO", "ASSET_GROUP", 1200, 300, "LANDSCAPE_LOGO"),
            ("LOGO", "PMAX_CAMPAIGN", 512, 128, "LANDSCAPE_LOGO"),
        ]
        for kind, place, width, height, expected in cases:
            with self.subTest(kind=kind, place=place, size=(width, height)):
                self.assertEqual(_media.field_type_for(kind, place, width, height), expected)

    def test_wrong_shape_or_too_small_is_refused_with_the_accepted_shapes(self):
        with self.assertRaises(ValueError) as wrong:
            _media.field_type_for("IMAGE", "ASSET_GROUP", 1000, 400)
        for shape in ("1.91:1", "1:1", "4:5"):
            self.assertIn(shape, str(wrong.exception))
        with self.assertRaises(ValueError) as small:
            _media.field_type_for("IMAGE", "SEARCH", 200, 200)
        self.assertIn("300×300", str(small.exception))


class YouTubeIdTests(unittest.TestCase):
    def test_youtube_id_from_every_link_form(self):
        for value in (
            "dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=3",
            "https://youtu.be/dQw4w9WgXcQ?si=x",
            "https://www.youtube.com/shorts/dQw4w9WgXcQ",
            "https://m.youtube.com/watch?v=dQw4w9WgXcQ",
            " dQw4w9WgXcQ ",
        ):
            with self.subTest(value=value):
                self.assertEqual(_media.youtube_id(value), "dQw4w9WgXcQ")
        for value in (
            "abc",
            "https://vimeo.com/1",
            "https://evil.example/watch?v=dQw4w9WgXcQ",
            "",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _media.youtube_id(value)


if __name__ == "__main__":
    unittest.main()
