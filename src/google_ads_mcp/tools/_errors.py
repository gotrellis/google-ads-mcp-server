"""Format Google Ads API errors into concise, actionable messages.

Tool ``call`` functions let exceptions propagate (see ``server.py``): the MCP
SDK turns a raised exception into a ``CallToolResult`` with ``isError=True`` and
the exception's string as the text content, which is how the parent (clio-idx)
detects failures. A raw ``GoogleAdsException`` stringifies to a verbose,
multi-line proto dump, so this collapses it to the per-error messages plus the
request id — what a human (or the parent's error UI) actually needs.
"""

from __future__ import annotations

from typing import Any

from google.ads.googleads.errors import GoogleAdsException

#: Google's refusals that have a known next step, by error code name. Google's own message says what is wrong; this
#: says what to do, so Q can offer the fix instead of only the refusal. Sources: the v26 error enums and the API guides
#: (see the design doc's "Changes that depend on the current state").
FIXES = {
    "MISSING_EU_POLITICAL_ADVERTISING_SELF_DECLARATION": "Set the campaign's EU political ads declaration first "
    "(manage_campaigns eu_political_ads, after asking the user whether it has EU political ads).",
    "EU_POLITICAL_ADVERTISING_DECLARATION_REQUIRED": "A campaign in this account has no EU political ads declaration; "
    "find them with search (campaign.missing_eu_political_advertising_declaration = TRUE) and set it with "
    "manage_campaigns eu_political_ads, asking the user.",
    "CANNOT_CHANGE_BUDGET_PERIOD": "A campaign can't switch between a daily and a total budget; only a new campaign "
    "can have the other kind.",
    "CAMPAIGN_BUDGET_CANNOT_BE_SHARED": "A total budget can't be shared.",
    "CANNOT_MODIFY_START_DATE_IF_ALREADY_STARTED": "The campaign has started, so its start date is fixed; the end "
    "date can still change.",
    "CANNOT_SET_DATE_TO_PAST": "Dates can't be in the past.",
    "CANNOT_CHANGE_BUDGET_ON_CAMPAIGN_WITH_TRIALS": "The campaign has a running experiment; end or promote it first "
    "(manage_experiments).",
    "CAMPAIGN_DURATION_MUST_CONTAIN_ALL_RUNNABLE_TRIALS": "The campaign has a running experiment its dates must "
    "cover; end or promote it first (manage_experiments).",
    "CANNOT_MODIFY_FOR_TRIAL_CAMPAIGN": "This is an experiment's trial campaign; change it through its experiment "
    "(manage_experiments).",
    "CANNOT_REMOVE_ALL_ASSET_GROUPS_FROM_CAMPAIGN": "A Performance Max campaign must keep one active asset group; "
    "enable another first, or pause the campaign.",
    "CAMPAIGN_BUDGET_IN_USE": "Move every campaign off this budget first.",
    "CANT_UPDATE_NEGATIVE": "A negative keyword can't be edited; remove it and add the new one.",
    "CANNOT_OPERATE_ON_REMOVED_ADGROUPAD": "A removed ad can't be changed or brought back; create a new one.",
    "BIDDING_STRATEGY_AND_BUDGET_MUST_BE_ALIGNED": "This budget is tied to a portfolio bid strategy; change them "
    "together in Google Ads.",
    "DUPLICATE_CAMPAIGN_NAME": "Another active or paused campaign has this name. If this launch was just sent and its "
    "outcome was unknown, that campaign may be it: find it with search (campaign.name) before renaming; otherwise "
    "pick another name.",
    "YOUTUBE_VIDEO_REMOVED": "The YouTube video is private, removed or can't be found; it must be Public or Unlisted "
    "on YouTube.",
    "YOUTUBE_VIDEO_TOO_SHORT": "Google needs a longer video here (Performance Max: at least 10 seconds).",
    "YOUTUBE_VIDEO_TOO_LONG": "This video is too long for this place.",
    "YOUTUBE_VIDEO_DURATION_NOT_DEFINED": "YouTube hasn't finished processing this video; try again later.",
    "DUPLICATE_ASSET": "This image or video is already in the account's library; find it with list_media and add it by "
    "asset_id.",
    "CUSTOMER_NOT_ALLOWLISTED": "This account can only change channel prioritization in the Google Ads console.",
    "RECOMMENDATION_ALREADY_APPLIED": "Google's recommendation is no longer current; read the recommendations again.",
    "RECOMMENDATION_ALREADY_DISMISSED": "Google's recommendation is no longer current; read the recommendations again.",
    "RECOMMENDATION_INVALIDATED": "Google's recommendation is no longer current; read the recommendations again.",
}


def _code(error: Any) -> str:
    """The name of a ``GoogleAdsError``'s code (e.g. ``CANNOT_CHANGE_BUDGET_PERIOD``), or "" when it has none."""
    code = getattr(error, "error_code", None)
    try:
        which = type(code).pb(code).WhichOneof("error_code")
        return getattr(getattr(code, which), "name", "") if which else ""
    except (AttributeError, TypeError, ValueError):
        return ""


#: Google's whole message when its error is newer than this API version: its code then reads UNKNOWN.
NEWER_ERROR = "The error code is not in this version."


def _field(error: Any) -> str:
    """The field Google's error points at (e.g. ``bidding_strategy``), or "" when it names none."""
    path = getattr(getattr(error, "location", None), "field_path_elements", None) or []
    return str(getattr(path[-1], "field_name", "") or "") if path else ""


def explain(error: Any) -> str:
    """Google's message for one error, followed by the next step when the error has a known one."""
    fix = FIXES.get(_code(error))
    if error.message == NEWER_ERROR:  # nothing else to go on: say which field Google refused
        field = _field(error)
        fix = (f"Google refused the {field} with an error newer than this API version; check what this "
               "campaign allows for it (its budget type, campaign type and current settings).") if field else ""
    return f"{error.message} {fix}" if fix else error.message


def google_ads_error_message(exc: GoogleAdsException) -> str:
    """Return a one-or-more-line summary of a ``GoogleAdsException``.

    Reads ``exc.failure.errors[].message`` (the actionable text, e.g.
    "Too low.", "Resource was not found.") and the request id. Falls back to
    ``str(exc)`` if the failure carries no per-error messages.
    """
    messages = [
        explain(err)
        for err in getattr(getattr(exc, "failure", None), "errors", []) or []
        if getattr(err, "message", None)
    ]
    detail = "; ".join(messages) if messages else str(exc)
    request_id = getattr(exc, "request_id", None)
    if request_id:
        return f"Google Ads API error (request_id={request_id}): {detail}"
    return f"Google Ads API error: {detail}"
