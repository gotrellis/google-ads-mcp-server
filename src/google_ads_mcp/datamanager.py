"""Customer Match members through Google's Data Manager API (REST), the only way in for a token not already using
Customer Match in the Google Ads API since 2026-04-01. Not a tool: ``manage_audiences`` calls it.

Members arrive hashed (SHA-256, hex; Qore hashes in Clio), so nothing here ever sees a raw email, phone or name, and
nothing logs a member's values, hashed or not: counts only. Shapes from developers.google.com/data-manager/api:
``audienceMembers:ingest`` / ``audienceMembers:remove`` (at most 10,000 members a request) and
``requestStatus:retrieve``. Google has no dry run that checks the list itself, so a preview sends nothing.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession, Request

from .client import scoped_credentials

logger = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/datamanager"
BASE = "https://datamanager.googleapis.com/v1"
#: Google: "At most 10000 AudienceMember resources can be sent in a single request."
MAX_MEMBERS = 10_000
TIMEOUT = 120

NO_SCOPE = "This connection can't send customer lists yet. Reconnect Google Ads and allow customer lists."
UNHASHED = "Customer details must arrive hashed; attach the file in chat so Qore hashes it."
#: Every ingest sends termsOfService ACCEPTED (Google requires it), so every add's card says so.
TERMS = "Sending this list accepts Google's Customer Match terms."
#: How a refused batch's message starts.
REFUSED = "Google refused it: "
#: An upload Google accepted that it hasn't finished (or whose status can't be read yet): applied, never unknown, so
#: nobody previews and uploads it again.
MATCHING = "Google is still matching these customers; the list's size updates within 24 hours."

#: Member key -> Google's identifier (address parts go in one ``address``). Country and postal code are sent as they
#: are: Google takes them unhashed.
HASHED = {"email_sha256": "emailAddress", "phone_sha256": "phoneNumber",
          "first_name_sha256": "givenName", "last_name_sha256": "familyName"}
ADDRESS = ("first_name_sha256", "last_name_sha256", "country_code", "postal_code")
CONTACTS = ("email_sha256", "phone_sha256")
MAX_IDENTIFIERS = 10
_HEX64 = re.compile(r"[0-9a-f]{64}")
#: Postal and country codes go to Google unhashed, so anything else (a mis-mapped email or name column) is refused.
_POSTAL = re.compile(r"[A-Za-z0-9 -]{1,16}")


class SendFailed(Exception):
    """A send Google refused or that got no answer. ``sent``: request ids of the batches Google took before it;
    ``unsure``: no answer (transport or Google's own error), so the batch may have arrived."""

    def __init__(self, message: str, sent: list[str], unsure: bool):
        super().__init__(message)
        self.sent, self.unsure = sent, unsure


def member(entry: Any, where: str) -> dict[str, Any]:
    """One member as Google takes it. Anything that is not a 64-character lowercase hex hash is refused, in words
    that never repeat the value."""
    if not isinstance(entry, dict) or set(entry) - {*HASHED, *ADDRESS}:
        raise ValueError(UNHASHED)
    given = {k: str(v).strip() for k, v in entry.items() if v not in (None, "", []) and k not in CONTACTS}
    # An email or phone may be one hash or a list of them (a customer can have several).
    many = {k: [str(x).strip() for x in (entry[k] if isinstance(entry[k], list) else [entry[k]]) if x not in (None, "")]
            for k in CONTACTS if k in entry}
    if any(k in HASHED and not _HEX64.fullmatch(v) for k, v in given.items()) or \
            any(not _HEX64.fullmatch(v) for vs in many.values() for v in vs):
        raise ValueError(UNHASHED)
    if "postal_code" in given and not _POSTAL.fullmatch(given["postal_code"]):
        raise ValueError(f"{where}: A postal code must be letters, digits, spaces or hyphens.")
    if "country_code" in given and not re.fullmatch(r"[A-Za-z]{2}", given["country_code"]):
        raise ValueError(f"{where}: A country code is 2 letters.")
    ids: list[dict[str, Any]] = [{HASHED[k]: v} for k, vs in many.items() for v in dict.fromkeys(vs)]  # a repeat once
    if any(k in given for k in ADDRESS):
        if not all(k in given for k in ADDRESS):
            raise ValueError(f"{where}: an address needs first_name_sha256, last_name_sha256, country_code (2 letters) "
                             "and postal_code.")
        ids.append({"address": {"givenName": given["first_name_sha256"], "familyName": given["last_name_sha256"],
                                "regionCode": given["country_code"].upper(), "postalCode": given["postal_code"]}})
    if len(ids) > MAX_IDENTIFIERS:  # Google: at most 10 userIdentifiers per AudienceMember
        raise ValueError(f"{where}: A customer can carry at most {MAX_IDENTIFIERS} emails, phones and an address.")
    if not ids:
        raise ValueError(f"{where}: a customer needs an email, a phone or an address.")
    return {"userData": {"userIdentifiers": ids}}


def _refresh(credentials: Any) -> None:
    credentials.refresh(Request())


def authorize(credentials: Any) -> Any:
    """The connection's credentials for the Data Manager API; refused in words when it never allowed customer lists."""
    scoped = scoped_credentials(credentials, SCOPE)
    try:
        _refresh(scoped)
    except RefreshError:
        raise ValueError(NO_SCOPE) from None
    if scoped.granted_scopes is not None and SCOPE not in scoped.granted_scopes:
        raise ValueError(NO_SCOPE)
    return scoped


def session(credentials: Any) -> Any:
    """One authorized session (one token refresh) for a call's sends and status reads; refused in words when the
    connection never allowed customer lists."""
    return AuthorizedSession(authorize(credentials))


def _google_message(response: Any) -> str:
    try:
        message = str(response.json().get("error", {}).get("message") or "")
    except Exception:
        message = ""
    # Google's words can quote a value it refused: never pass a hash on.
    return re.sub(r"[0-9a-fA-F]{64}", "(hidden)", message)[:300] or f"HTTP {response.status_code}"


def _request_id(response: Any) -> str:
    """The request id of a batch Google took (200); "" when its answer isn't readable JSON (taken all the same)."""
    try:
        return str(response.json().get("requestId") or "")
    except (ValueError, AttributeError):  # not JSON, or not an object: the batch was taken, only its id is lost
        return ""


def _send(path: str, http: Any, customer_id: str, list_id: str, members: list[dict], extra: dict[str, Any],
          login_customer_id: str | None) -> dict[str, Any]:
    built = [member(m, f"Customer {i + 1}") for i, m in enumerate(members)]
    destination: dict[str, Any] = {"operatingAccount": {"accountType": "GOOGLE_ADS", "accountId": customer_id}}
    if login_customer_id and login_customer_id != customer_id:  # reached through a manager account
        destination["loginAccount"] = {"accountType": "GOOGLE_ADS", "accountId": login_customer_id}
    destination["productDestinationId"] = list_id
    batches = [built[i:i + MAX_MEMBERS] for i in range(0, len(built), MAX_MEMBERS)]
    logger.info("Data Manager %s: %d members in %d batches", path, len(built), len(batches))
    sent: list[str] = []
    for batch in batches:
        body = {"destinations": [destination], "audienceMembers": batch, "encoding": "HEX", **extra}
        try:
            response = http.post(f"{BASE}/{path}", json=body, timeout=TIMEOUT)
        except Exception as exc:  # transport: the batch may or may not have arrived
            raise SendFailed(f"No answer from Google ({type(exc).__name__}).", sent, unsure=True) from None
        if response.status_code == 403:
            raise SendFailed(NO_SCOPE, sent, unsure=False)
        if response.status_code >= 500:
            raise SendFailed(f"No answer from Google ({_google_message(response)}).", sent, unsure=True)
        if response.status_code >= 400:
            raise SendFailed(f"{REFUSED}{_google_message(response)}", sent, unsure=False)
        sent.append(_request_id(response))
    return {"request_ids": sent, "batches": len(batches)}


def ingest(http: Any, customer_id: str, list_id: str, members: list[dict], consent_given: bool, *,
           login_customer_id: str | None = None) -> dict[str, Any]:
    """Add members to a customer list (``http``: a ``session``). Consent given: both kinds granted; not given: left
    unspecified (never denied), and Google uses only the customers outside Europe."""
    extra: dict[str, Any] = {"termsOfService": {"customerMatchTermsOfServiceStatus": "ACCEPTED"}}
    if consent_given:
        extra["consent"] = {"adUserData": "CONSENT_GRANTED", "adPersonalization": "CONSENT_GRANTED"}
    return _send("audienceMembers:ingest", http, customer_id, list_id, members, extra, login_customer_id)


def remove(http: Any, customer_id: str, list_id: str, members: list[dict], *,
           login_customer_id: str | None = None) -> dict[str, Any]:
    """Take members off a customer list (``http``: a ``session``)."""
    return _send("audienceMembers:remove", http, customer_id, list_id, members, {}, login_customer_id)


def status(http: Any, request_id: str) -> dict[str, Any]:
    """Google's processing status of one request (``requestStatus:retrieve``), on the call's ``session``."""
    response = http.get(f"{BASE}/requestStatus:retrieve", params={"requestId": request_id}, timeout=TIMEOUT)
    if response.status_code >= 400:
        raise RuntimeError(_google_message(response))
    return response.json()


def _words(reason: str) -> str:
    return re.sub(r"^PROCESSING_(ERROR|WARNING)_REASON_", "", reason).lower().replace("_", " ")


def outcome(answers: list[dict[str, Any]], sizes: list[int] | tuple = (), total: int | None = None) -> tuple[str, str]:
    """(applied | not_applied, reason) from each batch's status (``sizes``: customers per batch): every batch failed
    is not applied, with Google's reasons (counts only); otherwise applied, with what Google refused, and the matching
    note while a batch is still processing. Google may leave a refusal's counts out: the batch is named instead.
    ``total``: how many batches the send had, when ``answers`` are only the first ones (the rest refused or unsent)."""
    states, refused, unexplained = [], {}, []
    for i, answer in enumerate(answers):
        size = sizes[i] if i < len(sizes) else 0
        batch = f"batch {i + 1} of {total or len(answers)}" + (f" ({size:,} customer{'' if size == 1 else 's'})" if size else "")
        for destination in answer.get("requestStatusPerDestination") or [{}]:
            state = destination.get("requestStatus") or "REQUEST_STATUS_UNKNOWN"
            states.append(state)
            counts = (destination.get("errorInfo") or {}).get("errorCounts") or []
            for count in counts:
                reason = _words(str(count.get("reason") or "unknown"))
                refused[reason] = refused.get(reason, 0) + int(count.get("recordCount") or 0)
            if not counts and state == "FAILED":
                unexplained.append(f"{batch} refused: no reason given")
            elif not counts and state == "PARTIAL_SUCCESS":
                whole = batch if (total or len(answers)) > 1 else f"the {size:,} customers" if size else "the customers"
                unexplained.append(f"some of {whole} refused: no reason given")
    counted = [f"{n:,} refused: {reason}" for reason, n in refused.items()]
    if all(s == "FAILED" for s in states):
        return "not_applied", f"Google refused them ({'; '.join(counted) or 'no reason given'})."
    shown = "; ".join(counted + unexplained)
    notes = [f"Google took the rest; {shown}."] if shown else []
    if any(s not in ("SUCCESS", "PARTIAL_SUCCESS", "FAILED") for s in states):
        notes.append(MATCHING)
    return "applied", " ".join(notes)
