# Nike Consolidation — Tech Debt

Running backlog of known shortcuts / deferred work. Newest first.

**Naming (17 Dec 2026):** the engine called "dev" in the entries below is the live engine since 17 Dec 2026; the one called
"prod" (9 stores, 10:30 run) is retired. New debt from the switch: (1) 42 tables in the live schema are shallow clones of the
retired schema, so the retired schema cannot be dropped until they are copied in place; (2) the live schema, app and
notebook folder still carry "dev" in their names; (3) the three step-level question spaces still read the retired schema;
(4) there is no separate test copy of the engine any more.

---

## TD-15 · Store capacity (options × units) — IMPORTANT (2026-12-07)

**Status:** IMPORTANT · waiting on the capacity file from Chida (per store: option capacity and unit capacity,
ideally by division / floor zone). Raised in the Mabs meeting ("Store capacity @ options and units").
- **Why it matters:** no step today knows how much a store can hold. Consolidation, A+ display sizes, DC
  replenishment and size fill can all push a store past its wall/stockroom space, and the planned min/max
  (see `MinMax_and_Lifecycle_Proposal.md`) needs capacity as the upper bound on order-up-to levels.
- **When the file lands:** load to `cfg_store_capacity` (store, division, max_options, max_units, as_of); compute
  current options / units per store × division from `effective_stock` + in-transit; cap receiver need in 03 (IBT)
  and 10/11 (DC) at the remaining headroom; when capacity binds, prefer the highest expected-sales lines (marginal
  allocation) instead of grade order. Add headroom columns to the app and export.
- **Questions to settle with the file:** options = styles or style × colour? Do units include stockroom? Separate
  limits for footwear walls vs apparel floor? How often does capacity change (refits, seasonal floor sets)?

## TD-14 · Business clarification items — 30 Nov validation (Ajwath, Toufail, Sonam) (2026-12-07)

**Status:** BUSINESS CLARIFICATION — engine fixes 1–5 from this validation are built in dev (2026-12-06: A+ display
sizes need a style sale; style ROS counts sold-out sizes; one role per store × style; SAP season; wider review
flags). The items below need a decision, a definition or examples from business before anything is built.

| # | Item | What we found | What we need from business |
|---|---|---|---|
| 1 | **Full-size definition** (1062 not given 9.5 / 11 from the WH) | Full size today = **more than** `threshold` key sizes on hand (e.g. men's laced 8–12: threshold 5, so 6+ of 9). 1062 held 7 → counted full, no fill | Should full size mean the **complete core run (no gaps)**? For all grades or A+/A only? Costs more DC units + moves |
| 2 | **YA / KIDS logic** (4,765 qty marked "No logic set") | Kids run on the generic rules; not reviewed by business | Kids / unisex size rules (point 12). Meanwhile: **hide KIDS from the output** until rules exist? |
| 3 | **"Higher ROS store gives to lower"** (Toufail, Football) | 470 lines (6%) where the giver sells the *style* faster; on most, the receiver sold that *exact size* and is out of it while the giver sold none of it — correct size balancing. Now flagged "Giver sells the style faster" for review | Agree the rule: judge at **size** level (current) or **style** level (business view)? |
| 4 | **In-process stock ignored** (Beacon kids football "32 / 48 qty in process") | In-transit at Beacon was 0 on 29 Nov; 3–6 units/size appeared 1–7 Dec — open STOs SAP does not expose until goods issue | **Escalate access to the STO feed** (TD-8, `sap_sto_detail`), or allocators approve / send in the app so the 2-day in-process block works |
| 5 | **"No triggering IBT"** on NKIB3083 Initiator (35 lines) | Selling style (1.9/day network); each line: receiver sold that size and is out, giver sold 0 of it, DC has none of those sizes | What was meant — don't move this style, or too many 1-unit transfers (→ minimum qty per route)? |
| 6 | **"We have stock but not refilling"** (NKDD8959) | DC holds 4,327 units of the style but not the sizes that moved store-to-store; stores hold 15–74 units each | Which store × size was expected to be refilled? |
| 7 | **"Sales showing but no IBT / DC transfer"** (Ajwath NSW, Sonam Run & Train) + "IBT for X SKUs not completed — reason to be checked" | No examples given. Every unmoved line already carries a reason in `not_moved` / `replen_not_replenished` | Store + SKU examples. **On us:** share the trigger definitions (Ajwath: "definition to be shared by Chida") and add a "why not moved" lookup in the app / export |
| 8 | **Zero sellers > 14 days in store → move within region** | New rule; IBT today is within country, ranked by sales | Region list (e.g. Dubai / Abu Dhabi / Northern Emirates / KSA regions) and whether region overrides country-wide ranking |
| 9 | **Reserve WH stock for outstations** | The UAE hub fed all six countries in the 30 Nov run (6,000+ units outside the UAE) | Definition of "outstation" (non-UAE countries, or stores outside Dubai?) and the reserve rule (share %, priority, which categories) |
| 10 | **Old season to NVS** | Return-to-DC review list exists; no NVS transfer rule | Which seasons count as old, which NVS doors receive, and NVS capacity |
| 11 | **Min/max auto-generated to cut approvals** · **low sell-through / zero-seller flags** | Proposal written: `MinMax_and_Lifecycle_Proposal.md` | Sign-off on service levels, auto-approval rules, sell-through targets per lifecycle |
| 12 | **Season codes** | Fixed in dev: app / export now show the SAP season (`RF_SEASON`, matches ATP on 100% of Nike SKUs; carry-forward shown as e.g. "Holiday CF 2026") | Confirm the display ("Holiday CF 2026" vs raw "HOCF 2026") |

---

## TD-13 · Deferred items from the Ajaya/Sonam validation (2026-11-25)

**Status:** BUILT in dev 2026-11-26 (all four items below; prod needs sign-off). Points 1, 2, 3, 4, 8, 10, 11 built
2026-11-25. Still open: point 12 (kids / unisex size rules, needs business input) and the long-term STO feed.
- **Consolidation qty cap (TD-12):** DONE — `05` caps each whole-run line by a running total per receiver × size
  (stock + in-transit + kept-branch inbound + earlier donors, slowest donor first) at max(ceil(ros × TARGET), 1).
- **Point 5, leftovers of cut donors:** DONE — consolidation to one store first (05); what no store takes at a donor
  of this run left cut on a non-selling style lands in `return_to_dc` (08, review list, archived per run).
  `RETURN_DC_MAX_PARENT_ROS`. Not scoped to all stores: that lists the whole dead tail (84K lines, AED 18M).
- **Point 9 interim:** DONE — `inprocess_block` (03): store × article approved / changed / added in the app
  (`wb_decisions`) or sent to SAP (`wb_sap_sends`) in the previous `INPROCESS_SKIP_DAYS` (default 2) days; anti-joined on
  every receiver path (03, 05, 08, 11; 12 reason `RECOMMENDED_LAST_RUNS`), counted as in transit in the 08 position,
  archived per run. Dormant until allocators action lines in the app (both tables empty in prod 2026-11-26).
  `INPROCESS_SOURCE=ALL_RECOMMENDED` skips every recommended line instead — rejected as default: it blocked 28K
  store × SKUs in dev and hides unexecuted lines for N days. Long term: access to
  `sports_redshift_admin_catalog.sap_data.sap_sto_detail` (no USE CATALOG today; freshness unknown) or the TD-8 feed.
  `prod_mena.gold.omni_sto_report` (e-com, no article/receiving store) and
  `prod_mena.gold.automatic_replenishment_report` (MRP parameters only) are not usable.
- **Point 7, app:** DONE — `recommendations.dc_available` (06); app combined table column + IBT detail note.
- **Code review 2026-11-26, fixed:** 04 pass 2 (fast-donor trim no longer strands receiver need); 02 currency
  (`exchange_rate` = local per AED → divide; KW/BH/OM AED sales were ~10–12× low); moveback / in-process use earlier days
  only (same-day reruns no longer self-block); 08 counts in-process as in transit; size fill needs a 28-day sale;
  APO block always includes the latest snapshot; TD-12 cap tolerance for rounded ROS.
- **Code review follow-ups, DONE 2026-11-26 (dev):** held reason `In process (approved / sent <2d)` (03
  `inprocess_recv_block` → 06 Part B); not-moved reason `last unit of a core size`; 06 Part B ranks donors / receivers
  like 04; `dc_available` = DC stock left after this run's DC transfers + top-ups; APO columns relabelled "(90d)".
- **Donor-side double-ship: not a risk.** 1,115 executed prod IBT lines (20 Oct–15 Nov): donor ATP drops before or on
  the day the receiver's in-transit appears in 92% (mode 1 day, often 2–7) — SAP ATP nets the STO / delivery before
  goods issue. The same gap (stock off donor ATP, not yet in receiver in-transit, up to ~a week) is what point 9 covers.
- **Currency, DONE 2026-11-26:** 02 divides by `exchange_rate` (local per AED). Bug present from ~4 Aug 2026 (dev runs
  before that were right). Dev history corrected with `pipeline/dev/backfill_currency_history.py` (121,869 rows; KW/BH/OM
  price ÷ cost now ~3 throughout). Prod history: same script, dry-run first, run only with the prod deploy.
- **Return to DC app tab (dev):** allocator approves / keeps lines (`wb_decisions` movement_type `RETURN_TO_DC`, no
  manager step) and downloads the APO file (store, return-to DC = country tier-1 DC, article, qty).

## TD-12 · IBT consolidation piles several donors onto one receiver size (2026-11-12)

**Status:** Logged — no change made. Engine change (`pipeline/notebooks/05_size_curve.py`), prod needs sign-off.
- **Where:** the whole-run consolidation branch (`DONOR_ALREADY_CUT` / `RESHAPED_FULL_RUN`) moves each donor's entire
  giveable run (`FLOOR(donor_can_give)`) to its best receiver. The receiver size gate (stock + in-transit ≤
  `TARGET_COVER_DAYS` of cover) is checked **per donor line against the receiver's position before any moves**, so
  several donors can each pass and together overstock the same receiver × size. `08_receiver_guard` judges the joint
  position only for full-size (key sizes in stock), not quantity.
- **Example (dev run 20261111T152753Z-8b546f):** NKHF6412-10011 W ZoomX Vaporfly Next% 4, size 9, AE. Three dead
  NVS donors → receiver 1173 NIKE NFS DOM2 DUBAI: 1153 Al Ghurair Outlet 7, 1180 Dubai Outlet Village 2, 1018 Dubai
  Outlet Mall 1. Receiver 1 unit at 0.14/day (7 days cover, passes the 14-day gate) → 11 units after = **77 days**.
- **Fix:** apply the gate cumulatively — running sum of inbound per receiver × article (donors ordered by priority),
  cap at target cover (+ display allowance); the remainder goes to the next-best receiver or stays at the donor.
  Measure lines/units affected network-wide on dev first.

## TD-11 · New-article forecast window vs Nike selling window (2026-11-12)

**Status:** Deferred — revisit. Found when loading Nike's SP27 full catalogue export (`nike_full_export_sp27.xlsx` →
dev `nl_line_sheet`, 10,162 articles; 62% of forecast styles, 69% of opening-pack qty).
- **Gap:** the new-launch forecast and the opening pack size every style on a 13-week window (13-week P80 buy,
  3-week pack cover), but the catalogue gives each style its own selling window: intro 1 Jan / 1 Feb / 1 Mar 2027 and
  exit mostly 31 Mar 2027 (83%; 16% run to 30 Jun). A Jan launch has ~13 weeks, Feb ~8, Mar ~4.
- **Impact:** demand (and the assumed buy) is overstated for Feb/Mar launches — 518 styles, ~44K pack qty in
  SP27; also feeds the AED 158.7M opening-pack value in the executive view.
- **Fix:** cap each style's forecast horizon at its catalogue window (intro → exit), launch week = catalogue intro
  date (season start where the style is not in the catalogue), and use the window in the demand-led pack (8-week /
  90% sell-through proposal). Pipeline change (`pipeline/newlaunch/`) — build on dev first, prod needs sign-off.
- **Also open:** Jordan (729 forecast styles) and Nike Vision are not in the export — ask for the Jordan catalogue;
  the export has no images.

## TD-10 · New-article (no history) forecast and opening pack (2026-11-04)

**Status:** v1 BUILT 2026-11-04 for Spring 2027 (`pipeline/newlaunch/`, notebook `newlaunch/21_new_launch_forecast`, one-off submit; tables `nl_forecast`, `nl_forecast_country`, `nl_forecast_weekly`, `nl_analogues`, `nl_backtest`; app tab New launches). 5,851 SP27 styles, 398K units in first 13 weeks. Back-test SP26: ±10% by country, ±12% division × gender, ±16% division × gender × country, style-level 83% (44% within 2×), bias +8%, P80 covers 80%. Open: buyer launch list + dates (dates assumed from last spring), ranging (which stores), images for SP27 not in Akeneo yet (similarity by image not used), opening pack per store/size, schedule the job.
- **Why:** the forecast covers only articles with sales history (CORE/YEAR). About 1,500 new Nike styles launch a
  month (seasonal); 45% are new colourways of a model that already sold (62% of footwear launches).
- **Approach:** borrow from the closest thing with history — A) sibling colourways of the same model; B) the 10–20
  most similar past launches (cluster, sport, silhouette `CM_CDT4`, retail price band, season, life cycle `/BIC/ZZPLC`,
  colour family, image similarity); C) cluster-level demand × typical new-style share. Blend with the buyer's plan
  (weight from history); weekly launch curve + P80; hand over to the regular forecast after ~6 weeks of in-stock sales.
  Store + size split reuses the cluster logic → opening pack per store and size; Launch planner cards in the brief.
- **Data gaps:** colour fields (`RT_COLOR`, `/BIC/ZCHCOLOR`) are empty for Nike articles — derive colour family from
  the colourway code (e.g. `-060`) until a colour feed exists; images are not in any table (user is sourcing links);
  buyer launch list source/owner open (SAP open POs or buyer file); ranging owner (who picks launch stores) open.
- **Image links (samples 2026-11-04):** Nike → `omniversemedia` S3, keyed by the size-level barcode (`EANUPC`, 99.9% filled; `685068170041` = NK805160-09104) — the sample host `s3.eu-central1` is a typo, `s3.eu-central-1` works; UA → `athlocity.asset.akeneo.cloud/.../U_V5_<model>_<colour>_1740.jpg`, derivable from the article code. Both public, 2000px studio shots on white. Open: full link extract, Databricks egress to both hosts (or copy into a UC volume), usage rights.
- **Image + attribute source (decided 2026-11-04): `akeneo_gmg_datalake.gold.product_images` only** — view owned by c_udit@gmg.com; join on `sap_generic_article` / `sap_variant_article`; image columns `fluent_image`, `gmg_fluent_image`, `gmg_fluent_image_new`, `gmg_fluent_image_new_1`; also `color`, `variant_color`, `gmg_franchise`, `collections`, `campaign`, `current_srp`, `online_from`, per-country available dates. Access granted 2026-11-04; copied daily by the forecast run into `dim_product_image` (117K Nike/Jordan styles, 102K with an image; 766 of 782 plan styles; CORE 97% image / 99.6% colour / 75% franchise; launches since May 67% / 74% / ~0%). `gmg_fluent_image` loaded 15/15 in a sample, the others are fallbacks; ~1 in 12 links 404. When the forecast job moves to a service principal it needs SELECT on product_images too. Copy links + attributes into the project schema daily so app viewers need no Akeneo access.
- **Image test (2026-11-05, men's tees):** image features work technically — Databricks vision endpoint (`databricks-claude-sonnet-5-5`) turns an image into structured tags (fit, print type, graphic size, style); CLIP ViT-B-32 fingerprints for 4,700 past men's tee launches. Back-test on 358 Spring 2026 men's tees: attributes 86% error / ranking 0.44; image only 100% / 0.29; attributes shortlist re-ranked by image 95% / 0.45 — images did NOT improve accuracy. Use them for explainability ('looks like') and test vision-model tags as attributes next; product-name family match is the bigger expected win. Deck images: composite transparent PNGs on white before embedding (black background skews matches).
- **Image ATTRIBUTES with learned weights (2026-11-05, men's tees):** vision-model tags (fit, pattern, graphic, logo size, style, base colour) added to the look-alike score, weights learned on Mar–Oct 2025 tees and checked on 301 Spring 2026 tees: error 86% → 79%, within 2× 38% → 45%, ranking 0.42 → 0.48, bias +10%. Top weights: sport, silhouette, logo size (21% each), price 12%, name family 8%. Code in `pipeline/newlaunch/image_attributes/`. To productionise: tag all categories (not just tees), learn weights per division, rerun the season.
- **Productionised 2026-11-05:** `nl_image_tags` (4,768 rows: past men's tees + SP27 deck), `nl_target_images` (325 deck images), engine uses image + attribute weights where validated (APPAREL · MENS · TEES) and the style has an image read, else the attribute fallback; `nl_weights`, analogue score + matched attributes in `nl_analogues`; New launches tab walkthrough (`launch_story.py`). SP27: 88 styles on image + attributes, 5,763 on fallback. Open: tagging runs locally (move to a Databricks job / ai_query), tag other categories + learn their weights, more SP27 decks for images; master `Global_price` is not AED (≈ USD) — confirm currency.
- **Visual similarity added 2026-11-05:** tag-only look-alikes often did not look alike (IR2969-010: 0.37 CLIP similarity). Added CLIP similarity (`nl_image_embeddings`, weight 20): accuracy holds (80% vs 79% error, within 2× 48% vs 45%), look-alikes 0.69 vs 0.63 alike, bias +19% vs +10% (shown in the app). Styles whose closest look-alikes are < 0.45 alike are flagged low confidence (4 in SP27, incl. IR2969-010). CTO example: NKIU5193-010.
- **Opening pack built 2026-11-05** (`pipeline/newlaunch/nl_pack.py`, notebook `newlaunch/22_new_launch_opening_pack`, one-off submit; reads the saved launch forecast so it reruns alone; tables `nl_opening_pack` store × size, `nl_pack_country`; walkthrough section 6). Rules: launch stores = full-price Nike stores (no NVS/NFS/outlet, e-com, Converse) selling ≥ 1% of the country's division × gender units (26 wks); store share = that share; sizes = `fc_size_curve` (country, GCC fallback); pack = max(1 per key size, 80% cover of first 3 weeks, NB alpha from `fc_error_bands`); packs ≤ 60% of the buy (key sizes first, breadth before depth, best grades first), 40% kept at DC; stores limited to what the buy can dress with a full key-size run. Review flags in `nl_pack_country.review`. SP27 with assumed buys: 337K units to 54 stores, 377K kept at DC; 16K of 27K style × country rows not ranged (small-country forecasts < one size run). **Open:** (1) **buy file** → load to `nl_buy` (parent, country, buy_qty); until then buy = 13-week P80 and every view says provisional; order book `sports_analytics_test.gold.order_book_request_v` has the right shape but last ETA Feb 2026 — needs refresh for SP27; (2) launch dates per article; (3) review flags not yet cards in the Daily brief (only meaningful once buys are real) and no sign-off/SAP push for packs (TD-9); (4) parameters (3 weeks, 40% reserve, 1% share) are business calls to confirm; (5) buy by size if the buy file has it.
- **First step:** back-test on the last 12 months of launches — first 8 weeks from pre-launch information only:
  cluster average vs analogues vs + attributes vs + images (shows the CEO what images add).

## TD-9 · Allocation sign-off: connect directory, notifications, SAP (2026-10-30)

**Status:** Flow built in the dev app (Forecast & allocation → Allocation plan + Line manager review); three stubs
to connect.
- **Line manager lookup** — `databricks_io.line_manager_of()` reads `cfg_line_manager` (empty today). Replace with
  Microsoft Entra ID (Graph `GET /users/{email}/manager`) or the HR system; keep the signature. Until then, Modify /
  Reject lines have no manager; the dev app lets anyone act as manager (toggle) to test.
- **Notification** — `databricks_io.notify_line_manager()` is a no-op; connect Teams / Outlook.
- **SAP push** — reads view `al_final` (Approved → recommended qty; Change approved → planner qty, 0 for a
  reject; Change declined → recommended qty). Lines still awaiting a manager are not in the view.
- Tables: `al_decisions` (one row per run × store|article), `cfg_line_manager`.

## TD-8 · Article-level open-STO feed for receiver checks (2026-10-07)

**Status:** Requested from data team — engine uses in-transit only until it lands.

**Issue:** receiver checks now count `ATP + in-transit` (business point 5). "In-process" moves that are
**released but not yet shipped** (open STOs / APO / delivery not goods-issued) are invisible: `combined_inventory`
blank-stor_loc rows only carry shipped stock, `atp_detail.apo_*` is a flag with no qty/date, and `omni_sto_report`
is not article-level. So a store with an open STO can still be recommended the same size.

**Request (data team):** daily table, grain = receiving site × article (variant) × STO, with: STO number + line,
supplying site, receiving site, article, open qty (ordered − goods-issued − received), created date, planned
delivery date, status (open / partially shipped). Refreshed before 09:30 GST (pipeline runs 10:30).

**Wiring when available:** add open-STO qty to `store_intransit` (nb 01) so every check — receiver pool, nb05
display gate, nb10 replen need, nb08 joint guard — picks it up with no further change.

---

## TD-7 · Store-level allowed season list (2026-10-07)

**Status:** PARKED by business (2026-10-07) — do not build.

**Ask:** a per-store list of seasons a store may receive (instead of / on top of `cfg_store_season.allow_seasons_back`,
which is a single "N seasons back" rule). Today the season gate is store × seasons-back only (nb 03 receiver pool).
When picked up: new config `cfg_store_allowed_season (store_id, season_label)` + UI upload, applied in nb 03
receiver pool, nb 10/11 replen eligibility and the nb 08 full-size top-up season check.

---

## TD-6 · Replenishment lead times — cross-border lanes & the whole lead-time model (2026-09-18)

**Status:** Deferred by business (parked as tech debt). The DC→store replenishment model now sources
cross-border (UAE hub 1D00/1D01 serves UAE/KWT/OMN/QTR as primary and KSA/BAH as fallback top-up), but the
**lead time used for the cover window was NOT upgraded to match** — flagged and parked here.

**Current state (the shortcut):** the order-up-to target in `10_replen_demand` is
`S = demand_rate_day × protection_window`, where `protection_window = REVIEW_PERIOD_DAYS (flat 3) + LT`, and
`LT` = the **destination country's** single percentile from `cfg_replen_leadtime` — **P75 for all, hardcoded
override to P90 for BH** (`LTCOL`/`LT_Q`, with the BH special-case inline in the `REVIEW_LT` join). One number
per destination country, regardless of which DC actually ships.

**The gaps:**
1. **Cross-border lanes not modelled (the specific ask).** A KSA/KWT/OMN/QTR/BAH store fed from the **UAE hub**
   crosses a border (customs + longer transit) but is costed with its **own destination-country lead time**, so
   hub-fed lines' cover windows are **understated** → under-buys the protection for exactly the fallback lines.
   Need a lead time per **(source pool → destination country)** lane — at least: hub→KSA, hub→KWT, hub→OMN,
   hub→QTR, hub→BAH (distinct from the local-DC lanes 2D22→KSA, 3D31→BAH, and the domestic 1D00→UAE).
2. **The lead-time model overall is coarse.** One percentile per country; the **P75-vs-P90 choice is a single
   global switch** with a hardcoded BH exception baked into SQL (should be config, per lane); the **3-day review
   period is flat** (not per country/format); provenance of the `cfg_replen_leadtime` P50/P75/P90 figures is
   unclear (which historical STO lanes they were derived from). No SKU/mode variation.

**Suggested direction (when picked up):** replace `cfg_replen_leadtime` (country → percentile) with a
**lane table** keyed `(source_pool, dest_country)` carrying the review period + chosen percentile per lane;
join it in `10_replen_demand` on the pool that actually sources each line (needs the sourcing decision, which
today is resolved later in `11_replen_ration` — so either pre-resolve the dominant source, or compute the
protection window per candidate lane). Removes the inline BH/P90 hack. Cross-border lane lead times to be
supplied by business/logistics.

**Related:** the AED value of hub-fed cross-border recommendations is large (~AED 28.6M at the 2026-09-17
refresh); realistic lead times will reshape those quantities.

---

## TD-4 · Cross-BU (multi-brand) consolidation flows (planned, ~few months out) (2026-08-06)

**Status:** Deferred by business. Scope stays brand-to-brand within a brand's OWN stores for now
(Nike→Nike unchanged; Columbia/Vans/TNF/Converse each within their own mono stores). Architecture must be
built **mindful of this** so enabling it later is a config change, not a rewrite.

**Business intent (later):** a brand's stock should consolidate across ALL stores that carry it, not just its
own mono doors — e.g. **Columbia mono ↔ SSS, Nike ↔ SSS**, and an **SSS store sends its Nike stock to Nike
stores / its Columbia stock to Columbia stores**. Confirmed in data: multi-brand stores hold several brands at
once (SSS: 103 Nike / 65 Columbia / 56 Converse sites; FOL similar), so **store BU does NOT identify the
article brand**. Converse in particular has ≈no mono stores → it *needs* this flow to be useful.

**Why the current model can't express it:** the engine scopes by store-BU and the `cfg_bu_eligibility` matrix
is store-BU → store-BU. The real axis is the **article brand (`brand_id`)**; a multi-brand store needs
**different eligible partners per brand**, which a store-BU pair table cannot represent.

**Forward-compatibility already designed in (2026-08-06 multi-brand scaling):**
- Each run scopes by **(article `brand_id`) × (active store list)** — the `brand_id` article filter is present
  from day one (the exact hook multi-brand stores need).
- The store list carries a **`role` column** (mono / SSS / FOL); today every row = `MONO`.
- Output is **schema-per-brand**; a multi-brand store's Nike vs Columbia stock is separated by `brand_id`.

**To turn it ON later (the simple change):** (a) add the SSS/FOL stores that carry a brand into that brand's
store list, tagged by `role`; (b) enable a **store-role directional policy** (repurpose `cfg_bu_eligibility`
to role-based — e.g. outlets donor-only, no push into a flagship SSS); (c) **re-scope Nike the same way** to
capture Nike stock currently missed in SSS/FOL (103 SSS + 34 FOL sites). No change to classification, matching,
size-curve, guardrails or the 3-way partition.

**Decisions needed when picked up:** store-role directional rules (can outlets receive? no-go directions?);
whether Nike is re-scoped then; re-validate each brand's expanded universe.

---

## TD-3 · Display-consolidation overshoots target cover (needs business confirmation) (2026-07-31)

**Status:** Awaiting business decision — do NOT change until confirmed.

**Issue:** the display-consolidation branches (`DONOR_ALREADY_CUT` / `RESHAPED_FULL_RUN` in `05_size_curve`)
send the donor's **full giveable quantity per size** (`recommended_qty = FLOOR(donor_can_give)`) to the one
best receiver — they do **not** cap to the receiver's target-cover need. So a receiver can be pushed **well
past the 14-day cover rule** that governs every other (normal / waterfall) move.

**Live evidence — `NKII9807-20012` (Air Force 1 '07 Low LV8 Summer, 9.5), Jimi Mall (1286) → MOE Dubai (1009):**
MOE had 1 unit (7 days' cover), ROS 0.143 → target need = ~1 unit to reach 14 days. Engine sent Jimi's full
**3** dead units → MOE = 4 units = **28 days cover**. Sibling sizes 8.5→**42 d**, 10.5→**28 d**. The extra depth
adds **zero display value** — a display ladder needs **breadth** (1 of each size), not **depth** (3 of one size).

**The tension:** the branch was intentionally built (P1, 2026-07-24) to ignore the cover cap and empty a cut/
reshaped donor into one store so it can display the full ladder. The question for business: **is completing the
flagship/receiver display worth breaking the 14-day cover rule, or should the move be capped?**

**Proposed fix (if business agrees to cap):** move `LEAST(donor_can_give, GREATEST(receiver_can_take, 1))` per
size — completes the ladder (breadth, ≥1/size) **without** breaking target cover; leftover donor depth stays
available for genuinely stocked-out stores. Applies to both `DONOR_ALREADY_CUT` and `RESHAPED_FULL_RUN`.

**Related — the movement-note LABEL overstates what happens.** The tag reads *"full remaining run consolidated
to one receiver to display,"* but the guardrail (skip a size the receiver already holds DEAD or is over target
cover on) frequently **prunes the move to only the receiver's genuine gaps** — so it is *not* the full run.
**Live evidence — `NKHM6804-101` (Vomero 18), 2230 (Mall of Arabia) → 2056 (Nakheel Mall Riyadh):** donor had
**6 giveable dead sizes** (7.5, 8, 8.5, 9.5, 10.5, 11) but only **3 moved** (8, 8.5, 9.5); 7.5/10.5/11 were
skipped because 2056 already holds them as **dead** stock (moving dead→dead = no benefit). 2056 already carries
almost the whole ladder — mostly dead — so "consolidate the run to display" is largely moot here. **Fix options:**
(a) reword the tag to reflect the pruning (e.g. *"cut donor's giveable sizes moved to the best receiver's gaps"*),
and/or (b) revisit whether dead→dead skips + the TD-3 cap change which receiver "best" is.

---

## TD-2 · Consolidation cover-guardrail knife-edge at exactly TARGET (needs business confirmation) (2026-07-31)

**Status:** Awaiting business decision — do NOT change until confirmed.

**Issue:** the consolidation guardrail that skips piling onto a size the receiver is already covered on uses
`rc.cover_days <= TARGET` (05). At exactly TARGET (14 d) the decision **flips on floating-point rounding of
ROS**, so near-identical sizes behave inconsistently.

**Live evidence — same parent `NKII9807-200` at MOE (1009):** sizes MOE holds **1 unit** compute cover
**13.99999** (just under 14 → move, then overshoot per TD-3); sizes MOE holds **2 units** compute **14.00001**
(just over 14 → skipped). Same "≈14 days" to the eye, opposite outcome (e.g. 8.5/10.5 moved, 9/10 held).

**Proposed fix (if confirmed):** use a consistent boundary with an epsilon, e.g. `cover_days <= TARGET + 1e-4`
(or decide the intended strict/inclusive rule), so sizes sitting essentially *at* target are treated the same.
Small, deterministic; pairs naturally with TD-3.

---

## TD-1 · Config-file upload persistence, audit & download (2026-07-23)

**Partial progress (2026-10-02) — size curve only:** the full/cut-size uploader now (a) reads the CSV as text
(stops `10` → `10.0` when sizes are all numeric), (b) **validates before replacing** the live table (required
headers, whole-number threshold, no blanks, allowed division/gender, APPAREL→ah2=APPAREL, one threshold per group,
KIDS rejected) and disables Run on error, (c) warns on partial files that would drop groups, `.0` size artefacts and
duplicates, and (d) has a **Download current definition** button. Still open for all configs: raw-file archive,
upload log/audit (who/when), version history/rollback, `.xlsx` support, and BU-eligibility validation. Kids
(`cfg_size_curve_kids`) still has no UI upload.

**Ask (business):** every CSV/Excel file uploaded under the run parameters must be **saved to a
Databricks table with its upload date**, and the user must be able to **download the latest uploaded
file from the UI**. Required for:
1. **Size definition** (`cfg_size_curve` ← `size_definition.xlsm`)
2. **BU eligibility** (`cfg_bu_eligibility`)
3. **Store–season constraint** (`cfg_store_season` ← `Season-Store constraint.xlsx`)

### Current state (the gap)
- The app has CSV uploaders for **size-curve** and **BU-eligibility** only. On upload
  `dbio.replace_config_table()` does a bare `CREATE OR REPLACE` of the cfg table —
  **no raw file stored, no upload date, no uploader, no version history, no way to download** what's
  currently live. Last upload silently overwrites the previous one.
- **Store–season** and **category-converter** are **not in the UI at all** — they are engine-maintained,
  seeded via CLI from the source workbooks. So part of this debt is *also bringing them into the UI
  upload flow.*
- Uploaders accept **CSV only**, but the business maintains these as **`.xlsm`/`.xlsx`** — today they
  must hand-convert to CSV before upload (lossy, error-prone).

### Suggested design
- **Raw-file archive table** (one shared), e.g. `cfg_upload_log(config_name, file_name, mime, file_bytes
  BINARY, row_count, uploaded_by, uploaded_at, is_active)` — store the *original* file bytes so it can be
  handed back byte-for-byte on download. (Alternatively a UC Volume for the blob + a metadata table.)
- On upload: write the raw file + metadata (`uploaded_by` from OBO identity, `uploaded_at` = now,
  `row_count`), mark previous rows for that `config_name` `is_active=false`, then rebuild the derived
  `cfg_*` table. Keep history (don't delete) → gives an audit trail + rollback.
- **UI "Download latest" button** per config → pulls the most-recent `is_active` blob back down in its
  original format.
- Accept **`.xlsx`/`.xlsm`** in the uploaders (parse with openpyxl), not just CSV.
- Surface **"last updated <date> by <user>"** next to each config in the run panel.

---

## Frequently-changing business config — apply the same pattern

Beyond the three named above, these are business-maintained and change on a cadence, so they belong in
the same upload → persist → audit → download flow:

- **Category converter** (`cfg_category_converter` ← `CATEGORY CONVERTER 8.xlsx`, 375 rows) — **high
  churn**: business remaps category/brand groupings as ranges evolve. Currently CLI-seeded, not in UI.
  Should be a first-class upload alongside the three above.
- **Scalar run parameters** (`cfg_scalar_params`: cover thresholds, ROS window, movement cost,
  sell-through / probability-to-sell, ROS-uplift %, sales channels) — already UI form fields and frozen
  per run in `run_config` (so there's a per-run trace), but **no audit of who changed the defaults or
  when**. Lower priority than the file uploads; a change-log on the defaults table would close it.
- **Movement cost / probability-to-sell** (`MOVEMENT_COST_PER_UNIT`, `SELL_THROUGH_FACTOR`) — still
  placeholders (OPEN-3/4). When the real figures land they may arrive as a **rate card** that changes
  periodically → candidate for a file-driven, versioned input rather than a single scalar.

**Not currently churning:** `cfg_brand_mapping` (13 Nike IDs) is **unused** after the BU-scope change —
skip unless article-brand scope returns.

---

## TD-5 · Enrich consolidation receiver-demand with PDA de-censored signal (2026-08-24)

**Status:** Deferred (parked). Build core DC→store replenishment (P1) first, as planned.

**Why:** As-of-T backtest (T=2026-06-30, fwd Jul) on where stock for *actual recurring losses* sits:
same-country **sister store (consolidation) 63%** · network-dry (buy/allocate) 27% · **in-country DC (replen) 6%** ·
UAE hub 4%. So the biggest in-season lever is **consolidation**, and its engine currently builds receiver-demand
from sales-based OOS only — **blind to censored (RoS=0) demand** that the PDA runner log captures directly.

**The enhancement:** feed `runner_app_catalog` PDA loss (recurring, de-censored) into the consolidation
`receiver_pool` (module 03) demand universe, so consolidation recommends transfers for sizes that show zero sales
but real repeated demand. Expands/sharpens the 63% lever, especially RoS=0 censored sizes.

**Caveat on the 6% / 63% split:** the backtest ran on **July = launch season** (3/6-mo cycle) — unrepresentative
(new products, thin DC, allocation-dominated). Re-run on an in-season month before quoting; the in-country-DC
share is biased low. Structural finding (thin country DCs, UAE=85% of DC stock) is robust regardless.

**Dev artifacts:** `sports_analytics_test.replen_p1_dev.{pda_demand_signal, bt_worklist_T, bt_forward}`.

## TD-16 · Improvements from the 12 Dec business decisions

- **Direct store → NFS for aged stock (R-22 / R-26).** Today stock past its tier's age limit goes to the country DC
  (APO) and is allocated to NFS from there, as in the business deck. A direct transfer to an NFS in the same country
  is cheaper and faster; propose once APO volumes are known.
- **APO weekly volume cap.** Parked by business 12 Dec: quantities shown as they are. Revisit with DC receiving capacity.
- **Markdown step for zero sellers (R-27).** Other stores → markdown → pull out. Markdown list only until the markdown
  recommender exists (Release 3).
- **Accessories capacity.** 55 of 70 stores show accessories above 130%; the capacity file likely counts accessories
  differently. Rules kept on as instructed; confirm the file's accessories definition.

## TD-17 · Launch date from the SAP article master — PIPELINE WORK PENDING (2026-12-17)

- **Today (stop-gap).** Launch date = later of the current season's Retail Intro Date and the first receipt at any
  store; a carry-over gets a new life each season it is listed in (rulebook A-18). The intro dates come from seven Nike
  TRASIX season workbooks (SP26 – FA27) that business shared on 17 Dec, loaded by hand with
  `pipeline/dev/load_launch_dates.py` into `cfg_article_launch_trasix` (one row per article and season).
- **What the article master needs to hold.** The intro date per season the article is ranged in, not one date per
  article, or carry-overs lose their per-season life.
- **Pending.** Business has been asked to keep the launch date in the SAP article master. When it is there:
  read it from the product master table in `01b_business_inputs` in place of `cfg_article_launch_trasix`, then retire
  the loader and the table.
- **Until then.** A new season file, or a changed intro date, needs the loader rerun (`--apply`). Articles not in the
  files (seasons before SP26, 7% of 2026 seasonal stock) fall back to the first store receipt, and store receipt
  history starts on 29 Feb 2024.
- **To confirm with business.** Article number format differs between TRASIX and SAP (SAP adds a 2-letter brand
  prefix; team and licensed articles carry suffixes) — the article master field removes the need to match on it.

## TD-18 · Sell-through per life, by BU — BUILT 18 Dec, open points (2026-12-17)

- **Was the gap.** The sell-through e-mail reads every article from 6 Mar 2024: units sold since then ÷ (stock on hand on
  6 Mar 2024 + order-book units delivered since). Old and new stock together, no season window. Traced in the live
  notebook `0_Final_Mailer for Sell Through` (workspace profile `gmg-ws2`); it was never changed to new stock only.
- **Built 18 Dec.** `plc_life_sell_through` (rulebook A-19), a separate table built by the scorecard job: sold in the
  life ÷ (sold + on hand now + sent to the outlet), per style-colour × BU × country. The e-mail's job and tables are
  read only. Loader: `build_life_st()` in `pipeline/dev/plc_build.py` and notebook 20.
- **In use since 18 Dec.** The scorecard's status and decisions read it for the Nike stores BU, with pace judged against
  the measured sales curve (`plc_reference_curve`, rulebook A-20). Still to build: the margin test and the decision points.
- **Open: curve for longer lives.** 6- and 12-month articles use the 3-month curve at the same fraction of their life.
- **Open: e-com BUs.** NIKE_ECOM and SSS_ECOM sell stock that sits with other BUs, so their own reading is near 100%.
  Option: read Nike stores and Nike e-com as one BU.
- **Open: outlet attribution.** Every unit of a Nike article that entered the outlet's stores is charged to the Nike
  stores BU. Right for today (Nike BU only); needs the source BU once other BUs are steered.
- **Open: warehouse shares.** A BU's share of DC stock comes from the monthly split (`Final_Share`), which is uneven for
  some articles (e.g. all DC stock of NKDR9752-010 in the UAE is given to Nike e-com). 1% of DC stock has no share at all
  and is spread by sales and stock.
- **Open: feed quality.** The inventory feed behind the sell-through tables carries negative stock (Al Khuwair 3213:
  −4,499 units net against 18,281 in the engine). Negative sites count as 0 here; the feed needs fixing at source.
- **Open: Egypt margin.** Cost in these tables looks unconverted for Egypt (2,138 a unit against a price of 370), so
  `margin_life_aed` is not usable for Egypt.
- **For the buy review (later).** New stock only, old sells first: (life sales − leftover) ÷ new deliveries.

## TD-19 · Margin test: what it does not know yet (2026-12-18)

The margin test (rulebook A-21) is live in the scorecard. Open points, in the order they matter:

- **Price response and recommended depth: built 18 Dec (rulebook A-23, A-24).** Open on the measurement: it is a 4-week
  effect applied to the rest of the life; Kuwait, Bahrain, Oman and Egypt have no reliable markdown % in the source and
  borrow the UAE, KSA and Qatar figure; and it depends on `retail_markdown_table`, which another team's daily job builds
  in a `dev_test` schema with no agreed owner or service level.
- **Sale periods (events).** A markdown taken while much of the range is on sale lifts more: in the UAE, for a 20–30 point
  step, apparel 1.38 against 1.10 and footwear 1.72 against 1.57. Not used yet, because it needs a forward calendar to say
  when the next sale period is. The trade and promotion calendars business shared on 16 Dec are not in the project folder.
- **Business markdown rules.** The pricing team's matrix (planned markdown by age and sell-through), its guardrails
  (maximum markdown on original price, minimum gross profit, ministry limits) and price points sit in the
  `price_automation` catalog, which we cannot read. Needed before a recommended price can be one business may set.
- **Outlet capacity.** The outlet is assumed to take any volume at its average price. In fact more stock there means
  deeper discounts. Until measured, read `margin_at_stake_aed` as a lower bound.
- **Movement cost.** One flat cost (`run_config.MOVEMENT_COST_PER_UNIT`, AED 5) for every route, so 18 of 13,305 actions
  fail the test. Logistics cost by route (awaited, rulebook A-10) would make it bite on cross-border and low-value lines.
- **Outlet value by country.** Outside the UAE the outlet's share of list price is measured on fewer articles; Bahrain and
  Oman read low (15–29%). Egypt's list prices should be checked (full-price stores net 48–63% of list there).
- **Time.** A unit sold in week 3 and one sold in week 12 count the same; no holding cost or space value.
- **Decision points (built 18 Dec, rulebook A-22).** The windows use our own starting values (first read week 3,
  markdown from week 4, moves need 1 + 2 weeks, a new store 2 + 4). To confirm with business, and to replace the lead
  times with logistics lead time by route (cross-border lines need longer).
- **Markdown timing by depth.** The page says when a markdown is the only lever left, not how deep or how early it
  should be; that needs price response (first point above).
- **Consolidating broken sizes late in life** is left to the engine's own consolidation; the scorecard does not flag it.
