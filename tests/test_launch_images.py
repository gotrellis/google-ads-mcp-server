"""Images inside a launch. Run with: ``uv run python -m unittest tests.test_launch_images``"""

from __future__ import annotations

import base64
import struct
import unittest
import zlib

from google_ads_mcp.launch.images import image_ref
from google_ads_mcp.launch.tree import _Ids
from google_ads_mcp.tools import _media

CID = "6584437513"


def _png(width: int, height: int, tint: int = 0) -> str:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    raw = b"".join(b"\x00" + bytes([tint]) * width for _ in range(height))
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return base64.b64encode(data).decode()


class ImageRefTests(unittest.TestCase):
    def setUp(self):
        self.ids, self.seen = _Ids(), {}

    def _ref(self, entry, field_type="SQUARE_MARKETING_IMAGE"):
        return image_ref(CID, self.ids, entry, field_type, "Image 1", seen=self.seen)

    def test_library_id_makes_no_create(self):
        self.assertEqual(self._ref({"asset_id": "123"}), (None, f"customers/{CID}/assets/123"))

    def test_bytes_make_one_create_with_temp_key(self):
        change, key = self._ref({"image_base64": _png(300, 300), "filename": "a.png"})
        self.assertEqual(key, f"customers/{CID}/assets/-1")
        self.assertEqual((change.resource, change.operation, change.key), ("asset", "CREATE", key))
        self.assertTrue(change.temp_id)
        self.assertEqual(change.write_only, ["image_asset.data"])

    def test_same_bytes_twice_is_one_create(self):
        entry = {"image_base64": _png(300, 300), "filename": "a.png"}
        first, key = self._ref(entry)
        again, key2 = self._ref(entry)
        self.assertIsNotNone(first)
        self.assertIsNone(again)
        self.assertEqual(key, key2)

    def test_wrong_shape_names_what_was_found(self):
        with self.assertRaisesRegex(ValueError, r"Image 1.*1:1.*600×314"):
            self._ref({"image_base64": _png(600, 314), "filename": "a.png"})

    def test_too_small_is_refused(self):
        with self.assertRaisesRegex(ValueError, "at least 300×300"):
            self._ref({"image_base64": _png(200, 200), "filename": "a.png"})

    def test_vertical_9_16_accepted_for_tall_portrait(self):
        change, _ = self._ref({"image_base64": _png(600, 1067), "filename": "t.png"}, "TALL_PORTRAIT_MARKETING_IMAGE")
        self.assertIsNotNone(change)
        self.assertEqual(_media.shape_name(1080, 1920), "vertical 9:16")

    def test_both_or_neither_refused(self):
        for entry in ({}, {"asset_id": "1", "image_base64": _png(300, 300), "filename": "a.png"}):
            with self.assertRaisesRegex(ValueError, "Image 1"):
                self._ref(entry)

    def test_every_launch_field_type_is_known(self):
        for ft in ("MARKETING_IMAGE", "SQUARE_MARKETING_IMAGE", "PORTRAIT_MARKETING_IMAGE", "TALL_PORTRAIT_MARKETING_IMAGE",
                   "LOGO", "LANDSCAPE_LOGO", "BUSINESS_LOGO"):
            self.assertIn(ft, _media.SHAPE_WORDS)

    def test_minimal_image_of_the_right_shape_passes_each_field_type(self):
        minimums = {ft: (w, h) for shapes in _media.SHAPES.values() for _, _, ft, w, h in shapes}
        for ft in ("MARKETING_IMAGE", "SQUARE_MARKETING_IMAGE", "PORTRAIT_MARKETING_IMAGE", "TALL_PORTRAIT_MARKETING_IMAGE",
                   "LOGO", "LANDSCAPE_LOGO", "BUSINESS_LOGO"):
            with self.subTest(ft):
                _media.check_field_type(ft, *minimums[ft])

    def test_9_16_is_not_taken_by_a_performance_max_asset_group(self):
        with self.assertRaises(ValueError):
            _media.field_type_for("IMAGE", "ASSET_GROUP", 1080, 1920)

    def test_bytes_never_in_errors(self):
        data = _png(600, 314)
        try:
            self._ref({"image_base64": data, "filename": "a.png"})
        except ValueError as err:
            self.assertNotIn(data[:40], str(err))


if __name__ == "__main__":
    unittest.main()
