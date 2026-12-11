"""The server's own instructions: Google Ads facts that span several tools, sent to a client once when it connects
(MCP ``instructions``). A fact about one tool lives in that tool's description instead."""

INSTRUCTIONS = """\
Tools: `list_accessible_customers` (the accounts this connection may use; the others need a `customer_id` from it), `search`, `check_fields` and `list_media` (reads), `keyword_ideas`, `keyword_volumes` and `find_locations` (Keyword Planner), \
`manage_*` (changes, one tool per kind of item) and `create_campaign_structure` (launches).

Accounts and money
- With several accounts and none named, ask which one (or all) before reading.
- Each account has its own currency: keep `customer.currency_code` with its numbers and never add money across \
currencies.
- Money fields end in `_micros`: divide by 1,000,000 for the account's currency. Change tools take plain amounts.
- Google Ads terms: cost per conversion (CPA, target CPA), conversion value / cost (ROAS, target ROAS), cost per click \
(CPC). ACOS and TACOS are Amazon terms; never use them here.
- A manager account has no campaigns or metrics of its own; read the advertiser accounts under it.
- Show names next to ids.

Reporting
- Search terms: `search_term_view` (Search campaigns; low-volume terms are hidden for privacy). Performance Max gives \
search-term categories with volumes, not terms: `campaign_search_term_insight`.
- Share of voice: `metrics.search_impression_share`, `metrics.search_budget_lost_impression_share`, \
`metrics.search_rank_lost_impression_share`, `metrics.search_top_impression_share`, \
`metrics.search_absolute_top_impression_share` (fractions 0-1). Auction insights are not available.
- Quality score: `ad_group_criterion.quality_info.quality_score` on `keyword_view`.
- `metrics.conversions` counts only the actions included in "Conversions"; `metrics.all_conversions` counts every \
action. When conversions are zero, check `customer.conversion_tracking_setting.conversion_tracking_status` and \
`all_conversions` before calling an account non-converting.

Keyword research
- Before calling an idea new, read what the account has with `search` and mark each idea targeted, negative or new: \
keywords and ad-group negatives from `ad_group_criterion` (type KEYWORD, split by `negative`), campaign negatives from \
`campaign_criterion` (negative, type KEYWORD), shared lists from `shared_criterion` (`shared_set.type` \
NEGATIVE_KEYWORDS). Compare text case-insensitively.
- Volumes and bids are Google's estimates. Never add volumes across close variants, and never total searches across \
keywords as demand (the same people search several): show the largest terms.

Changes
- Read the item's state before choosing a change. Amounts are absolute, in the account's currency: work out a \
percentage from the current value.
- Bids and most bid adjustments do nothing under automated bidding (the preview warns): say so and offer Manual CPC.
- Answers carry `state`: `status`, `primary_status` (ELIGIBLE, PAUSED, NOT_ELIGIBLE, LIMITED...) and \
`primary_status_reasons` for each item and the ad group or \
campaign it sits in. When an item is not serving because its parent is paused, say so and offer to enable the parent.
"""
