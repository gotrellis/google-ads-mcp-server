"""Nothing silently missing after launch: every field Google lets an advertiser change on the in-scope resources is
changeable through a ``manage_*`` tool (its ``CHANGES``) or listed in ``tools/change_exclusions.yaml`` with its reason
(out by decision, or Google's to keep; never "pending"). A new field in a future Google version fails here until someone
places it.

Run with: ``uv run python -m unittest tests.test_change_coverage``
"""

from __future__ import annotations

import functools
import importlib
import pkgutil
import unittest
from pathlib import Path

import yaml

from google_ads_mcp import tools
from google_ads_mcp.launch import coverage, steps

#: The resources a person manages in Qore (design §5.1), as v26 module names.
IN_SCOPE = (
    "campaign", "campaign_budget", "campaign_criterion", "campaign_asset", "campaign_conversion_goal", "ad_group",
    "ad_group_criterion", "ad_group_ad", "ad", "ad_group_asset", "ad_group_bid_modifier", "asset", "asset_group",
    "asset_group_asset", "asset_group_signal", "asset_group_listing_group_filter", "customer_asset", "shared_set",
    "shared_criterion", "campaign_shared_set", "user_list", "custom_audience", "combined_audience", "conversion_action",
    "conversion_value_rule", "conversion_goal_campaign_config", "custom_conversion_goal", "customer_conversion_goal",
    "bidding_strategy", "bidding_seasonality_adjustment", "bidding_data_exclusion", "experiment", "experiment_arm",
    "label", "ad_group_ad_label", "customer", "product_link", "customer_negative_criterion",
)


def _class_name(module: str) -> str:
    return "".join(part.title() for part in module.split("_"))


def _resource(module: str) -> type | None:
    try:
        return getattr(importlib.import_module(f"google.ads.googleads.v26.resources.types.{module}"), _class_name(module))
    except (ImportError, AttributeError):
        return None


@functools.cache
def _changes() -> dict[str, frozenset[str]]:
    """Resource -> every path some ``manage_*`` tool can change (each tool's ``CHANGES``)."""
    out: dict[str, set[str]] = {}
    for info in pkgutil.iter_modules(tools.__path__):
        if info.name.startswith("manage_"):
            module = importlib.import_module(f"google_ads_mcp.tools.{info.name}")
            for resource, paths in module.CHANGES.items():
                out.setdefault(resource, set()).update(paths)
    return {resource: frozenset(paths) for resource, paths in out.items()}


@functools.cache
def _excluded() -> dict[str, dict[str, str]]:
    text = (Path(tools.__file__).parent / "change_exclusions.yaml").read_text(encoding="utf-8")
    return {resource: dict(paths or {}) for resource, paths in (yaml.safe_load(text) or {}).items()}


def _reached(resource: str, path: str, changeable: set[str]) -> bool:
    """A path is reached when it, or the message it sits in, is changed or excluded; a question on a whole message is
    reached when every changeable field in it is."""
    names = set(_changes().get(resource, ())) | set(_excluded().get(resource, {}))
    under = {c for c in changeable if c.startswith(path + ".")}
    return coverage._covered(path, names) or bool(under) and all(coverage._covered(c, names) for c in under)


class ChangeCoverageTests(unittest.TestCase):
    def test_every_manage_tool_says_what_it_changes(self):
        for info in pkgutil.iter_modules(tools.__path__):
            if info.name.startswith("manage_"):
                module = importlib.import_module(f"google_ads_mcp.tools.{info.name}")
                self.assertIsInstance(getattr(module, "CHANGES", None), dict, f"{info.name} has no CHANGES")

    def test_launch_questions_are_changeable(self):
        """What a launch sets can be changed afterwards (or is excluded with its reason)."""
        missing = set()
        for kinds in steps.KINDS.values():
            for kind in kinds:
                for q in steps.load(kind):
                    module, _, path = q.path.partition(".")
                    cls = _resource(module)
                    if cls is None:  # qore.* answers are Qore's own, never sent to Google
                        continue
                    changeable = coverage.changeable_paths(cls)
                    is_changeable = any(c == path or c.startswith(path + ".") or path.startswith(c + ".") for c in changeable)
                    if is_changeable and not _reached(_class_name(module), path, changeable):
                        missing.add(f"{kind}.{q.key} ({q.path})")
        self.assertEqual(missing, set(), "launch questions with no change path and no exclusion")

    def test_every_changeable_field_is_reachable_or_excluded(self):
        for module in IN_SCOPE:
            cls = _resource(module)
            self.assertIsNotNone(cls, f"{module} is not a v26 resource")
            name = _class_name(module)
            with self.subTest(resource=name):
                changeable = coverage.changeable_paths(cls)
                names = set(_changes().get(name, ())) | set(_excluded().get(name, {}))
                missing = {p for p in changeable if not coverage._covered(p, names)}
                self.assertEqual(missing, set(), f"{name}: changeable but neither in a tool's CHANGES nor excluded")

    def test_changes_name_real_fields(self):
        """A typo in a tool's CHANGES would hide a gap: each path is a changeable field or a message holding some."""
        for resource, paths in _changes().items():
            changeable = coverage.changeable_paths(_resource(coverage.prefix(resource)), depth=4)
            for path in paths:
                self.assertTrue(any(c == path or c.startswith(path + ".") for c in changeable), f"{resource}.{path}")

    def test_reasons_present(self):
        changes = _changes()
        for resource, paths in _excluded().items():
            self.assertIsNotNone(_resource(coverage.prefix(resource)), f"{resource} is not a v26 resource")
            for path, reason in paths.items():
                self.assertTrue(str(reason or "").strip(), f"{resource}.{path} has no reason")
                self.assertNotIn(path, changes.get(resource, ()), f"{resource}.{path} is changeable and excluded")

    def test_no_pending_exclusions_left(self):
        """Every reason is out by decision or forbidden by Google; none waits for a later task."""
        pending = {f"{resource}.{path}" for resource, paths in _excluded().items() for path, reason in paths.items()
                   if str(reason).strip().lower().startswith("pending") or "pending:" in str(reason).lower()}
        self.assertEqual(pending, set())

    def test_no_exclusion_overlaps_a_change(self):
        """An excluded message with a changed field inside it (or a changed message with an excluded field inside)
        says two things about the same field."""
        overlaps = set()
        for resource, paths in _excluded().items():
            for excluded in paths:
                for changed in _changes().get(resource, ()):
                    if changed.startswith(excluded + ".") or excluded.startswith(changed + "."):
                        overlaps.add(f"{resource}: {excluded} / {changed}")
        self.assertEqual(overlaps, set())

    def test_exclusions_name_real_fields(self):
        """A stale line (a field Google renamed, removed or made immutable) would hide nothing and mislead."""
        stale = set()
        for resource, paths in _excluded().items():
            changeable = coverage.changeable_paths(_resource(coverage.prefix(resource)), depth=4)
            stale |= {f"{resource}.{path}" for path in paths
                      if not any(c == path or c.startswith(path + ".") for c in changeable)}
        self.assertEqual(stale, set())


if __name__ == "__main__":
    unittest.main()
