"""Every v26 recommendation type and what Qore does with it (``recommendation_types.yaml``). Not a tool.

``load()[TYPE]`` is ``{applies, reason, evidence, reads, creates}``: whether manage_recommendations applies it, what
applying does or why it is refused (customer-facing), where that comes from (never shown), what its preview reads, and
whether applying makes something new (Clio holds those for a person in auto-run skills).
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml


@cache
def load() -> dict[str, dict[str, Any]]:
    return yaml.safe_load(Path(__file__).with_suffix(".yaml").read_text(encoding="utf-8"))


def applied() -> list[str]:
    """The types manage_recommendations applies, in the file's order."""
    return [kind for kind, row in load().items() if row["applies"]]
