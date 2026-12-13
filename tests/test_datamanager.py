"""Customer Match members through Google's Data Manager API (HTTP faked): hashed identifiers only, consent, the
datamanager scope, a counts-only preview, and the request status read that settles the item.

Run with: ``uv run python -m unittest tests.test_datamanager``
"""

from __future__ import annotations

import hashlib
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials

from google_ads_mcp import datamanager
from google_ads_mcp.tools import manage_audiences, manage_campaigns
from tests.test_area_campaigns import SharedFake, _state
from tests.test_engine import CID

LIST = f"customers/{CID}/userLists/77"
NO_SCOPE = "This connection can't send customer lists yet. Reconnect Google Ads and allow customer lists."
UNHASHED = "Customer details must arrive hashed; attach the file in chat so Qore hashes it."
TERMS = "Sending this list accepts Google's Customer Match terms."
MATCHING = "Google is still matching these customers; the list's size updates within 24 hours."


def _h(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


EMAIL, PHONE = _h("ana@example.com"), _h("+15551234567")


class _Response:
    def __init__(self, code: int, body: dict):
        self.status_code, self._body = code, body

    def json(self):
        return self._body


class FakeHttp:
    """Stands in for AuthorizedSession: ingest/remove answer a request id (or ``refuse``), status answers ``states``."""

    def __init__(self, states=("SUCCESS",), refuse: int | None = None, errors=(), lose=False, status_down=False):
        self.calls: list[tuple[str, str, dict]] = []
        self.states, self.refuse, self.errors = list(states), refuse, list(errors)
        self.lose, self.status_down = lose, status_down

    def __call__(self, credentials):  # AuthorizedSession(credentials)
        self.credentials = credentials
        return self

    def post(self, url, json=None, timeout=None):
        self.calls.append(("POST", url, json))
        if self.lose:  # the connection drops mid-send: Google may or may not have the batch
            raise ConnectionError("connection reset")
        if self.refuse:
            return _Response(self.refuse, {"error": {"code": self.refuse, "message": "The caller does not have permission"}})
        return _Response(200, {"requestId": f"req-{len(self.calls)}"})

    def get(self, url, params=None, timeout=None):
        self.calls.append(("GET", url, params))
        if self.status_down:
            return _Response(503, {"error": {"message": "unavailable"}})
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return _Response(200, {"requestStatusPerDestination": [
            {"requestStatus": state, **({"errorInfo": {"errorCounts": self.errors}} if self.errors else {})}]})


def _client(ads=None):
    creds = Credentials(None, refresh_token="r", client_id="c", client_secret="s", token_uri="https://oauth2.googleapis.com/token")
    ads = ads or SharedFake(_state(**{LIST: ("user_list", {"name": "Past buyers", "type_": "CRM_BASED"})}))
    return SimpleNamespace(get_service=lambda name: ads, credentials=creds, login_customer_id=None)


def _members_call(client, http, refresh=None, **args):
    item = {"kind": "CUSTOMER_LIST", "action": "ADD_MEMBERS", "user_list_id": "77",
            "members": [{"email_sha256": EMAIL, "phone_sha256": PHONE}], "consent_given": True}
    item |= args.pop("item", {})
    with mock.patch.object(datamanager, "AuthorizedSession", http), \
            mock.patch.object(datamanager, "_refresh", refresh or (lambda credentials: None)):
        return json.loads(manage_audiences.call(client, {"customer_id": CID, "items": [item], **args})[0].text)


class DataManagerTests(unittest.TestCase):
    def test_ingest_sends_hashes_and_consent(self):
        http = FakeHttp()
        member = {"email_sha256": EMAIL, "phone_sha256": PHONE, "first_name_sha256": _h("ana"),
                  "last_name_sha256": _h("diaz"), "country_code": "us", "postal_code": "94043"}
        with mock.patch.object(datamanager, "AuthorizedSession", http), \
                mock.patch.object(datamanager, "_refresh", lambda credentials: None), \
                self.assertLogs("google_ads_mcp.datamanager", "INFO") as logs:
            sent = datamanager.ingest(_client().credentials, CID, "77", [member], True, login_customer_id="1112223333")
        method, url, body = http.calls[0]
        self.assertEqual((method, url), ("POST", "https://datamanager.googleapis.com/v1/audienceMembers:ingest"))
        self.assertEqual(body["destinations"], [{"operatingAccount": {"accountType": "GOOGLE_ADS", "accountId": CID},
                                                 "loginAccount": {"accountType": "GOOGLE_ADS", "accountId": "1112223333"},
                                                 "productDestinationId": "77"}])
        self.assertEqual(body["audienceMembers"], [{"userData": {"userIdentifiers": [
            {"emailAddress": EMAIL}, {"phoneNumber": PHONE},
            {"address": {"givenName": _h("ana"), "familyName": _h("diaz"), "regionCode": "US", "postalCode": "94043"}}]}}])
        self.assertEqual(body["consent"], {"adUserData": "CONSENT_GRANTED", "adPersonalization": "CONSENT_GRANTED"})
        self.assertEqual((body["encoding"], body["termsOfService"]), ("HEX", {"customerMatchTermsOfServiceStatus": "ACCEPTED"}))
        self.assertEqual(sent, {"request_ids": ["req-1"], "batches": 1})
        self.assertNotIn(EMAIL, "".join(logs.output))  # counts only, never a hash
        self.assertIn(datamanager.SCOPE, http.credentials.scopes)

        http = FakeHttp()
        with mock.patch.object(datamanager, "AuthorizedSession", http), \
                mock.patch.object(datamanager, "_refresh", lambda credentials: None):
            sent = datamanager.ingest(_client().credentials, CID, "77", [{"email_sha256": EMAIL}] * 10_001, False)
            datamanager.remove(_client().credentials, CID, "77", [{"email_sha256": EMAIL}])
        self.assertEqual(sent["batches"], 2)  # Google takes at most 10,000 members per request
        self.assertEqual([len(c[2]["audienceMembers"]) for c in http.calls], [10_000, 1, 1])
        self.assertNotIn("consent", http.calls[0][2])  # not given: left unspecified, never denied
        self.assertNotIn("loginAccount", http.calls[0][2]["destinations"][0])
        self.assertEqual(http.calls[2][1], "https://datamanager.googleapis.com/v1/audienceMembers:remove")
        self.assertNotIn("termsOfService", http.calls[2][2])

    def test_unhashed_value_refused(self):
        for member in ({"email_sha256": "ana@example.com"}, {"email_sha256": EMAIL.upper()}, {"email": EMAIL},
                       {"phone_sha256": "+15551234567"}, {"first_name_sha256": "Ana", "last_name_sha256": _h("diaz"),
                                                          "country_code": "US", "postal_code": "94043"}):
            http = FakeHttp()
            with self.subTest(member=member), self.assertRaises(ValueError) as caught:
                _members_call(_client(), http, item={"members": [{"email_sha256": EMAIL}, member]})
            self.assertEqual(str(caught.exception), UNHASHED)
            self.assertEqual(http.calls, [])
        with self.assertRaisesRegex(ValueError, "address needs"):
            _members_call(_client(), FakeHttp(), item={"members": [{"first_name_sha256": _h("ana")}]})
        # Postal and country codes go unhashed: a mis-mapped column (an email, a name) must never go out in the clear.
        address = {"first_name_sha256": _h("ana"), "last_name_sha256": _h("diaz"), "country_code": "US", "postal_code": "94043"}
        for key, value, words in (("postal_code", "ana@example.com", "A postal code must be letters, digits, spaces or hyphens."),
                                  ("postal_code", "Ana Maria Diaz-Lopez", "A postal code must be letters, digits, spaces or hyphens."),
                                  ("country_code", "USA", "A country code is 2 letters."),
                                  ("country_code", "a@", "A country code is 2 letters.")):
            http = FakeHttp()
            with self.subTest(key=key, value=value), self.assertRaises(ValueError) as caught:
                _members_call(_client(), http, item={"members": [{**address, key: value}]})
            self.assertIn(words, str(caught.exception))
            self.assertNotIn(value, str(caught.exception))
            self.assertEqual(http.calls, [])
        for postal in ("SW1A 1AA", "10115", "K1A-0B1"):
            _members_call(_client(), FakeHttp(), item={"members": [{**address, "postal_code": postal}]})

    def test_missing_scope_refused_in_words(self):
        client = _client()

        def no_scope(credentials):
            raise RefreshError("invalid_scope: Bad Request")

        with self.assertRaises(ValueError) as caught:
            _members_call(client, FakeHttp(), refresh=no_scope)
        self.assertEqual(str(caught.exception), NO_SCOPE)
        # The same connection's other tools keep working.
        out = json.loads(manage_campaigns.call(client, {"customer_id": CID, "_account_currency": "USD",
                                                        "items": [{"campaign_id": "11", "status": "PAUSED"}]})[0].text)
        self.assertEqual(out["status"], "PROPOSED")
        # Google's own 403 on the send says the same words.
        preview = _members_call(client, FakeHttp())
        out = _members_call(client, FakeHttp(refuse=403), validate_only=False, checksum=preview["checksum"])
        self.assertEqual((out["status"], out["results"][0]["outcome"], out["results"][0]["reason"]),
                         ("NOT_APPLIED", "not_applied", NO_SCOPE))

    def test_preview_is_counts_only(self):
        members = [{**({"email_sha256": _h(f"c{i}@example.com")} if i < 1180 else {}),
                    **({"phone_sha256": _h(f"+1555{i:07d}")} if i >= 630 else {})} for i in range(1240)]
        http = FakeHttp()
        out = _members_call(_client(), http, item={"members": members})
        self.assertEqual(out["status"], "PROPOSED")
        self.assertTrue(out["checksum"])
        self.assertEqual(http.calls, [])  # Google has no dry run: nothing is sent
        lines = [(line["entity_readable"], line["primary_key_readable"], line["field_readable"], line["value_readable"])
                 for line in out["change_items"]]
        self.assertEqual(out["change_items"][0]["warnings"], [TERMS])
        self.assertEqual(lines, [
            ("Customer list", "Past buyers", "customers added", "1,240 customers: 1,180 emails, 610 phones."),
            ("Customer list", "Past buyers", "Your customers agreed to receive marketing from you", "Yes")])
        text = json.dumps(out)
        self.assertNotIn(members[0]["email_sha256"], text)
        self.assertNotIn(members[-1]["phone_sha256"], text)

        out = _members_call(_client(), FakeHttp(), item={"members": members * 9, "consent_given": False})
        self.assertEqual(out["change_items"][1]["value_readable"], "No: Google uses only the customers outside Europe")
        self.assertEqual(out["change_items"][0]["batches"], 2)
        self.assertEqual(out["change_items"][0]["warnings"][0], TERMS)  # every add accepts Google's terms
        self.assertIn("2 batches", out["change_items"][0]["warnings"][1])

        out = _members_call(_client(), FakeHttp(), item={"action": "REMOVE_MEMBERS", "user_list_id": None, "list_id": "77", "members": [{"email_sha256": EMAIL}]})
        self.assertEqual([(line["field_readable"], line["value_readable"]) for line in out["change_items"]],
                         [("customers removed", "1 customer: 1 email.")])
        self.assertEqual(out["change_items"][0]["warnings"], [])  # removing accepts no terms

    def test_status_read_settles_item(self):
        client = _client()
        preview = _members_call(client, FakeHttp())
        for states, errors, outcome in (
            (("SUCCESS",), (), "applied"),
            (("PARTIAL_SUCCESS",), ({"recordCount": "3", "reason": "INVALID_PHONE_NUMBER"},), "applied"),
            (("FAILED",), ({"recordCount": "1", "reason": "INVALID_EMAIL_ADDRESS"},), "not_applied"),
            (("PROCESSING",), (), "applied"),  # accepted, no errors, still matching: never unknown
        ):
            http = FakeHttp(states, errors=errors)
            with self.subTest(states=states):
                out = _members_call(client, http, validate_only=False, checksum=preview["checksum"])
                result, = out["results"]
                self.assertEqual(result["outcome"], outcome)
                self.assertEqual((result["name"], result["request_ids"]), ("Past buyers", ["req-1"]))
                post, get = http.calls
                self.assertEqual(post[2]["audienceMembers"],
                                 [{"userData": {"userIdentifiers": [{"emailAddress": EMAIL}, {"phoneNumber": PHONE}]}}])
                self.assertEqual((get[1], get[2]), ("https://datamanager.googleapis.com/v1/requestStatus:retrieve",
                                                    {"requestId": "req-1"}))
                if errors:
                    self.assertIn("invalid", result["reason"])
                    self.assertNotIn(EMAIL, json.dumps(out))  # counts and reasons only
                if states == ("PROCESSING",):
                    self.assertEqual((out["status"], result["reason"]), ("APPLIED", MATCHING))
        # Accepted, but its status can't be read yet: still applied, still matching.
        out = _members_call(client, FakeHttp(status_down=True), validate_only=False, checksum=preview["checksum"])
        self.assertEqual((out["results"][0]["outcome"], out["results"][0]["reason"]), ("applied", MATCHING))
        # Only a send that lost its connection is unknown.
        out = _members_call(client, FakeHttp(lose=True), validate_only=False, checksum=preview["checksum"])
        self.assertEqual((out["status"], out["results"][0]["outcome"]), ("UNKNOWN", "unknown"))
        stale = _members_call(client, FakeHttp(), validate_only=False, checksum=preview["checksum"],
                              item={"consent_given": False})
        self.assertEqual(stale["status"], "STALE")


if __name__ == "__main__":
    unittest.main()


class OutcomeTests(unittest.TestCase):
    """A refused batch never disappears from the result, even when Google gives no counts for it."""

    @staticmethod
    def _batch(state, counts=()):
        return {"requestStatusPerDestination": [
            {"requestStatus": state, **({"errorInfo": {"errorCounts": list(counts)}} if counts else {})}]}

    def test_a_refused_batch_without_counts_is_named(self):
        b = self._batch
        self.assertEqual(datamanager.outcome([b("FAILED"), b("SUCCESS")], [10_000, 400]),
                         ("applied", "Google took the rest; batch 1 of 2 (10,000 customers) refused: no reason given."))
        self.assertEqual(datamanager.outcome([b("SUCCESS"), b("FAILED"), b("PROCESSING")], [10_000, 10_000, 5]),
                         ("applied", "Google took the rest; batch 2 of 3 (10,000 customers) refused: no reason given. "
                          "Google is still matching these customers; the list's size updates within 24 hours."))
        self.assertEqual(datamanager.outcome([b("PARTIAL_SUCCESS")], [1_240]),
                         ("applied", "Google took the rest; some of the 1,240 customers refused: no reason given."))
        self.assertEqual(datamanager.outcome([b("FAILED"), b("FAILED")], [10_000, 3]),
                         ("not_applied", "Google refused them (no reason given)."))
        self.assertEqual(datamanager.outcome([b("PARTIAL_SUCCESS", [{"recordCount": "3", "reason": "INVALID_EMAIL"}])], [9]),
                         ("applied", "Google took the rest; 3 refused: invalid email."))
