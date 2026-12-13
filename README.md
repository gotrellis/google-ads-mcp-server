# google-ads-mcp

Model Context Protocol server for the Google Ads API. Spawned as a
stdio subprocess by [clio-idx](https://github.com/gotrellis/clio-idx)
(`api/utils/mcp_config.py`) with per-org OAuth credentials passed as
environment variables.

Pairs with `clio-idx`'s `feat/google-ads-oauth` branch (and
`clio-fe`'s `feat/google-ads-oauth-fe`).

## How it's wired

clio-idx passes the per-connector OAuth `client_id` / `client_secret` /
`refresh_token` directly as environment variables (in-memory, no
credentials file on disk), then spawns `google-ads-mcp` over stdio.
This server reads those env vars, builds a `GoogleAdsClient`, and
exposes tools via the MCP protocol.

### Required env vars

| Var | Meaning |
|---|---|
| `GOOGLE_ADS_CLIENT_ID` | OAuth2 client ID. |
| `GOOGLE_ADS_CLIENT_SECRET` | OAuth2 client secret. |
| `GOOGLE_ADS_REFRESH_TOKEN` | OAuth2 refresh token for the connected account. |
| `GOOGLE_ADS_DEVELOPER_TOKEN` | Google Ads API developer token. |
| `GOOGLE_ADS_API_VERSION` | Google Ads API version every call uses, e.g. `v26`. Required. |
| `GOOGLE_ADS_ACCOUNTS` | Optional JSON object: customer id → `{login_customer_id, name, currency_code}`. When set, each call's `customer_id` must be one of these (others are refused), its manager id comes from here, and `list_accessible_customers` returns these accounts. |
| `GOOGLE_ADS_LOGIN_CUSTOMER_ID` | Optional MCC customer ID, used only when `GOOGLE_ADS_ACCOUNTS` is not set. Only honored when numeric. |

## Tools

| Name | Purpose |
|---|---|
| `list_accessible_customers` | List the customer accounts the authenticated user can access. |
| `search` | Structured GAQL read: `resource` + `fields` (+ optional `conditions` / `orderings` / `limit`); the server assembles the GAQL. Rows are keyed by the selected dotted field names (enums as names). This is the read path clio-idx uses. |
| `gaql_search` | Run a raw GAQL query string against a customer. |
| `check_fields` | Check fields against a FROM resource before a search: compatible, filterable, sortable, type, enum values (GoogleAdsFieldService; no account). |
| `keyword_ideas` | Keyword Planner ideas from seed keywords, a url, both, or a site: monthly searches, trend, competition, top-of-page bid range (account currency), concept labels. Paced to 1 call/s per account. Read-only. |
| `keyword_volumes` | Keyword Planner numbers for exact keywords (up to 10,000), with close variants. Read-only. |
| `find_locations` | Google location ids for place names (SuggestGeoTargetConstants), for the two keyword tools. No account. |
| `manage_campaigns` | Campaign status, name, dates, bid strategy and targets, budget link, networks, EU political ads declaration, conversion goals. |
| `manage_budgets` | Budget daily amount (by campaign or budget; shared budgets named), create a shared budget. |
| `manage_ad_groups` | Ad group status, name, default max CPC. |
| `manage_ads` | Responsive search ads: status, headlines, descriptions, landing page (in place); create (paused by default). |
| `manage_keywords` | Add (duplicates skipped), status, bid, landing page, remove. Text/match type can't change in place. |
| `manage_negative_keywords` | Negatives at campaign, ad group or shared-list level (Google PR #153 inputs); blocked keywords and list reach shown. |
| `manage_shared_negative_lists` | Create a shared negative list; attach/detach it to campaigns. |
| `manage_targeting` | Locations, ad schedule, device adjustments, audiences (observation), languages, brand exclusions, bid adjustments. |
| `manage_recommendations` | Apply recommendation types whose change can be shown in full; dismiss any. |
| `manage_asset_groups` | Performance Max asset group status; link/unlink assets. |
| `manage_product_groups` | Shopping product group bids. |
| `manage_assets` | Sitelinks, callouts, structured snippets: create and link (atomic), unlink. |
| `create_campaign_structure` | Launch a Search campaign (budget, settings, targeting, assets, ad groups, keywords, ads) or add ad groups to one, in one all-or-nothing request; guided by the launch steps (`NEEDS_ANSWERS`), previewed by Google, created paused, read back. |
| `manage_experiments` | End or promote an experiment (runs in the background at Google). |
| `manage_labels`, `manage_label_associations` | Labels and label links, with Google's own inputs. |

### How every write works

All `manage_*` tools run on one engine (`tools/_engine.py`), following Google's own Ads MCP server conventions:

1. **Preview** (`validate_only`, the default): Google validates the change without applying it; the current value of
   every field the change touches is read; the answer lists `change_items` (item, field, current, new, warnings) and a
   `checksum` over the account, the change and those current values. Nothing changes.
2. **Confirm** (`validate_only: false` + the checksum, after a person approves): the current values are read again —
   if the item changed in Google Ads since the preview the answer is `STALE` and nothing is written. Otherwise the change
   is sent and every item is read back: `applied` (matches), `not_applied` (Google's reason, or the value Google kept) or
   `unknown` (could not be confirmed). Nothing else counts as done.

Only the fields asked for are in the update mask. Amounts are in the account's currency; a change more than 5× up or
down needs `allow_large_change`, and absolute ceilings (`GOOGLE_ADS_MAX_CPC_BID_MICROS`, `GOOGLE_ADS_MAX_AMOUNT_MICROS`,
in US dollar micros, scaled to the account's currency by `tools/_limits.py` `FACTORS`) catch unit mistakes. Recommendations have no dry run at Google, so their preview is built from reads and only types that
show every value they change are applied.

Writes call the official `google-ads` SDK mutate services directly. Pass
`validate_only=true` on a write for a dry run (the API validates without
applying; no resource names are returned).

### Adding a tool

Drop a module in `src/google_ads_mcp/tools/` exporting `TOOL` (an
`mcp.types.Tool`) and `call(client, arguments) -> list[TextContent]`, then add
it to `TOOL_MODULES` in `server.py`. **Let errors propagate** — raise rather
than returning an `{"error": ...}` payload — so the MCP SDK marks the result
`isError=true`, which is how the parent (clio-idx) detects failures.

## Local install (for clio-idx development)

In `clio-idx`'s `pyproject.toml`:

```toml
dependencies = [
    # …
    "google-ads-mcp",
]

[tool.uv.sources]
google-ads-mcp = { path = "../google-ads-mcp-server", editable = true }
```

Then `uv sync` and the `google-ads-mcp` executable appears in
`.venv/bin/`.

## Tests

```bash
uv run python -m unittest discover -s tests
```

`tests/test_server.py` builds the server for real, so an `mcp` release that
changes the decorator API fails the suite instead of only failing at runtime.

### MCP SDK version

The `mcp` dependency is capped at `<2.0.0`. `mcp` 2.x removed the
`Server.list_tools()` / `Server.call_tool()` decorators this server registers
its handlers with, so `_build_server()` raises `AttributeError` on startup
under 2.x. Lifting the cap means porting `server.py` to the 2.x API first.
