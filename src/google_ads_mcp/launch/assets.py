"""The new assets of one launch: temporary ids, and one asset per identical text, YouTube video or image bytes, kept
in the order they were asked for so a builder can send them before what uses them."""

from __future__ import annotations

from typing import Any

from google.ads.googleads.v26.enums.types.call_to_action_type import CallToActionTypeEnum

from .. import settings
from ..tools import _media
from ..tools._engine import ItemChange
from . import images
from .tree import _Ids, _rn

#: Google's call-to-action buttons (v26), for the ads whose button is an asset.
CALLS_TO_ACTION = tuple(e.name for e in CallToActionTypeEnum.CallToActionType if e.name not in ("UNSPECIFIED", "UNKNOWN"))


class Launch:
    """What one launch shares: its customer id, temporary ids, and the new assets not yet placed in the request
    (``assets``; the builder sends them and may clear the list)."""

    def __init__(self, cid: str) -> None:
        self.cid, self.ids = cid, _Ids()
        self.assets: list[ItemChange] = []
        self.made: dict[str, str] = {}  # text or video id -> asset key
        self.seen: dict[str, str] = {}  # image checksum -> asset key

    def _asset(self, token: str, fields: dict[str, Any], entity: str, ref: str) -> str:
        if token not in self.made:
            key = self.made[token] = _rn(self.cid, "assets", self.ids.next())
            self.assets.append(ItemChange(resource="asset", key=key, operation="CREATE", fields=fields, temp_id=True,
                                          entity=entity, name=f"{entity} '{token.split(':', 1)[1]}'", ref=ref))
        return self.made[token]

    def text(self, text: str, ref: str) -> str:
        return self._asset(f"text:{text}", {"text_asset.text": text}, "Text", ref)

    def video(self, value: Any, ref: str) -> str:
        video = _media.youtube_id(value)
        return self._asset(f"video:{video}", {"youtube_video_asset.youtube_video_id": video}, "YouTube video", ref)

    def call_to_action(self, value: Any, ref: str) -> str:
        """A call-to-action asset (a Demand Gen video or product ad's button): one of Google's words, e.g. SHOP_NOW."""
        action = str(value or "").strip().upper()
        if action not in CALLS_TO_ACTION:
            raise ValueError(f"call_to_action is one of {', '.join(CALLS_TO_ACTION)}.")
        return self._asset(f"cta:{action}", {"call_to_action_asset.call_to_action": action}, "Call to action", ref)

    def image(self, entry: Any, field_type: str, what: str, ref: str) -> str:
        if not isinstance(entry, dict):
            raise ValueError(f"{what}: give an image as {{asset_id}} or {{image_base64, filename}}.")
        change, key = images.image_ref(self.cid, self.ids, entry, field_type, what, seen=self.seen)
        if change:
            change.ref = ref
            self.assets.append(change)
        return key

    def lookalike(self, entry: Any, where: str) -> ItemChange:
        """A new lookalike user list (Demand Gen only), to be sent before whatever names it by ``.key``."""
        fields = settings.lookalike(entry, where)
        return ItemChange(resource="user_list", key=_rn(self.cid, "userLists", self.ids.next()), operation="CREATE",
                          temp_id=True, fields=fields, entity="Lookalike audience", name=f"lookalike audience '{fields['name']}'")
