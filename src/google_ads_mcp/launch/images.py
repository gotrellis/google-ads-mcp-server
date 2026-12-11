"""An image inside a launch: a reference to an asset already in the account, or an asset CREATE in the same
all-or-nothing request (so a refused launch leaves no orphan image)."""

from __future__ import annotations

import hashlib
from typing import Any

from ..tools import _area, _media
from ..tools._engine import ItemChange
from ..tools.manage_assets import _image_bytes
from .tree import _Ids, _rn


def image_ref(cid: str, ids: _Ids, entry: dict[str, Any], field_type: str, what: str, *, seen: dict[str, str]) -> tuple[ItemChange | None, str]:
    """(asset CREATE or None, asset resource name) for ``{"asset_id"}`` or ``{"image_base64", "filename"}``.

    ``seen`` (checksum -> temp key) is made once per launch: identical bytes become one asset, placed wherever asked."""
    has_id, has_bytes = bool(entry.get("asset_id")), bool(entry.get("image_base64"))
    if has_id == has_bytes:
        raise ValueError(f"{what}: give either an image already in the account (asset_id) or a new image attached, not both or neither.")
    if has_id:
        return None, _rn(cid, "assets", _area.digits(entry["asset_id"], "asset_id"))
    try:
        data = _image_bytes(entry)
    except ValueError as err:
        raise ValueError(f"{what}: {err}") from None
    size = _media.image_size(data)
    if size is None:
        raise ValueError(f"{what}: the image must be a PNG or JPEG.")
    try:
        _media.check_field_type(field_type, *size)
    except ValueError as err:
        raise ValueError(f"{what}: {err}") from None
    digest = hashlib.sha256(data).hexdigest()
    if digest in seen:
        return None, seen[digest]
    key = seen[digest] = _rn(cid, "assets", ids.next())
    name = str(entry.get("filename") or "image")
    change = ItemChange(resource="asset", key=key, operation="CREATE", fields={"name": name, "image_asset.data": data}, temp_id=True,
                        entity="Image", name=f'Image "{name}"', write_only=["image_asset.data"],
                        labels={"image_asset.data": "", "name": "name"})
    return change, key
