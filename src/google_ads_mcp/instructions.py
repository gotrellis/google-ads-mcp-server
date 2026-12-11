"""The server's own instructions: Google Ads facts that span several tools, sent to a client once when it connects
(MCP ``instructions``). A fact about one tool lives in that tool's description instead."""

INSTRUCTIONS = """\
Tools: `list_accessible_customers` (usable accounts; other tools need a `customer_id` from it), `search`, `check_fields`, `list_media` (reads), `keyword_ideas`, `keyword_volumes`, `find_locations` (Keyword Planner), \
`manage_*` (changes, one per item kind), `create_campaign_structure` (launches).

Accounts and money
- With several accounts and none named, ask which (or all) before reading.
- Accounts differ in currency: keep `customer.currency_code` with the numbers; never add money across currencies.
- Money fields end in `_micros`: divide by 1,000,000 for the account's currency. Change tools take plain amounts.
- Terms: cost per conversion (CPA, target CPA), conversion value / cost (ROAS, target ROAS), cost per click (CPC). \
ACOS and TACOS are Amazon terms; never use them here.
- A manager account has no campaigns or metrics of its own; read the accounts under it. Show names with ids.

Reporting
- Search terms: `search_term_view` (Search campaigns; low-volume terms hidden). Performance Max: categories with volumes, not \
terms, in `campaign_search_term_insight`.
- Share of voice: `metrics.search_impression_share` and its variants (listed in `search`). No auction insights.
- Quality score: `ad_group_criterion.quality_info.quality_score` on `keyword_view`.
- `metrics.conversions` counts only actions included in "Conversions"; `metrics.all_conversions` counts every action. \
When conversions are zero, check `customer.conversion_tracking_setting.conversion_tracking_status` and \
`all_conversions` before calling it non-converting.

Keyword research
- Before calling an idea new, `search` the account and mark each idea targeted, negative or new: keywords and \
ad-group negatives in `ad_group_criterion` (type KEYWORD, split by `negative`), campaign negatives in \
`campaign_criterion` (negative, KEYWORD), shared lists in `shared_criterion` (`shared_set.type` NEGATIVE_KEYWORDS). \
Compare ignoring case.
- Volumes and bids are Google's estimates. Never add volumes across close variants or total keywords' searches as \
demand (people search several): show the largest.

Changes
- Read an item's state before changing it. Amounts are absolute, in account currency: derive percentages from the \
current value.
- Bids and most bid adjustments do nothing under automated bidding (preview warns): say so, offer Manual CPC.
- `create_campaign_structure` launches Search, Performance Max, Shopping, Demand Gen. A Display ask becomes Demand Gen \
(Display Network). A new custom segment: `manage_custom_segments`, then its id as `custom_audience` in a Demand Gen \
ad group's `audiences`. Customer acquisition/retention: `manage_customer_goals` after launch.
- Console only: Shopping promotion mode, Demand Gen brand guidelines, third-party measurement.
- Answers carry `state`: `status`, `primary_status` (ELIGIBLE, NOT_ELIGIBLE, LIMITED...) and \
`primary_status_reasons` for each item and its ad group or campaign. When a paused parent stops an item serving, say so and offer to enable the parent.
"""
