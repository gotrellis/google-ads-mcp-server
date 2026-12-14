"""Which fields Google lets a launch set, read from the v26 library itself, so the steps file can be checked against it.

Google's generated docstrings mark read-only fields "Output only"; everything else on a resource can be set when it is
created. (The proto descriptors in this library carry no field-behavior options, so the docstrings are the source.)
"""

from __future__ import annotations

import functools
import importlib
import inspect
import re
from importlib import resources
from typing import Any

import yaml

from . import steps

#: Per launch family: v26 resource -> (module under google.ads.googleads.v26.resources.types, recursion depth).
RESOURCES: dict[str, dict[str, tuple[str, int]]] = {
    "search": {
        "Campaign": ("campaign", 2),
        "CampaignBudget": ("campaign_budget", 2),
        "CampaignCriterion": ("campaign_criterion", 2),
        "CampaignConversionGoal": ("campaign_conversion_goal", 1),
        "CampaignAsset": ("campaign_asset", 1),
        "Asset": ("asset", 2),
        "AdGroup": ("ad_group", 2),
        "AdGroupCriterion": ("ad_group_criterion", 2),
        "AdGroupAd": ("ad_group_ad", 3),
    },
    "performance_max": {
        "Campaign": ("campaign", 2),
        "CampaignBudget": ("campaign_budget", 2),
        "CampaignCriterion": ("campaign_criterion", 2),
        "CampaignConversionGoal": ("campaign_conversion_goal", 1),
        "CampaignAsset": ("campaign_asset", 1),
        "Asset": ("asset", 2),
        "AssetGroup": ("asset_group", 2),
        "AssetGroupAsset": ("asset_group_asset", 1),
        "AssetGroupSignal": ("asset_group_signal", 2),
        "AssetGroupListingGroupFilter": ("asset_group_listing_group_filter", 2),
        "Audience": ("audience", 1),
    },
    "shopping": {
        "Campaign": ("campaign", 2),
        "CampaignBudget": ("campaign_budget", 2),
        "CampaignCriterion": ("campaign_criterion", 2),
        "CampaignConversionGoal": ("campaign_conversion_goal", 1),
        "CampaignAsset": ("campaign_asset", 1),
        "Asset": ("asset", 2),
        "AdGroup": ("ad_group", 2),
        "AdGroupCriterion": ("ad_group_criterion", 2),
        "AdGroupAd": ("ad_group_ad", 3),
    },
    "demand_gen": {
        "Campaign": ("campaign", 2),
        "CampaignBudget": ("campaign_budget", 2),
        "CampaignCriterion": ("campaign_criterion", 2),
        "CampaignConversionGoal": ("campaign_conversion_goal", 1),
        "Asset": ("asset", 2),
        "AdGroup": ("ad_group", 2),
        "AdGroupCriterion": ("ad_group_criterion", 2),
        "AdGroupAd": ("ad_group_ad", 3),
    },
}

#: A field's entry under "Attributes:", once the docstring's own indentation is removed (``inspect.cleandoc``): Python
#: 3.13+ strips docstring indentation at compile time and older versions do not, so it is normalised first.
_FIELD = re.compile(r"^ {4}(\w+) \(", re.MULTILINE)


def prefix(resource: str) -> str:
    """``AdGroupAd`` -> ``ad_group_ad``: how the steps file names a resource."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", resource).lower()


def _documented(message_cls: type) -> dict[str, str]:
    """Field name -> its docstring entry."""
    doc = inspect.cleandoc(message_cls.__doc__ or "")
    starts = [(m.group(1), m.start()) for m in _FIELD.finditer(doc)]
    out = {}
    for i, (name, start) in enumerate(starts):
        end = starts[i + 1][1] if i + 1 < len(starts) else len(doc)
        out[name] = doc[start:end]
    return out


def _message_type(message_cls: type, name: str) -> type | None:
    field = message_cls.meta.fields.get(name)
    target = getattr(field, "message", None)
    return target if isinstance(target, type) and hasattr(target, "meta") else None


#: Google's "Immutable." opens the description of a field set only when the item is created (after "Required." or
#: "Input only." when those apply: ``AdGroupAsset.asset`` is "Required. Immutable.").
_IMMUTABLE = re.compile(r"(?:Required\.\s+|Input only\.\s+)?Immutable\b")


def _immutable(entry: str) -> bool:
    return bool(_IMMUTABLE.match(entry.split("\n", 1)[-1].strip()))


def settable_paths(message_cls: type, depth: int = 2, *, mutable_only: bool = False) -> set[str]:
    """Every settable field of a v26 message as a dotted path, recursing into message fields up to ``depth``.
    ``mutable_only`` also leaves out the fields set only at create (and the fields inside them)."""
    out: set[str] = set()
    docs = _documented(message_cls)
    for name in message_cls.meta.fields:
        if "Output only" in docs.get(name, "") or (mutable_only and _immutable(docs.get(name, ""))):
            continue
        inner = _message_type(message_cls, name)
        if inner is not None and depth > 1:
            children = settable_paths(inner, depth - 1, mutable_only=mutable_only)
            if children:
                out |= {f"{name}.{child}" for child in children}
            elif not (mutable_only and inner.meta.fields):  # a message whose every field is set at create can't change
                out.add(name)
        else:
            out.add(name)
    return out


def changeable_paths(resource_cls: type, depth: int = 2) -> set[str]:
    """What can be changed on an item that exists: the settable fields less those Google marks "Immutable"."""
    return settable_paths(resource_cls, depth, mutable_only=True)


def _resource_class(module: str, resource: str) -> type:
    return getattr(importlib.import_module(f"google.ads.googleads.v26.resources.types.{module}"), resource)


@functools.cache
def _exclusion_file() -> dict[str, Any]:
    text = resources.files(__package__).joinpath("steps", "exclusions.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text) or {}


def exclusions(family: str) -> dict[str, dict[str, str]]:
    """Resource -> {path or path prefix: why a launch does not ask it}."""
    return dict(_exclusion_file().get(family, {}).get("exclude", {}) or {})


def _included(family: str) -> dict[str, list[str]]:
    """Fields Google documents as "Output only" that a create does set (``Asset.image_asset``)."""
    return dict(_exclusion_file().get(family, {}).get("include", {}) or {})


def asked_paths(kinds: tuple[str, ...]) -> set[str]:
    out: set[str] = set()
    for kind in kinds:
        for q in steps.load(kind):
            out.add(q.path)
            out.update(q.covers)
    return out


def _covered(path: str, asked: set[str]) -> bool:
    """A field is covered by a question on it or on any message it sits in."""
    parts = path.split(".")
    return any(".".join(parts[:i]) in asked for i in range(1, len(parts) + 1))


def uncovered(family: str, kinds: tuple[str, ...]) -> dict[str, set[str]]:
    """Resource -> settable paths that no question asks and no exclusion names."""
    asked = asked_paths(kinds)
    excluded = exclusions(family)
    extra = _included(family)
    out: dict[str, set[str]] = {}
    for resource, (module, depth) in RESOURCES[family].items():
        paths = settable_paths(_resource_class(module, resource), depth) | set(extra.get(resource, []))
        skip = set(excluded.get(resource, {}))
        missing = {
            p for p in paths
            if not _covered(f"{prefix(resource)}.{p}", asked) and not _covered(p, skip)
        }
        if missing:
            out[resource] = missing
    return out
