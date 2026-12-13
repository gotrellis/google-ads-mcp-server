"""Tool: manage_experiments — campaign experiments: create, schedule, end, promote, graduate.

CREATE makes the experiment, its original (control) arm and its test arm; Google then makes a test copy of the
campaign, and the changes asked for are applied to that copy, with the campaign tool's own keys (``manage_campaigns``
builds them, so there is one definition). SCHEDULE starts it. Google runs schedule, end, promote and graduate in the
background, so the answer can't confirm the result at once; the errors Google reports so far are read back in words,
and the experiment's status is read later with search.
"""

from __future__ import annotations

import json
from typing import Any

from google.ads.googleads.v26.enums.types.experiment_metric import ExperimentMetricEnum
from google.ads.googleads.v26.enums.types.experiment_metric_direction import ExperimentMetricDirectionEnum
from mcp.types import TextContent, Tool

from .. import settings
from . import _area, _engine, manage_campaigns
from ._engine import ItemChange

#: v26 resource -> the fields this tool changes (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "Experiment": frozenset({"name", "description", "suffix", "type_", "status", "start_date", "end_date", "goals.metric",
                             "goals.direction"}),
    "ExperimentArm": frozenset({"name", "control", "traffic_split", "campaigns"}),
}

OPERATIONS = ("CREATE", "SCHEDULE", "END", "PROMOTE", "GRADUATE")
#: The base campaign's channel -> the experiment type Google needs for it.
TYPES = {"SEARCH": "SEARCH_CUSTOM", "DISPLAY": "DISPLAY_CUSTOM", "DEMAND_GEN": "DISPLAY_CUSTOM"}
METRICS = settings._names(ExperimentMetricEnum.ExperimentMetric)
DIRECTIONS = settings._names(ExperimentMetricDirectionEnum.ExperimentMetricDirection)

TOOL = Tool(
    name="manage_experiments",
    description=(
        "Campaign experiments. CREATE items [{name, campaign_id (the original campaign), traffic_split_percent (share of "
        "traffic the test copy gets, 1-99), start_date, end_date (YYYY-MM-DD), changes (the test copy's changes, with "
        "manage_campaigns' keys: budget, bidding, tracking_template...), suffix, description, goal_metric, "
        "goal_direction, experiment_type}]: it is made in setup, not running; read it back with search, then SCHEDULE "
        "it (items [{experiment_id}]). END stops it and keeps the original campaign; PROMOTE applies the test copy's "
        "changes to the original; GRADUATE turns the test copy into its own campaigns (items [{experiment_id, "
        "budgets: [{campaign_id (the test campaign), budget_id}]}]; each needs a budget of its own). Google runs "
        "schedule, end, promote and graduate in the background; check the experiment's status with search afterwards."
        + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": list(OPERATIONS)},
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "experiment_id": {"type": "string"},
                "name": {"type": "string"},
                "campaign_id": {"type": "string"},
                "traffic_split_percent": {"type": "integer"},
                "start_date": {"type": "string"},
                "end_date": {"type": "string"},
                "changes": {"type": "object", "description": "manage_campaigns' keys (without campaign_id), applied to the test copy."},
                "suffix": {"type": "string", "description": "Added to the test copy's campaign name; default ' [experiment]'."},
                "description": {"type": "string"},
                "goal_metric": {"type": "string", "enum": list(METRICS)},
                "goal_direction": {"type": "string", "enum": list(DIRECTIONS)},
                "experiment_type": {"type": "string", "description": "Default from the campaign: SEARCH_CUSTOM for Search, DISPLAY_CUSTOM for Display and Demand Gen; give it for other campaigns."},
                "budgets": {"type": "array", "items": {"type": "object", "properties": {"campaign_id": {"type": "string"}, "budget_id": {"type": "string"}}}},
            }}},
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation", "items"],
    },
)


def _create(client: Any, cid: str, index: int, item: dict[str, Any], currency: str) -> tuple[list[ItemChange], dict[str, Any]]:
    """The experiment and its two arms, and the changes for the test copy (validated against the original campaign)."""
    name = str(item.get("name") or "").strip()
    if not name:
        raise ValueError("A new experiment needs a name.")
    split = item.get("traffic_split_percent")
    if isinstance(split, bool) or not isinstance(split, int) or not 1 <= split <= 99:
        raise ValueError("traffic_split_percent is the test copy's share of traffic, a whole number from 1 to 99.")
    start, end = settings.date(item.get("start_date"), "start_date"), settings.date(item.get("end_date"), "end_date")
    if end <= start:
        raise ValueError("The experiment must end after it starts.")
    base = f"customers/{cid}/campaigns/{_area.digits(item.get('campaign_id'), 'campaign_id')}"
    now = _area.current(client, cid, "campaign", base, ["name", "advertising_channel_type"])
    if not now:
        raise ValueError(f"Campaign {base.rsplit('/', 1)[-1]} was not found in this account.")
    kind = str(item.get("experiment_type") or TYPES.get(str(now.get("advertising_channel_type")), "")).upper()
    if not kind:
        raise ValueError("Give experiment_type (e.g. SEARCH_CUSTOM, DISPLAY_CUSTOM) for this kind of campaign.")
    fields: dict[str, Any] = {"name": name, "suffix": str(item.get("suffix") or " [experiment]"), "type_": kind, "status": "SETUP",
                              "start_date": start, "end_date": end}
    if item.get("description"):
        fields["description"] = str(item["description"])
    if item.get("goal_metric"):
        metric = str(item["goal_metric"]).upper()
        direction = str(item.get("goal_direction") or "INCREASE").upper()
        if metric not in METRICS or direction not in DIRECTIONS:
            raise ValueError(f"goal_metric is one of {', '.join(METRICS)}; goal_direction one of {', '.join(DIRECTIONS)}.")
        fields["goals"] = [{"metric": metric, "direction": direction}]
    # The test copy's changes, built by manage_campaigns on the original just to check them and show them.
    arm_changes = item.get("changes") or {}
    if not isinstance(arm_changes, dict):
        raise ValueError("changes is an object of manage_campaigns' keys, e.g. {\"bidding_strategy\": ...}.")
    shown = []
    if arm_changes:
        built = manage_campaigns._campaign(client, cid, {"campaign_id": base.rsplit("/", 1)[-1], **arm_changes})
        if any(c.resource != "campaign" for c in built):
            raise ValueError("An experiment's changes are campaign settings; conversion goals, filters and brand lists are changed on the campaign itself.")
        shown = [f"{_engine._field_label(p)} {_engine._readable(p, v, currency)}" for c in built for p, v in c.fields.items()]
    n = index * 3
    experiment = ItemChange(resource="experiment", key=f"customers/{cid}/experiments/-{n + 1}", operation="CREATE", fields=fields,
                            entity="Experiment", name=name, temp_id=True,
                            warnings=[f"The test copy of the campaign gets: {'; '.join(shown)}." if shown else
                                      "The test copy starts as an exact copy of the campaign.",
                                      "Made in setup, not running: schedule it to start it."])
    arms = [ItemChange(resource="experiment_arm", key=f"customers/{cid}/experimentArms/-{n + 2 + i}", operation="CREATE", temp_id=True,
                       entity="Experiment arm", name=label,
                       fields={"experiment": experiment.key, "name": label, "control": control, "traffic_split": share,
                               **({"campaigns": [base]} if control else {})})
            for i, (label, control, share) in enumerate((("Original", True, 100 - split), ("Test", False, split)))]
    return [experiment, *arms], {"changes": arm_changes, "base": base}


def _apply_changes(client: Any, cid: str, arm: str, changes: dict[str, Any], currency: str) -> list[dict[str, Any]]:
    """Once the experiment exists: the same changes, on the test copy Google made for the treatment arm."""
    copies = _area.current(client, cid, "experiment_arm", arm, ["in_design_campaigns"]).get("in_design_campaigns") or []
    if not copies:
        return [{"name": "Test copy", "outcome": "unknown", "reason": "Google has not made the test copy yet; apply the changes to it with manage_campaigns."}]
    built = manage_campaigns._campaign(client, cid, {"campaign_id": copies[0].rsplit("/", 1)[-1], **changes})
    previewed = _engine.run(client, cid, built, validate_only=True, checksum=None, currency=currency, atomic=True)
    done = _engine.run(client, cid, built, validate_only=False, checksum=previewed["checksum"], currency=currency, atomic=True)
    return done["results"]


ACTIONS = {"END": ("end", "end_experiment", "experiment"), "PROMOTE": ("promote into the original campaign", "promote_experiment", "resource_name"),
           "SCHEDULE": ("schedule to start", "schedule_experiment", "resource_name"),
           "GRADUATE": ("graduate into its own campaigns", "graduate_experiment", "experiment")}


def _async_errors(service: Any, rn: str) -> list[str]:
    try:
        return [str(getattr(e, "message", e))[:300] for e in service.list_experiment_async_errors(request={"resource_name": rn})]
    except Exception:  # the errors are a courtesy: never worth failing a sent change
        return []


def _action(client: Any, cid: str, arguments: dict[str, Any], operation: str) -> dict[str, Any]:
    verb, method, param = ACTIONS[operation]
    items = _area.items_of(arguments)
    names = [f"customers/{cid}/experiments/{_area.digits(i.get('experiment_id'), 'experiment_id')}" for i in items]
    mappings = []
    for item in items:
        maps = [{"experiment_campaign": f"customers/{cid}/campaigns/{_area.digits(b.get('campaign_id'), 'campaign_id')}",
                 "campaign_budget": f"customers/{cid}/campaignBudgets/{_area.digits(b.get('budget_id'), 'budget_id')}"}
                for b in item.get("budgets") or []]
        if maps and operation != "GRADUATE":
            raise ValueError("budgets only go with GRADUATE.")
        mappings.append(maps)
    changes = [ItemChange(resource="experiment", key=rn, operation="UPDATE", fields={"status": f"({verb})"}, entity="Experiment",
                          name_field="name", labels={"status": "experiment"},
                          warnings=["Google runs this in the background; the status changes within minutes."]) for rn in names]
    refused: dict[int, str] = {}

    def send() -> tuple[dict[int, str], list[Any]]:
        service = client.get_service("ExperimentService")
        for index, rn in enumerate(names):
            request: dict[str, Any] = {param: rn}
            if operation == "GRADUATE":
                request["campaign_budget_mappings"] = mappings[index]
            try:
                getattr(service, method)(request=request)
            except Exception as exc:  # each experiment is its own call
                refused[index] = str(exc)[:300]
        return refused, []

    answer = _engine.run(client, cid, changes, validate_only=arguments.get("validate_only", True) is not False,
                         checksum=arguments.get("checksum"), currency="", send=send)
    service = client.get_service("ExperimentService")
    for index, result in enumerate(answer.get("results", [])):
        if index in refused:
            continue
        result.pop("now", None)  # sent: the read-back can't show a background job's result yet
        errors = _async_errors(service, names[index])
        if errors:
            result.update(outcome="not_applied", reason=f"Google took the request but reported: {' | '.join(errors)}")
        else:
            result.update(outcome="unknown", reason="Sent to Google, which runs it in the background; read the experiment's "
                          "status with search in a few minutes.")
    if answer.get("results"):
        outcomes = {r["outcome"] for r in answer["results"]}
        answer["status"] = "UNKNOWN" if "unknown" in outcomes else "NOT_APPLIED" if outcomes == {"not_applied"} else "PARTIAL" if "not_applied" in outcomes else answer["status"]
    return answer


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    if operation not in OPERATIONS:
        raise ValueError("operation must be CREATE, SCHEDULE, END, PROMOTE or GRADUATE.")
    if operation != "CREATE":
        return [TextContent(type="text", text=json.dumps(_action(client, cid, arguments, operation)))]
    currency = str(arguments.get("_account_currency") or "")
    changes: list[ItemChange] = []
    later: list[dict[str, Any]] = []
    for index, item in enumerate(_area.items_of(arguments)):
        made, extra = _create(client, cid, index, item, currency)
        changes += made
        later.append(extra)
    confirming = arguments.get("validate_only", True) is False
    answer = _engine.run(client, cid, changes, validate_only=not confirming, checksum=arguments.get("checksum"), currency=currency,
                         atomic=True)
    if answer.get("status") == "REFUSED":
        raise ValueError("Google refused this change: " + "; ".join(f"{r['name']}: {r['reason']}" if r["name"] else r["reason"] for r in answer["refusals"]))
    if confirming and answer.get("status") == "APPLIED":
        results = answer["results"]
        for index, extra in enumerate(later):
            if extra["changes"]:
                arm = results[index * 3 + 2].get("item_key", "")
                try:
                    answer["results"] += [{**r, "name": f"Test copy: {r.get('name', '')}"} for r in _apply_changes(client, cid, arm, extra["changes"], currency)]
                except Exception as exc:  # the experiment exists: say what is missing, never hide it
                    answer["results"].append({"name": "Test copy", "outcome": "not_applied", "reason": f"The experiment was made, but its changes were not applied to the test copy: {exc}"})
        outcomes = {r["outcome"] for r in answer["results"]}
        answer["status"] = "APPLIED" if outcomes == {"applied"} else "PARTIAL" if "applied" in outcomes else answer["status"]
    if arguments.get("compact"):
        answer = _engine.compact(answer)
    return [TextContent(type="text", text=json.dumps(answer))]
