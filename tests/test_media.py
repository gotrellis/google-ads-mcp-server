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

    def test_youtube_link_forms(self):
        for value in (
            "youtube.com/watch?v=dQw4w9WgXcQ",
            "www.youtube.com/watch?v=dQw4w9WgXcQ",
            "youtu.be/dQw4w9WgXcQ",
            "https://www.youtube.com/embed/dQw4w9WgXcQ?start=4",
            "https://www.youtube.com/live/dQw4w9WgXcQ?si=x",
            "https://www.youtube.com/v/dQw4w9WgXcQ",
            "m.youtube.com/shorts/dQw4w9WgXcQ",
        ):
            with self.subTest(value=value):
                self.assertEqual(_media.youtube_id(value), "dQw4w9WgXcQ")
        for value in (
            "abc",
            "https://vimeo.com/1",
            "https://evil.example/watch?v=dQw4w9WgXcQ",
            "evil.example/embed/dQw4w9WgXcQ",
            "ftp://youtube.com/watch?v=dQw4w9WgXcQ",
            "https://www.youtube.com/user/dQw4w9WgXcQ",
            "",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _media.youtube_id(value)


class _Search:
    """Answers every query with ``rows``, or with ``rows[source]`` for a query FROM that source (a dict)."""

    def __init__(self, rows):
        self.rows, self.queries = rows, []

    def search(self, customer_id, query):
        self.queries.append(query)
        if isinstance(self.rows, dict):
            return self.rows.get(query.split(" FROM ")[1].split()[0], [])
        return self.rows


def _asset_row(asset_id, kind, **fields):
    from types import SimpleNamespace as NS

    image = NS(full_size=NS(url=fields.get("url"), width_pixels=fields.get("width"), height_pixels=fields.get("height")))
    video = NS(youtube_video_id=fields.get("video"), youtube_video_title=fields.get("title"))
    asset = NS(id=int(asset_id), name=fields.get("name", ""), type_=NS(name=kind), image_asset=image, youtube_video_asset=video)
    link = (NS(field_type=NS(name=fields["field_type"]), primary_status=NS(name=fields.get("status", "ELIGIBLE")),
               primary_status_reasons=[NS(name=r) for r in fields.get("reasons", [])])
            if "field_type" in fields else None)
    return NS(asset=asset, asset_group_asset=link, campaign_asset=link, ad_group_asset=link)


class ListMediaTests(unittest.TestCase):
    def _call(self, rows, **args):
        import json
        from types import SimpleNamespace as NS

        from google_ads_mcp.tools import list_media

        service = _Search(rows)
        out = json.loads(list_media.call(NS(get_service=lambda name: service), {"customer_id": "6584437513", **args})[0].text)
        return out, service.queries

    def test_lists_images_and_videos_with_their_links(self):
        out, queries = self._call([
            _asset_row(71, "IMAGE", name="hero", url="https://tpc.googlesyndication.com/simgad/1", width=1200, height=628),
            _asset_row(72, "YOUTUBE_VIDEO", name="", video="dQw4w9WgXcQ", title="Spring launch")])
        self.assertIn("FROM asset ", queries[0])
        self.assertIn("asset.type IN ('IMAGE', 'YOUTUBE_VIDEO')", queries[0])
        self.assertEqual(out["assets"], [
            {"asset_id": "71", "kind": "IMAGE", "name": "hero", "image_url": "https://tpc.googlesyndication.com/simgad/1",
             "width": 1200, "height": 628, "youtube_video_id": None, "youtube_title": None, "shape": "landscape 1.91:1"},
            {"asset_id": "72", "kind": "VIDEO", "name": "Spring launch", "image_url": None, "width": None, "height": None,
             "youtube_video_id": "dQw4w9WgXcQ", "youtube_title": "Spring launch"}])
        self.assertIs(out["has_more"], False)

    def test_filtered_by_asset_group(self):
        out, queries = self._call([_asset_row(71, "IMAGE", name="hero", width=1200, height=1200, field_type="SQUARE_MARKETING_IMAGE")],
                                  asset_group_id="5", kind="IMAGE")
        self.assertIn("FROM asset_group_asset", queries[0])
        self.assertIn("asset_group_asset.asset_group = 'customers/6584437513/assetGroups/5'", queries[0])
        self.assertIn("asset.type IN ('IMAGE')", queries[0])
        self.assertEqual(out["assets"][0]["placed_as"], "square image")

    def test_each_image_says_its_shape_and_the_answer_counts_everything(self):
        rows = [
            _asset_row(1, "IMAGE", width=1200, height=1200),
            _asset_row(2, "IMAGE", width=1200, height=628),
            _asset_row(3, "IMAGE", width=960, height=1200),
            _asset_row(4, "IMAGE", width=1376, height=768),
            _asset_row(5, "YOUTUBE_VIDEO", video="dQw4w9WgXcQ"),
        ]
        out, queries = self._call(rows, limit=2)
        self.assertEqual([a["shape"] for a in out["assets"]], ["square 1:1", "landscape 1.91:1"])
        self.assertEqual(out["counts"], {"images": {"square 1:1": 1, "landscape 1.91:1": 1, "portrait 4:5": 1,
                                                    "other (not usable in ads)": 1}, "videos": 1})
        self.assertNotIn("LIMIT", queries[1])  # the count reads every row, the page only its own

    def test_a_placed_asset_says_whether_google_lets_it_serve(self):
        out, queries = self._call({"campaign_asset": [
            _asset_row(71, "IMAGE", name="hero", width=1200, height=1200, field_type="BUSINESS_LOGO",
                       status="NOT_ELIGIBLE", reasons=["ASSET_DISAPPROVED"]),
            _asset_row(72, "IMAGE", name="banner", width=1200, height=628, field_type="AD_IMAGE",
                       status="PENDING", reasons=["ASSET_UNDER_REVIEW"]),
            _asset_row(73, "IMAGE", name="ok", width=1200, height=1200, field_type="AD_IMAGE")]}, campaign_id="11")
        self.assertIn("campaign_asset.primary_status", queries[0])
        self.assertEqual([a["status"] for a in sorted(out["assets"], key=lambda a: a["asset_id"])],
                         ["not eligible (asset disapproved)", "pending (asset under review)", "eligible"])
        library, _ = self._call([_asset_row(74, "IMAGE", width=10, height=10)])
        self.assertNotIn("status", library["assets"][0])  # only a placement has a status

    def test_list_media_campaign_includes_asset_group_images(self):
        rows = {"campaign_asset": [_asset_row(70, "IMAGE", width=1200, height=1200, field_type="LOGO")],
                "asset_group_asset": [_asset_row(71, "IMAGE", width=1200, height=628, field_type="MARKETING_IMAGE")]}
        out, queries = self._call(rows, campaign_id="12", kind="IMAGE")
        group_query = next(q for q in queries if "FROM asset_group_asset" in q)
        self.assertIn("asset_group.campaign = 'customers/6584437513/campaigns/12'", group_query)
        self.assertIn("asset_group_asset.status != 'REMOVED'", group_query)
        self.assertEqual([(a["asset_id"], a["placed_as"]) for a in out["assets"]], [("71", "landscape image"), ("70", "logo")])
        self.assertEqual(out["counts"]["images"], {"square 1:1": 1, "landscape 1.91:1": 1})

    def test_an_image_placed_twice_counts_once(self):
        rows = {"campaign_asset": [_asset_row(70, "IMAGE", width=1200, height=1200, field_type="LOGO")],
                "asset_group_asset": [_asset_row(70, "IMAGE", width=1200, height=1200, field_type="SQUARE_MARKETING_IMAGE"),
                                      _asset_row(70, "IMAGE", width=1200, height=1200, field_type="SQUARE_MARKETING_IMAGE"),
                                      _asset_row(71, "IMAGE", width=1200, height=628, field_type="MARKETING_IMAGE")]}
        out, _ = self._call(rows, campaign_id="12", kind="IMAGE")
        self.assertEqual(out["counts"]["images"], {"square 1:1": 1, "landscape 1.91:1": 1})
        self.assertEqual([(a["asset_id"], a["placed_as"]) for a in out["assets"]],
                         [("71", "landscape image"), ("70", "logo, square image")])

    def test_media_count_paged(self):
        import itertools

        pages = [[_asset_row(i, "IMAGE", width=1200, height=1200) for i in range(n, n + 3)] for n in (1, 4, 7)]
        out, _ = self._call(list(itertools.chain(*pages)), limit=2)  # a pager yields row after row across pages
        self.assertEqual(out["counts"]["images"], {"square 1:1": 9})
        self.assertNotIn("at_least", out["counts"])

    def test_media_count_cap_says_at_least(self):
        from unittest import mock

        from google_ads_mcp.tools import list_media

        rows = [_asset_row(i, "IMAGE", width=1200, height=1200) for i in range(1, 8)]
        with mock.patch.object(list_media, "COUNT_CAP", 5):
            out, _ = self._call(rows, limit=2)
        self.assertEqual(out["counts"]["images"], {"square 1:1": 5})
        self.assertIs(out["counts"]["at_least"], True)

    def test_filtered_by_ad_group(self):
        out, queries = self._call({"ad_group_asset": [_asset_row(71, "IMAGE", width=1200, height=1200, field_type="AD_IMAGE")]},
                                  ad_group_id="7")
        self.assertIn("ad_group_asset.ad_group = 'customers/6584437513/adGroups/7'", queries[0])
        self.assertEqual(out["assets"][0]["placed_as"], "image")

    def test_page_size_is_capped_at_50(self):
        rows = [_asset_row(i, "IMAGE", name=str(i), width=10, height=10) for i in range(51)]
        out, queries = self._call(rows, limit=500)
        self.assertIn("LIMIT 51", queries[0])
        self.assertEqual(len(out["assets"]), 50)
        self.assertIs(out["has_more"], True)


if __name__ == "__main__":
    unittest.main()
