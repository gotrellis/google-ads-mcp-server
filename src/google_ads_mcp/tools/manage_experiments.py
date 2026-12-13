"""Tool: manage_experiments — end or promote a running campaign experiment.

Google ends and promotes experiments in the background, so the answer can't confirm the result at once; it says so,
and the experiment's status is read later with search. Creating an experiment (choosing arms, traffic split, dates) is
done in Google Ads.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _engine
from ._engine import ItemChange

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {}  # schedules, ends and promotes experiments: actions, not field changes

TOOL = Tool(
    name="manage_experiments",
    description=(
        "Campaign experiments: operation END (stop it, keep the original campaign) or PROMOTE (apply the experiment's "
        "changes to the original campaign), items [{experiment_id}]. Google runs both in the background; check the "
        "experiment's status with search afterwards. Creating experiments is done in Google Ads." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["END", "PROMOTE"]},
            "items": {"type": "array", "items": {"type": "object", "properties": {"experiment_id": {"type": "string"}},
                                                 "required": ["experiment_id"]}},
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation", "items"],
    },
)


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    if operation not in ("END", "PROMOTE"):
        raise ValueError("Only END and PROMOTE are offered; creating an experiment is done in Google Ads.")
    names = [f"customers/{cid}/experiments/{_area.digits(i.get('experiment_id'), 'experiment_id')}" for i in _area.items_of(arguments)]
    verb = "end" if operation == "END" else "promote into the original campaign"
    changes = [ItemChange(resource="experiment", key=rn, operation="UPDATE", fields={"status": f"({verb})"}, entity="Experiment",
                          name_field="name", labels={"status": "experiment"},
                          warnings=["Google runs this in the background; the status changes within minutes."]) for rn in names]

    refused: dict[int, str] = {}

    def send() -> tuple[dict[int, str], list[Any]]:
        service = client.get_service("ExperimentService")
        failed = refused
        for index, rn in enumerate(names):
            try:
                if operation == "END":
                    service.end_experiment(request={"experiment": rn})
                else:
                    service.promote_experiment(request={"resource_name": rn})
            except Exception as exc:  # each experiment is its own call
                failed[index] = str(exc)[:300]
        return failed, []

    answer = _engine.run(client, cid, changes, validate_only=arguments.get("validate_only", True) is not False,
                         checksum=arguments.get("checksum"), currency="", send=send)
    for index, result in enumerate(answer.get("results", [])):
        if index not in refused:  # sent: the read-back can't show a background job's result yet
            result.pop("now", None)
            result.update(outcome="unknown", reason="Sent to Google, which runs it in the background; read the experiment's "
                          "status with search in a few minutes.")
    if answer.get("results"):
        answer["status"] = "UNKNOWN" if any(r["outcome"] == "unknown" for r in answer["results"]) else answer["status"]
    return [TextContent(type="text", text=json.dumps(answer))]
