# Nike Stock Movement Engine — Rulebook

**Version:** engine of 2026-12-06 (run `20261206T203655Z-227e14`) · business inputs of 8 Dec added 2026-12-11 · updated 2026-12-14 (approval flow, review rules, age basis, SAP file) · **live engine since 2026-12-17** · **Owner:** Chida (Data & AI)
**Live and retired (17 Dec):** this rulebook describes the live engine: daily run 07:15 GST, schema `nike_consolidation_dev`, app link `nike-consolidation-dev`. It was called "dev" until 17 Dec; the schema and link names did not change. The earlier 9-store engine (schema `nike_consolidation`, 10:30 run, called "prod" before) is retired: its job is paused and its app is stopped. In change-log entries before 17 Dec, "dev" means today's live engine and "prod" the retired one.
**Scope:** Nike mono-brand stores (BU = NIKE) in UAE, KSA, KWT, BAH, QTR, OMN. **Egypt added 12 Dec (R-25): 6 stores, Egypt WH 8D01.** Two movement types: store-to-store
(**IBT**) and DC-to-store (**DC transfer**), plus a **Return to DC** review list.

---

## How to use this document

Every recommendation the engine makes follows from the rules below. Each rule has an ID.

| Type | ID | What it is | How often it changes |
|---|---|---|---|
| **Business rule** | `R-xx` | A rule the business has set that every engine version follows (where stock may go, what is protected) | When business changes its policy. Only business can change one |
| **Assumption** | `A-xx` | What we take as true about data and the business (sources, definitions, timing) | When data or definitions change |
| **Logic** | `L-xx` | How the engine decides who gives, who receives and how much, within the business rules | Each engine version |
| **Parameter** | `P-xx` | A number used by a rule (days, thresholds, limits). Changing it does not change the rule | Any time, by config |

**When business raises an issue:**
1. Find the line in the export and read its reason columns (Engine reason / Engine note / Review reason).
2. Match it to a rule ID using the **issue lookup** at the end of this document.
3. If the engine followed the rule, the line is correct *under that rule*. The conversation is then about changing
   the rule, not fixing a bug.
4. If the engine broke a rule, it is a bug. We fix it and add a check.

**When business asks for a change:**
1. The request must name the rule ID it changes (or say it is new).
2. Before building, we check it against every business rule and existing logic for conflicts, and tell business which
   rules it changes or contradicts. Business decides which one wins.
3. The change goes into the **change log** with date, requester and the rule IDs affected. A rule is never
   changed silently.

---

## 1. Definitions

| Term | Meaning |
|---|---|
| **Article / SKU** | One style in one size (e.g. NKIB3083-00101). The unit the engine moves |
| **Style / parent** | All sizes of one style-colour (e.g. NKIB3083-001) |
| **ROS (rate of sale)** | Units sold per day over the sales window (P-01, 14 days). Size ROS = one SKU; **style ROS** = the sum over every size the store sold, including sizes now sold out |
| **Stock** | Sellable on-hand stock (ATP, storage location SL01) at the store |
| **In transit** | Units shipped to the store, not yet received (A-03) |
| **Cover (days)** | Stock ÷ ROS. How many days the stock lasts at the current selling speed |
| **Key sizes** | The core sizes of a size ladder, defined by business in the size-curve file (A-07). E.g. men's laced footwear: 8–12 |
| **Threshold** | Per ladder, from the same file. E.g. 5 for men's laced footwear |
| **Full size** | The store holds **more than** *threshold* key sizes (e.g. 6+ of the 9 sizes 8–12). **Cut size** = threshold or fewer |
| **Donor / giver** | Store that gives stock in an IBT |
| **Receiver** | Store that receives stock (IBT or DC) |
| **Grade order** | BEACON = JORDAN → A+ → A → B → C → NVS (A-06) |
| **A+ doors** | Grade BEACON, JORDAN or A+ |
| **DC pools** | UAE hub = 1D00 + 1D01 (one shared pool). KSA = 2D22. BAH = 3D31 (A-09) |
| **Outstation** | Any country other than UAE: KSA, KWT, BAH, QTR, OMN (and EGY once in scope). Confirmed by business 8 Dec |
| **Region** | The country: UAE, KSA, KWT, BAH, QTR, OMN, EGY. Confirmed by business 8 Dec |
| **Tier** | Store tier from the business file `STORE TIER 3.xlsx`: **Tier 1** = top 20 doors, **Tier 2** = balance of full-price doors, **Tier 3** = NFS / NVS outlets (R-17) |
| **Age** | Months since the earlier of the article's season start and its first sale anywhere in GMG (A-14) |
| **Sell-through (ST)** | At **style (parent) × store**: net units sold ÷ (opening stock + units received), as in the weekly sell-through email (A-15) |
| **PLC** | Product life cycle from the article master (`PLC`): Nike 3 months, other brands 6 months (A-16) |
| **Launch date** | The later of the article's Retail Intro Date and its first receipt at any store (A-18) |

---

## 2. Parameters (current values)

| ID | Parameter | Live | Retired engine | Used by |
|---|---|---|---|---|
| P-01 | Sales window for ROS (IBT) | 14 days | 14 | A-04, L-02 |
| P-02 | Target cover | 14 days | 14 | L-11, L-16, L-21 |
| P-03 | Donor protect cover (days of own sales a donor keeps) | 7 days | 7 | L-10 |
| P-04 | Fast-donor keep (days kept when giving to a slower store) | 28 days | 28 | L-13 |
| P-05 | Slow-moving threshold | cover > 30 days | 30 | L-03 |
| P-06 | New-to-store window (first receipt) | 14 days | 14 | L-03, R-10 |
| P-07 | APO memory | 90 days | 90 | R-03 |
| P-08 | No move-back window | 30 days | 30 | R-04 |
| P-09 | In-process skip | 2 days | 2 | R-05 |
| P-10 | DC-first, outstation cover limit | 28 days | 28 | R-06 |
| P-11 | Consolidation: faster receiver needed to release a full run | +25% style ROS | +25% | L-15 |
| P-12 | DC replenishment sales window | 28 days | **90** | L-20 |
| P-13 | DC replenishment target cover | 14 days | 14 | L-21 |
| P-14 | DC replenishment sales channels | 10 (retail) | 10 | L-20 |
| P-15 | IBT sales channels | 10 + 20 (retail + own e-com) | 10 + 20 | A-04 |
| P-16 | Max qty per DC line | 24 | 24 | R-12 |
| P-17 | Size fill: max missing key sizes | 2 | — (not in the retired engine) | L-23 |
| P-18 | Category scope, DC replenishment | Footwear, Apparel, Accessories, Equipment | **Footwear, Apparel** | L-20 |
| P-19 | Review: high value | **Off since 14 Dec** (`REVIEW_RULE = SIZE_MAX`). Was AED 1,000 at cost (IBT) / at price (DC) | AED 1,000 | L-30 |
| P-20 | Review: large qty | **Off since 14 Dec.** Was 6 units | 6 units | L-30 |
| P-21 | Return to DC: style ROS at or below | 0 (style not selling) | — (not in the retired engine) | L-18 |
| P-22 | Movement cost (display only) | AED 5 / unit | 5 | L-31 |
| P-23 | Minimum DC line qty | 2 configured, **not applied** (see Known gaps) | same | — |
| P-24 | Capacity band, per store × division | Above 120%: no new styles · above 130%: receives nothing and gives first. Units counted = ATP on hand + in transit − stock SAP already marks for pull-out (`CAPACITY_NET_OF_SAP_APO` = Y, since 17 Dec). The same count in options (style-colours) is measured against the file's option count but does not block. Capacity values locked 17 Dec (`NIKE FALL27 Capacity File_v4.xlsx`). Business 16 Dec: 130% is the stop for every door except Beacon (1172), which stops at 150% (`CAPACITY_STOP_PCT_BY_STORE` = 1172:150; one line only, nothing restricted below it). Young Athletes at 150% in every store: to build | — (not in the retired engine) | R-18 |
| P-25 | Slow / zero seller window and threshold | 3 weeks since first GRN in store; ST < 3% | — (to build) | R-19 |
| P-26 | DC sends when the DC holds more than | 50 units **per size** | — (to build) | R-20 |
| P-27 | Size min / max | Tier 1: 2 / 5 · Tier 2: 1 / 3 · Tier 3 (NFS): 1 / 3 (assumed, A-17) | — (not in the retired engine) | R-21 |
| P-28 | Age limits | Tier 1: 0–6 m · Tier 2: 0–9 m · NFS: 9–18 m · 18 m+ to DC | — (not in the retired engine) | R-22 |
| P-29 | In-season sell-through target | 65% per style over its PLC | — (to build) | R-23 |
| P-30 | Stock health target | Core 95% · in-season 90% | — (Release 2) | R-24 |
| P-31 | APO capacity target (`APO_CAPACITY_TARGET_PCT`) | 120% of division unit capacity | — (not in the retired engine) | R-26 |
| P-32 | Age basis (`AGE_BASIS`) | `LAST_GRN` since 14 Dec, for now (business to confirm). Default when not set: `SEASON_FIRST_SALE` | — (not in the retired engine) | A-14, R-22, R-26 |
| P-33 | Auto-approval rule (`REVIEW_RULE`, app) | `SIZE_MAX`: review only above the tier size max (P-27). `ALL` brings back the earlier triggers | — (not in the retired engine) | L-30 |
| P-34 | Allocator change tolerance | ±1 qty goes straight to ready-to-send (proposed) | — (not in the retired engine) | L-33 |
| P-35 | SAP cut-off / line manager by | 13:30 / 13:00 GST (proposed) | — (not in the retired engine) | L-33 |

---

## 3. Business rules — what every version follows

These are rules the business has set. The logic below decides moves only within them.

| ID | Business rule |
|---|---|
| **R-01 · Network** | Moves only between Nike-BU stores (`cfg_bu_eligibility` NIKE → NIKE) on the active store list (`cfg_store_grade`), and IBTs only **within one country**. Never across banners (SSS, JD, etc.) |
| **R-02 · Donor stock** | A donor never gives more than its sellable stock (ATP SL01). In-transit to the donor is never given |
| **R-03 · APO block** | No store receives a style (IBT, DC, top-up, A+) if that store × style had an APO flag in any ATP snapshot of the last P-07 days (90) |
| **R-04 · No move-back** | If a SKU was recommended **out** of a store in the last P-08 days (30), it is not sent back **into** that store (IBT or DC) |
| **R-05 · In process** | A store × SKU approved or sent to SAP from the app in the last P-09 days (2) is not recommended again |
| **R-06 · DC first** | **UAE:** no IBT for a size the UAE hub holds; the DC replenishes it. **Outstation:** no IBT for a size any DC serving that country holds (own DC or the UAE hub, A-09), unless the receiver already has ≥ P-10 (28) days of cover |
| **R-07 · Season gate** | Stores on the season list (`cfg_store_season`, 54 stores) only receive articles of the current season or up to 0–1 seasons back (per store). CORE / YEAR articles are always allowed |
| **R-08 · DC pool** | Total DC allocation never exceeds the DC's sellable stock: per pool (KSA, BAH) and globally for the shared UAE hub. The run fails if it would |
| **R-09 · One role per store × style** | In one run, a store is a donor **or** a receiver of a style, never both. A store with receiving demand for a style gives none of it, and a store that gives a style gets no DC lines for it |
| **R-10 · New to store** | Stock received in the last P-06 days (14) is never moved out |
| **R-11 · Core size protection** | A donor that still sells the style never gives away its **last unit of a key size** |
| **R-12 · Line size** | A DC line is at most P-16 (24) units |
| **R-13 · Consolidation cap** | Consolidated stock never takes a receiver size above what it sells in P-02 (14) days (minimum 1 unit for display), summed across all donors |
| **R-14 · Ranging** | The DC never rebuilds a style at a store that neither holds it (on hand or in transit) nor sold it in the last 14 days |
| **R-15 · A+ display needs a sale** | A+ display sizes (L-11c) only go to an A+ door that sold the style in the last 14 days |
| **R-16 · Nothing reaches SAP without a person pressing Send** | The engine recommends and auto-approves only routine lines (L-30). Allocators approve, change or reject the rest; larger changes, rejections and added lines need the line manager (L-33). Nothing is written to SAP automatically: an allocator presses Send and uploads the file (L-34) |

### 3.1 Business rules agreed 8 Dec — to build

From the business comments file of 8 Dec (Gagan) and the tiering mandate. Not in the engine yet; release in brackets.

| ID | Business rule | Status |
|---|---|---|
| **R-17 · Store tiers** | Every store has a tier from `STORE TIER 3.xlsx`: Tier 1 (20 top doors), Tier 2 (balance of full-price doors), Tier 3 (NFS). Tier sets the age limit, size min / max and who approves (Tier 1: Sonam, Taki · Tier 2: Ajaya, Toufail · Tier 3: to be named). Grade (A+, A, B …) is kept for ranking | **In dev 12 Dec** |
| **R-18 · Store capacity** | Units per store × division stay within P-24 (120–130%) of capacity. Proposed: above 120% the store takes no new styles in that division (completing sizes of a style it holds is allowed); above 130% it receives nothing and gives first | **In dev 12 Dec** (130% stops receiving; APO pulls back to 120%). **17 Dec:** units counted = ATP on hand + in transit (every size, including sizes with no ATP row at the store yet) − stock SAP already marks for pull-out (ATP `apo_recieving_site`), in units (`units_net`, `util_pct`, drives the band) and in options (`options_net`, `util_options_pct`, measure only); capacity from `NIKE FALL27 Capacity File_v4.xlsx` for the 59 stores it lists (Beacon 1172 and Jordan Dubai Mall 1122 included); stores not in the file keep the earlier file. **Capacity locked 17 Dec:** the values change only with a new file from business (`load_capacity_v4.py`; the older loader no longer writes capacity). **Business remarks 16 Dec:** 130% is the stop; **Beacon (1172) stops at 150%** (`CAPACITY_STOP_PCT_BY_STORE` in `cfg_business_rules`, column `stop_override_pct` in `store_capacity_util`): nothing is restricted below 150%, above it Beacon receives nothing (03) and the pull-out list brings it back to 150% (09). The **Young Athletes category at 150% in every store is to build**: it needs utilisation by category (the capacity file has it by buying category; the engine band is by division). The tool's own pull-out list (R-26) still uses gross units |
| **R-19 · Slow and zero sellers** | A style (parent) × store with ST < 3% (or no sale) after 3 weeks since it first arrived is a slow / zero seller. If the style has traded 3+ weeks across the business, its overall ST decides where it goes: to the store with the highest ST for that style in the region. A store where the style sells well keeps 2–3 units | Agreed (1a) |
| **R-20 · DC or region first** | Per size: if the DC serving the store holds more than P-26 (50) units, the DC sends. Otherwise stores in the same region (country) give first, then the DC. UAE hub stock is protected for outstation doors. *Replaces R-06* | **In dev 12 Dec** |
| **R-21 · Size min / max and auto-approval** | Per size per store: Tier 1 min 2, max 5; Tier 2 min 1, max 3; NFS as Tier 2 (A-17). Lines that keep the store within min / max are auto-approved; a line that takes the store above its max goes to the **allocator** (confirmed 14 Dec; the approvers named in the tier file are the pillar allocators). Business calls this an assumption to test | **In dev 12 Dec**, to test |
| **R-22 · Age ladder** | Non-core stock may sit only where its age allows (P-28): Tier 1 0–6 months, Tier 2 0–9 months, NFS 9–18 months; 18 months+ leaves all doors for the DC. Older stock moves down a tier. Core is exempt (CORE + YEAR, answered 12 Dec). How age is counted: A-14, open | **Applied through APO (R-26)**; not yet applied to what a store may receive |
| **R-23 · Life cycle and sell-through target** | In-season styles are measured against 65% ST at style level over their PLC (A-16), counted from the launch date (A-18). What happens at PLC end below target is open (section 8) | Agreed; PLC-end action open (1b) |
| **R-24 · Stock health** | Size availability targets: core 95%, in-season 90% | Agreed (2) |
| **R-26 · Auto pull-out (APO) to DC** | A fourth movement type, after store-to-store moves: stock no other store will sell goes back to the **country's own DC** (`cfg_country_dc`). Order: (1) non-core older than 18 months, any tier; (2) Tier 1 older than 6 months / Tier 2 older than 9 months (to the DC, then NFS); (3) store × division still above **120%** of capacity: lowest sell-through styles first, a selling style keeps 2 units. Core = CORE + YEAR. Never pulled: under 3 weeks in store, a style the store receives this run. No DC line for a style being pulled. No weekly volume cap for now. **APO figures are review numbers only, not for action, until business signs off (14 Dec)** | In dev 12 Dec · review only |
| **R-27 · Zero sellers** | Other selling stores first (store-to-store), then markdown, then pull out. Until markdown exists, zero sellers no store took go to a **markdown candidate list**, not APO | Agreed 12 Dec; markdown later |
| **R-25 · Egypt in scope** | The 6 Egypt stores join the engine; moves stay within Egypt; Egypt WH 8D01 serves them | Agreed (1a) |

---

## 4. Assumptions

| ID | Assumption | Source | Known limitation |
|---|---|---|---|
| **A-01 · Timing** | Stock = today's ATP snapshot (D). Sales = up to yesterday (D-1). One run per day | `atp_detail`, `fct_sap_sales_detail_v` | Intraday moves are not visible |
| **A-02 · Sellable stock** | Store stock = ATP in storage location SL01. Other locations (damaged, reserved) are ignored | `sap_gmg_datalake.bronze.atp_detail` | — |
| **A-03 · In transit** | In transit = the latest daily snapshot of `prod_mena.silver.combined_inventory` within the last 14 days. It counts towards a receiver's position, never as donor stock | `combined_inventory` | **Open STOs are not visible** until goods issue, so stock "in process" in SAP can be missed (TD-8) |
| **A-04 · Demand = sales** | IBT demand = gross units sold (returns not subtracted) on channels 10 + 20 over P-01 (14) days. A size with no sale in the window has ROS 0 (DEAD) | `fct_sap_sales_detail_v` | 14 days is short for slow sizes; one sale more or less changes the decision. Lost sales from stock-outs are not counted (PDA loss-of-sale is switched off) |
| **A-05 · Currency** | AED = local amount ÷ `exchange_rate` (the feed holds local currency per AED). GCC currencies are pegged | sales feed | — |
| **A-06 · Stores and grades** | The active store list and grades come from `cfg_store_grade` (business-maintained). Today: BEACON 1, JORDAN 1, A+ 8, A 13, B 21, C 11, NVS 16 | config | Grades change only when the file is updated |
| **A-07 · Size ladders** | Key sizes and thresholds per division × category × gender come from the business size-curve file (`cfg_size_curve`). Kids use age bands (`cfg_kids_size_band`). A SKU with no ladder is "no size definition" and skips full-size checks | business upload | Kids rules not yet validated by business (TD-14 #2) |
| **A-08 · Season** | Season = the **current** SAP season + year: `RF_SEASON` + `RT_SEAYR` in `prod_mena.gold.mena_sports_product_master_view` (= ATP `season` / `season_year`). Shown as the raw SAP code, e.g. HOCF 2026. Current season by calendar quarter: Jan–Mar SPRG, Apr–Jun SUMR, Jul–Sep FALL, Oct–Dec HOLI; xxCF counts as that season. The original season (`/BIC/ZCHSEASON` + `/BIC/ZCHSEASYR`) is reference only | product master | — |
| **A-09 · DC sourcing** | UAE, KWT, QTR, OMN draw only on the UAE hub (1D00 + 1D01). KSA draws on 2D22 first, then the hub. BAH draws on 3D31 first, then the hub | `cfg_replen_dc` | No stock is reserved for any country (TD-14 #9) |
| **A-10 · Lead time** | Not modelled. DC replenishment covers a flat 14 days for every country | business decision 2026-09-22 | Cross-border lanes (hub → KSA etc.) take longer (TD-6) |
| **A-11 · History = recommendations** | Move-back (R-04) uses what the engine **recommended**, not what was executed | `recommendations_history` | A line that was never executed still blocks the move-back |
| **A-12 · Product master** | Article → style, size, division, gender, category from the product master. Business category from the NIKE business converter | product master, `cfg_category_converter` | Unmapped articles show "NOT MAPPED" |
| **A-13 · Value** | IBT value = units × unit cost (AED). DC value = units × net selling price per unit (AED) | ATP cost, sales | — |
| **A-14 · Age** | **Since 14 Dec (`AGE_BASIS = LAST_GRN`, for now):** age = months since the store last received the style (any size). No receipt at the store on record → the last receipt at the DC serving the country. Neither → the earlier basis. **Earlier basis (`SEASON_FIRST_SALE`, the default when the switch is missing):** months since the earlier of season start and first sale anywhere in GMG (business mandate). Season start: Spring Jan, Summer Apr, Fall Jul, Holiday Oct | store / DC GRN, product master, sales | **Business to confirm the basis** (section 8, Q5). With last receipt, any top-up or transfer restarts the clock, so old stock that is topped up looks new. 574 store × styles (1.6K units) have no receipt on record and use the earlier basis; 3,031 use the DC's last receipt (run of 14 Dec) |
| **A-15 · Sell-through source** | ST is taken from the weekly sell-through email's own output, not recomputed: `project_mang_analytics.dev_test.Store_level_Sell_Through_v1` (article × store, rebuilt Mondays ~09:00 GST by job `0_Final_Mailer for Sell Through`). ST = net units sold ÷ (opening stock + units received). The table is already at style (generic article, e.g. NKIV5675-100) × store, the same "style" the engine uses. First arrival = earliest GRN of any size of the style in the store; if none, the first GRN at the DC serving the country; if none, the first day of the style's current season (SPRG 2025 → 1 Jan 2025, CORE / YEAR → 1 Jan) | sell-through email job (1DC project) | Weekly, so ST is up to the last Monday. Opening stock is the stock on 6 Mar 2024 (start of the data) |
| **A-16 · PLC** | PLC per article from the article master (`PLC` / `PLC_Description` in the same table). Business: Nike 3 months, other brands 6 months | article master | Some Nike articles carry 6- or 12-month PLC codes: use the code or force 3 months? Open |
| **A-17 · NFS min / max** | NFS stores use the Tier 2 min / max (1 / 3) until business sets their own | business, 11 Dec | Assumption |
| **A-18 · Launch date** | Per style-colour, **a new life for each season the article is listed in**. Season intro = the latest Retail Intro Date that has passed (Nike TRASIX season files SP26 – FA27, table `cfg_article_launch_trasix`, one row per article and season). Launch date = the **later** of that season intro and the **first receipt at any store** of the run (DCs do not count), so a carry-over with old stock in stores starts its new life on the intro date. Not in the files → first store receipt. Listed only for a future season: stock in stores for longer than `LAUNCH_EARLY_RECEIPT_DAYS` (60) before it stays on its old life (first receipt); stock landing within 60 days of it waits for the intro date. In `article_age`: `retail_intro_date` (of the life the article is in), `launch_season`, `retail_intro_first`, `retail_intro_next`, `seasons_listed`, `is_carry_over`, `first_grn_store`, `launch_date`, `launch_source`, `age_months_launch`. The life-cycle scorecard (20) starts the life at this date once the country has received the article; at life end an article listed in a next season is held ("Hold: carries over to the next season") instead of going to factory stores. The pull-out list (09) and the LM views (09b) still use A-14 | business 17 Dec; TRASIX files; store GRN dates (history starts 29 Feb 2024) | **Stop-gap**: the launch date is to be kept in the SAP article master (TECH_DEBT TD-17). The files cover 93% of 2026 seasonal store stock. **Gap:** sell-through is still the whole-history reading, not per season (TECH_DEBT TD-18). Life restarts each season; age does not. Whether age (R-22) moves to this date is for the life-cycle discussion |
| **A-19 · Sell-through per life, by BU** | Table `plc_life_sell_through`, per style-colour × BU × country, built by the scorecard job (20). **Life sell-through = units sold in the life ÷ (units sold in the life + on hand now + sent to the outlet in the life)**, the life starting at the launch date (A-18). The base is what the BU had available to sell: leftover at the start of the life plus everything that reached it since, whoever ordered it (buying is at brand level and each BU orders its share). On hand now = the BU's store stock + in transit + its share of the shared warehouse (latest monthly split's shares; where the split gives nobody a share, by what each full-price BU sold and holds). Stock passed to another full-price BU leaves the giver's base and joins the receiver's; units that entered the outlet's stores in the life (outlet sales + outlet stock now − outlet stock at launch) stay in the Nike stores BU's base. A site with negative stock counts as 0. The e-mail's reading is carried beside it for comparison (`email_received_sell_through`) | sell-through pipeline's own tables, read only: `article_aggregated_data`, `WareHouse_SOH_Split_All_BU_Region` | **Separate from the sell-through e-mail**, whose job and tables are not changed; that reading runs from 6 Mar 2024 for every article (old and new stock together). **Since 18 Dec the scorecard judges on this reading** for the Nike stores BU (`st_now`, `sold`, `delivered` = the life's base); the e-mail reading is kept beside it as `st_email`. Known limits: e-com BUs sell stock held by other BUs, so their reading is near 100%; all outlet receipts of a Nike article are charged to the Nike stores BU; warehouse shares are as good as the monthly split (TECH_DEBT TD-18) |
| **A-20 · Reference sales curve** | Table `plc_reference_curve`: the share of a life's sales that has come by each 13th of the life, per division (apparel, footwear, and all divisions together for the rest). Measured on new (not carry-over, not core) 3-month articles whose 13 weeks ended within the last year, in full-price Nike stores; articles under 30 units are left out and a division needs 100 articles. **Expected by now = target × the curve's share at this point of the life** (was target × share of the weeks passed). **Units still expected = today's weekly rate carried along the curve's decline**, never above a flat rate; the weekly rate counts sales of this life only. Projected end-of-life sell-through = (sold + units still expected, limited by what the BU holds) ÷ the life's base. Longer lives use the same curve at the same fraction of their life | 3,207 articles on 18 Dec: 30% of 13-week sales by the end of week 3, 49% by week 5, 73% by week 8 | Assumption: 6- and 12-month lives follow the 3-month shape; to measure once enough of them have completed. Rebuilt daily with the scorecard |
| **A-21 · Margin test** | The sell-through target is a **guardrail**; every action is tested on margin (business decision 18 Dec). A unit either sells in a full-price store or ends at the factory outlet. **Uplift per unit = full-price store price − outlet price + the cost of getting it to the outlet** (2 movements × `MOVEMENT_COST_PER_UNIT`; cost of goods cancels out). An action keeps its units only when uplift − its own cost > 0: DC to store and store to store cost one movement a unit; a new store is sent what it would sell at full pace and is expected to sell half, so it costs two. Full-price price = this life's net sales ÷ units (else the last 12 months, else list price × the division's share, else cost × the division's mark-up). **Outlet price** = the article's own outlet price when it sold 5+ units there in the last 12 months, else **its list price × the outlet's share of list price for the division and country** (`plc_outlet_value`, `plc_outlet_ratio`). Carried in `plc_article_decision`: `price_u`, `outlet_price_u`, `uplift_u`, `leftover_units` (what the BU is expected to still hold at life end), `margin_at_stake_aed` (leftover × uplift), `margin_recoverable_aed` (what the tested moves earn), `md_floor_price_u` and `md_max_discount` (**a marked-down sale still beats the outlet down to the outlet price less the cost of getting there**), `md_units`. New decision when full price no longer beats the outlet: "Send to factory stores now". Choice between push, move and widen is by AED gained, not units | sell-through pipeline's tables (read only); engine unit cost; `run_config.MOVEMENT_COST_PER_UNIT` (AED 5) | Outlet nets 26–35% of list price in the UAE against 68–76% in full-price stores. With a flat AED 5 a movement almost every move passes (18 of 13,305 fail), so the test mostly ranks and sizes. **Limits:** no price response yet, so `md_max_discount` is the deepest discount that still beats the outlet, not the recommended one; the outlet is assumed to absorb any volume; routes all cost the same until logistics cost by route arrives (TECH_DEBT TD-19) |
| **A-22 · Decision points in the life** | When each lever opens and closes, per article and country (columns in `plc_article_decision`). **Week 3: first read**; before it the article is in Launch and only DC replenishment of selling stores runs. **DC push and store-to-store moves**: open through the life, closed with under 3 weeks left (a moved unit needs 1 week to arrive and at least 2 to sell); a receiving store is sized on the weeks left after arrival. **Wider placement**: opens at the first read, closed with under 6 weeks left (a new store needs 2 weeks to be set up and at least 4 to sell). **Markdown**: can be flagged from week 4, open until the life ends; with moves closed and the article behind, the decision is "Mark down now: too late for moving stock to help". **End of life**: factory stores, or held when listed again next season; for an article listed again the move and placement windows stay open (its life rolls on). Also carried: `pace_index` (sold ÷ expected by now), `pace_needed` (times today's pace it must sell at to reach the target), `next_point` and `next_point_date` (the next dated decision), `lever_move`, `lever_expand`, `lever_markdown` | parameters in notebook 20: `READ_WEEK` 3, `MARKDOWN_FROM_WEEK` 4, `MOVE_LEAD` 1, `MOVE_MIN_SELL` 2, `EXPAND_LEAD` 2, `EXPAND_MIN_SELL` 4, `OPEN_WEEKS` 8 | **Our starting values, to confirm with business.** The lead times are placeholders until logistics lead time by route arrives; cross-border lines will need longer. Choice between move, widen and markdown still follows where the weakness is: recoverable by moving or widening for at least half the gap, otherwise price |
| **A-23 · Price response** | How much a markdown lifts sales, measured on our own history (tables `plc_price_events`, `plc_price_response`; built with the scorecard). A **markdown step** = an article in a country whose average markdown rose by 10 points or more after 4 stable weeks, and stayed up. Its units in the 4 weeks from the step ÷ the 4 weeks before, divided by the same ratio for articles of the same division and country whose price did not move in those weeks (takes out season, promotions and the normal slowing of sales) = **lift**. Elasticity = ln(lift) ÷ ln(price ratio). The summary counts steps taken with at least 8 weeks of store stock, the case of an article that is behind: with under 4 weeks of stock, sales fall after a markdown whatever the price. Full-price Nike stores only (tiers 1 and 2), UAE, KSA and Qatar, since January 2025 | `project_mang_analytics.dev_test.retail_markdown_table` (every retail sale with its markdown against the original price; the pricing team's daily job, read only; results kept in our schema, and the last measurement is kept if the source is more than 10 days old) | 10,089 steps on 18 Dec. Lift for a 20–30 point markdown: footwear 1.68, apparel 1.26, accessories 1.29 (elasticity −1.6, −0.9, −1.0). KSA responds more than the UAE (footwear 2.0 against 1.6). Used by the recommended markdown depth (A-24). Kuwait, Bahrain, Oman and Egypt have no reliable markdown % in the source. A 4-week effect; it does not say what a longer markdown does |
| **A-24 · Recommended markdown depth** | For an article that is behind, past week 4 and still selling, each depth is tried (a further 15, 25, 35 or 45% of the original price on top of the markdown it sells at today, never above 70% off in total). The page shows the markdown to set as the **total % off the original price** (`md_total_pct`), not the step. Units it would sell in the rest of its life at today's price × the measured lift (A-23: division, country and depth, adjusted for its business category) are sold at the lower price; what is left still goes to the outlet. **Gain = margin with the markdown − margin without it** (cost of goods cancels; the outlet value is A-21). The depth with the largest gain is recommended when it earns at least AED 250 for the article and country; otherwise "No markdown pays". Columns in `plc_article_decision`: `md_reco`, `md_total_pct`, `md_step`, `md_new_price_u`, `md_lift`, `md_extra_units`, `md_gain_aed`, `md_projected_st`, `md_now`, `md_basis`, `md_best_gain_aed`; `markdown_flag` = a markdown is recommended. The decision wording follows it: "Mark down" where one pays, "No lever closes the gap: plan the exit to factory stores" where none does | `plc_price_response`, `plc_price_category` (how a category responds against what its division, country and depth predict; needs 120 steps); `retail_markdown_table` for today's markdown | On 18 Dec a markdown pays for 599 articles (AED 652K more margin, 6.0K more units; 91 reach their target with it) and for none of the other 5,966 behind. Kuwait, Bahrain, Oman and Egypt use the lift measured in the UAE, KSA and Qatar together. **Limits:** the 4-week lift is applied to the rest of the life; the pricing team's guardrails and price points are not applied (no access to `price_automation`); the response during a broad sale is higher and is not yet used (TECH_DEBT TD-19) |

---

## 5. Logic (current version)

### 5.1 Classify every store × SKU

**L-01 · Stock position.** Stock = ATP SL01 (A-02). In transit is carried alongside (A-03).

**L-02 · Rate of sale.** Size ROS = units sold ÷ 14 (A-04). Style ROS = sum of size ROS over every size the store
sold in the window, including sizes it has since sold out of.

**L-03 · Classification**, in this order:

| Class | Rule |
|---|---|
| NEW_TO_STORE | First receipt within P-06 (14) days → never moved (R-10) |
| DEAD | Size ROS = 0 |
| SLOW_MOVING | Cover > P-05 (30) days |
| HEALTHY | Everything else |

### 5.2 Store-to-store (IBT)

**L-10 · Who can give.** DEAD or SLOW_MOVING sizes with stock above P-03 (7) days of their own sales.
- Giveable = stock − ROS × 7.
- R-11 applies: if the store still sells the style, it keeps at least 1 unit of each key size.
- R-09 applies: a store with receiving demand for the style gives none of it.

**L-11 · Who needs stock** (three kinds of demand, in priority order):
- **a. OOS_SELLING:** the store sold the size in the last 14 days but has none in stock.
  Need = ROS × 14 − in transit.
- **b. IN_STOCK:** a HEALTHY size whose (stock + in transit) covers less than 14 days.
  Need = ROS × 14 − (stock + in transit).
- **c. APLUS_CURVE:** an A+ door that sold the style in 14 days (R-15) is missing a current-season key size. The
  size must not be in the DC and nothing must be in transit. Need = 1 unit (display).
- Every receiver passes R-03, R-04, R-05, R-06 and R-07 first. A store × SKU qualifying twice keeps the
  higher-priority kind.

**L-12 · Matching**, per country × SKU. Donors and receivers are lined up and stock flows down the two lists.
- **Donor order:**
  1. slowest size ROS first;
  2. then slowest style ROS;
  3. then the largest giveable qty (fewer split shipments);
  4. then the highest cover.
- **Receiver order:**
  1. OOS_SELLING, then IN_STOCK, then APLUS_CURVE;
  2. then the highest ROS;
  3. then a receiver this unit makes full size;
  4. then the lowest cover;
  5. then grade (A-06).
- Grade is only a tie-break. Sales speed decides.

**L-13 · Fast-donor keep.** If the donor sells this size faster than the receiver, the donor keeps P-04 (28) days
of its own sales and gives only the excess.

**L-14 · Second pass.** Receivers still short after pass 1 are offered any donor stock left above its 28-day keep.

**L-15 · Donor size-run decision**, per donor × style, after L-12 to L-14:

| Result | When | What happens |
|---|---|---|
| NO_SIZE_DEF | No size ladder (A-07) | Matched moves go ahead |
| FULL_RETAINED | Donor still full size after giving | Matched moves go ahead |
| DONOR_ALREADY_CUT | Donor was already cut before giving | Whole giveable run goes to **one** receiver (L-16) |
| RESHAPED_FULL_RUN | Giving would cut the donor, but the best receiver sells the style ≥ P-11 (25%) faster | Whole run released to that receiver (L-16) |
| HELD_CURVE_BREAK | Giving would cut the donor and no receiver is ≥ 25% faster | Moves **held**: the donor keeps its full run |

**L-16 · Consolidation to one receiver.**
- **Receiver choice:** the receiver with the highest style ROS, then grade, then store revenue.
- **Sizes skipped:** sizes the receiver already holds above 14 days of cover.
- **Guards:** R-06 (DC first), R-13 (cap), R-04 and R-05 still apply.
- **Leftovers:** what the cap leaves at a dead, cut donor goes to the Return to DC list (L-18).

**L-17 · Receiver full-size guard.** Per receiver × style, after **all** moves (IBT + DC + in transit):

| Result | When | What happens |
|---|---|---|
| ALLOW | Becomes or stays full size, or has no size ladder | Moves go ahead |
| TOPUP_TO_FULL | Still cut, but the DC holds the missing key sizes | DC sends 1 unit per missing key size (current season or CORE). Lines tagged "Review – moving to make full size" |
| HOLD_RECV_CUT | Still cut and no top-up possible | All moves into that store × style are **held**, IBT and DC alike |

**L-18 · Return to DC (review list, not a move).** Stock is listed only when all of these hold:
- the store is a donor of the style in this run;
- it is cut after all moves;
- the style sold 0 there in 14 days (P-21);
- nothing of the style is new to store, in transit or incoming;
- there is no APO (R-03).

The allocator approves or keeps each line; approved lines produce the APO file.

### 5.3 DC to store (DC transfer)

**L-20 · DC demand.**
- Rate = gross units sold over P-12 days (28; the retired engine used 90) on retail channel 10.
- Only sizes that sold in that window are considered.
- R-14 (ranging) and the category scope (P-18) apply.

**L-21 · Need.**
- Target = max(rate × 14, display floor).
- Display floor = 1 unit for a key size, 0 otherwise.
- Need = round **up** (target − (stock + in transit)).

**L-22 · Rationing when the DC cannot fill everyone.**
1. **KSA and BAH:** first from their own DC (2D22, 3D31).
2. **Everything else:** from the shared UAE hub, rationed across all countries.
3. **Within each pool:** first 1 display unit to every store that needs one, then the remaining need.
4. **Order:** grade → rate of sale → value at risk (rate × 365 × price).
5. **Blocks:** R-03, R-04, R-05 and R-09 remove lines. R-12 caps lines at 24 units.

**L-23 · Size fill.** A store that holds a style, sold it in the last 28 days, is cut, and is at most P-17 (2) key
sizes short of full size gets 1 unit of each missing key size from the DC (reason REPLEN_FULL_SIZE).

**L-24 · DC line reasons:**

| Reason | Meaning |
|---|---|
| REPLEN_DISPLAY | Sent mainly to have 1 unit on display (display floor ≥ rate × 14) |
| REPLEN_DEPLETION | Sent to cover 14 days of sales |
| REPLEN_FULL_SIZE | Top-up (L-17) or size fill (L-23) |

### 5.4 Outputs

**L-30 · Needs review = Y (auto-approval rule).** Since 14 Dec the app follows the business rule as given
("8.12 Comments", Auto-approval rules: *"Size only. T1 min 2 and max 5, above 5 the app should ask approval. T2 min 1
and max 3."*):
- **Needs review:** the line takes the store above its tier's size max (R-21): stock + in transit + qty > max.
  IBT and DC alike. NFS uses the Tier 2 max (A-17).
- **Everything else is auto-approved** and goes with the allocator's next Send.

Run of 14 Dec: 290 of 11,402 lines need review (124 DC, 166 IBT); 11,112 are auto-approved.

Switched off the same day (`REVIEW_RULE = ALL` brings them back): value ≥ AED 1,000, qty ≥ 6, receiver doesn't sell
the style, giver sells the style faster, A+ display size, full-size top-up. These were the engine team's own triggers,
some added after the 30 Nov validation; business did not ask for them. On the 14 Dec run they would have flagged a
further 848 lines, including 125 store-to-store lines where the giver sells the style faster than the receiver.

The app works the size check out from the line itself; the engine's `auto_approve` column is still `N` on every
full-size top-up line (section 6).

**L-31 · Displayed estimates.** 3-week sales = min(qty, receiver ROS × 21) × price. Net benefit = uplift − AED 5 per
unit. These are shown, not used to decide.

**L-32 · Every unit is accounted for** — moved, held (with a held reason) or not moved (with a not-moved reason).
The partition reconciles to total stock every run.

**L-33 · Approval flow (app).**
1. The engine auto-approves routine lines (L-30).
2. The allocator works the review lines, shown as groups by reason or by receiving store: approve, change the qty, or
   reject with a reason. A whole group can be approved after a preview of its lines, qty and value.
3. Approved lines and changes within P-34 (±1 qty) are ready to send.
4. Changes over ±1 qty, rejections and added lines go to the line manager: **Approve** (the allocator's call stands),
   **Keep** (the engine's qty goes) or **Send back** to the allocator with a note.
5. Nothing reaches SAP until the allocator presses **Send**. Send takes every ready line for the country: routine,
   approved and manager-decided.

Decisions belong to one run. A line approved or sent is skipped by the engine for P-09 (2) days (R-05).

**L-34 · SAP order upload file.** After a send the app builds the business template
(`SAP_order_upload_format.xlsx`, 15 columns, `.xlsx`): Article No, Quantity, Delivery Date, Supplying Site, Issuing Sloc,
External PO number, Batch, Comments, Receiving Site, IBD reference, Receiving Sloc, G/L Account, Cost Center, Delivery
Priority, Our Reference. A line fed by two DCs becomes two rows. To confirm with business: Delivery Date = send date
+ 1 day · External PO number = the send ID · Comments = "NIKE-DC REPLENISHMENT" / "NIKE-STORE TRANSFER" · UAE hub
lines from 1D00 first, then 1D01. Issuing Sloc = SL01; the other fields are left blank, as in the sample.

---

## 6. Known gaps (current version)

| Gap | Effect | Tracked |
|---|---|---|
| Open STOs not visible (A-03) | Stock already being sent can be recommended again ("in process" complaints) | TD-8 |
| Minimum DC line qty (P-23) configured but not applied | 1-unit DC lines are possible | To fix with min/max |
| Lead time not modelled (A-10) | Cross-border lines are under-protected | TD-6 |
| No store capacity | Moves can exceed wall / stockroom space | TD-15 (important) → R-18 |
| Lead time, logistics cost | Business to revert after talking to the logistics team | R-24 / Release 2 |
| Trade calendar | Needed for the forecast (events, promotions) | Release 2 |
| Kids ladders not validated | Kids lines follow generic logic | TD-14 #2 |
| Full size = "more than threshold", not "no gaps" | A store missing 2 of 9 key sizes can count as full | TD-14 #1 |
| Engine `auto_approve` is `N` on every full-size top-up | The app decides review from the line itself (L-30); the engine column and the store review drill-down still show `N` on routine 1-unit top-ups | Engine to follow L-30 |
| Age ladder applied through APO only | A store can still receive stock older than its tier allows (14 Dec run: 91 DC lines, 51 IBT lines) | R-22 |
| Approved but not sent | A line approved and never sent is skipped for 2 days as "in process" (R-05) | Open: auto-send at cut-off or release |
| Decisions belong to one run | A second run on the same day starts a fresh queue; earlier decisions drop from view | Open |
| Roles and store scope | Anyone can view as any role, and Send takes every ready line for the country | Parked (role table) |

---

## 7. Issue lookup — what business sees, and which rule explains it

| Business says | Rule(s) | What to check on the line |
|---|---|---|
| "Store sells this but got nothing" | L-11 need ≤ 0 (cover ≥ 14 days incl. in transit); R-03 APO; R-04 move-back; R-05 in process; R-06 DC first; R-07 season; R-09 store gives the style; L-17 HOLD_RECV_CUT; no donor (L-10) | Not-moved / not-replenished reason for that store × SKU |
| "Moved from a faster store to a slower one" | L-12 / L-13 compare **size** ROS; style ROS is only a tie-break | Size ROS of both stores; Review reason "Giver sells the style faster" |
| "Donor left cut size" | L-15 DONOR_ALREADY_CUT (was already cut) or RESHAPED_FULL_RUN; R-11 protects the last key size only if the style sells | Engine note |
| "Receiver still cut after the move" | L-17: the move is held unless it makes the receiver full or the DC tops it up | Held reason "Receiver stays cut-size" |
| "WH has the size but didn't send it" | L-21 need ≤ 0; R-14 ranging; "full size" = more than threshold (TD-14 #1); L-22 rationed to a higher-priority store; P-18 scope | Not-replenished reason |
| "Already in process" | A-03 (open STOs not visible); R-05 only covers app approvals | In transit on the run date |
| "Sold 0 but still received" | Should not happen for IBT since R-15 / L-11; check whether the sale was in the 14-day window (A-04) | Receiver ROS and style ROS |
| "Two seasons on one SKU" | A-08: Season = current SAP season; Original season = launch season | Season vs Original season columns |
| "Store both gives and receives" | Should not happen since R-09. If seen, it is a bug | — |

---

## 8. Open questions (business inputs of 8 Dec)

**Q1 · Which season tags count as core? — ANSWERED 12 Dec: CORE + YEAR.** Carry-forward ages like seasonal. Examples from today's Nike stock:

| Tag | What it is | Example (now / original season) | Units in stock |
|---|---|---|---|
| CORE | Brand core | NIKE tote bag — CORE 2026 / CORE 2024 | 370K |
| YEAR | All-year | Elbow sleeve — YEAR 2010 | <1K |
| SPCF / SUCF / FACF / HOCF | Carry-forward: re-tagged to a new season | Elemental backpack NKBA6032-010 — HOCF 2026 / FALL **2019** | 306K |
| SPRG / SUMR / FALL / HOLI with an old year | Seasonal, never re-tagged | Dri-FIT micro trunk 3-pack — FALL 2024 / SPRG 2022 | — |

Options: **A** core = CORE + YEAR only (carry-forward ages like seasonal; about 86K extra units must leave Tier 1) · **B** core = CORE + YEAR + all carry-forward · **C** a Nike carryover flag per article, if one exists.
Also: does "season start" use the current tag (HOCF 2026 → Oct 2026) or the original (FALL 2019)? With "earlier of season start and first sale", the backpack is aged from its first sale in 2019 either way.

**Q2 · What happens at the end of the PLC if a style is below 65%?** Example: W Nike Cortez LTR Florette (NKIV5675) at Beacon (Tier 1). First received 10 Sep, PLC 3 months → ends 10 Dec. Received 95, sold 35 → **37% ST** vs 65% target. Its age limit at Tier 1 is 6 months (March 2027).

| Option | What the engine does on 10 Dec |
|---|---|
| A | Keeps it at Beacon until the 6-month age limit; moves units to Tier 1 doors with higher ST |
| B | Moves it to Tier 2 now (Tier 1 keeps only styles on target) |
| C | Flags it for markdown now; moves it at the age limit if still unsold |
| D | Keeps 4 weeks of Beacon's sales; sends the rest to stores where it sells better (any tier) |

Also: use each article's PLC code (some Nike articles carry 6 or 12 months) or 3 months for every Nike article?

**Q3 · Capacity:** answered 16 Dec: 130% is the stop; Beacon and the Young Athletes category (all stores) stop at 150%. Still open: whether "no new styles above 120%" stays, and whether Young Athletes means that buying category only or all kids. On 17 Dec 69 of 210 store × division rows are above their stop (new formula and capacity file).
**Q4 · Age ladder volume:** about 166K–308K units are 18 months+ (13–24% of stock) on the season / first-sale basis. Send to DC in weekly batches, or markdown first?
**Q5 · How is age counted? (14 Dec)** From the store's last receipt (used now), the store's first receipt, or season start / first sale? The pull-out list is 166K units (AED 15.5M, 12% of store stock) on last receipt and 415K units (AED 48.8M, 30%) on season / first sale.
**Q6 · SAP upload file (14 Dec):** confirm Delivery Date, External PO number, Comments text and the hub site order (L-34).
**Q7 · Approvals (14 Dec):** who presses Send and for which stores · the NFS approver (tier file says TBC) · whether the size-only rule should also stop lines where the giver sells the style faster than the receiver (125 on 14 Dec).

---

## 9. Change log

| Date | Rule IDs | Change | Requested by |
|---|---|---|---|
| 2026-12-18 | A-24, A-23, R-23 | Recommended markdown depth added to the scorecard, from the measured price response and the outlet value. Price response now also by business category (`plc_price_category`) and built before the decisions. Decision wording changed: "Flag for markdown" became "Mark down" where a depth pays (508 article × country rows in their life) and "No lever closes the gap: plan the exit to factory stores" or "Move what sells: no markdown pays for the rest" where none does (6,194 rows, 254K units). `markdown_flag` now means a markdown is recommended | Chida |
| 2026-12-18 | A-23 | Price response measured from the markdown history (`build_price_response()` in notebook 20; tables `plc_price_events`, `plc_price_response`). Reviewed the earlier pricing work (three notebooks in the other workspace): its daily markdown table is reused as the source; its models (August 2025, UAE, 32 Nike groups) and its rule block (needs access to the `price_automation` catalog) are not used. No decision changed | Chida |
| 2026-12-18 | App (A-19 – A-22) | Sell-through page redesigned (`build/app/plc_view.py`): filters for country, store, division, category, AH2, stage, decision and article; an overview of where the articles are in their life; on selecting an article, a life timeline with today and the dated decision points, and its sell curve (sold so far, heading for, expected pace, target). New in the scorecard for it: `business_category` and `ah2` on `plc_article_country` / `plc_article_decision`, and `plc_article_weekly` (weekly sales of the current life per article and country). No rule changed | Chida |
| 2026-12-18 | A-22, R-23 | Decision points added to the scorecard: lever windows (moves close with under 3 weeks of life left, wider placement with under 6, markdown from week 4), the next dated decision per article, pace against expected and the pace needed. On 18 Dec, of 13,305 articles in their life: moves closed for 3,904 (107K units), wider placement closed for 5,691; new decision "Mark down now: too late for moving stock to help" on 2,986 (103K units), mostly Holiday 2026 articles whose life ends 31 Dec. Units that wider placement can recover fall from 27.6K to 16.6K; margin recoverable by moving stock AED 8.3M (was 9.7M) | Chida |
| 2026-12-18 | A-21, R-23 | Margin test added to the scorecard (target as guardrail). New tables `plc_outlet_value`, `plc_outlet_ratio`; new columns and one new decision in `plc_article_decision`; job order: life, curve, outlet, country, store, decision. On 18 Dec, articles in their life: 634K units expected to be left at life end; sold at full price they earn AED 137M margin, at the outlet they lose AED 13M, so AED 152M is at stake. Moving stock recovers AED 9.7M (34.5K units); the other 599K units need a price decision, and a markdown still beats the outlet down to 64% off (footwear, accessories) or 73% off (apparel) the realised price. 44 article × country rows (757 units) already sell for more at the outlet. App shows the margin figures and the markdown floor | Chida |
| 2026-12-18 | A-19, A-20, R-23 | Scorecard switched to the sell-through per life of the Nike stores BU, and pace is judged against the measured sales curve instead of a straight line (`plc_reference_curve`). Job order in notebook 20: life sell-through, curve, country, store, decision. Effect on 18 Dec: articles in their life 9,551 behind, 544 slightly behind, 1,426 on pace or target met, 1,784 with no reading (before: 8,285 / 957 / 2,596); rows with no reading 28,486 → 8,235. Articles behind are 404K units short at today's pace; moving stock recovers 24K of that (6%). App labels updated (`plc_view.py`) | Chida |
| 2026-12-18 | A-19, R-23 | Sell-through per life by BU added as a separate table, `plc_life_sell_through` (scorecard job, 07:45): sold in the life ÷ (sold + on hand now + sent to the outlet), leftover and new stock together, at style-colour × BU × country. The sell-through e-mail's job and tables are read only and unchanged. Nike stores, articles in their first 13 weeks on 18 Dec: new articles 24.0% against 24.7% on the e-mail reading; carry-overs 22.7% against 56.3%; core 24.2% against 84.9%. Decided the same day: the sell-through target is a guardrail with a margin test on every action. The scorecard does not use the new reading yet | Chida |
| 2026-12-17 | A-18, R-23 | Carry-overs get a new life each season they are listed in: `cfg_article_launch_trasix` now holds one row per article and season, and the launch date uses the latest intro date that has passed. At life end an article listed in a next season is held, not sent to factory stores. Not in the files → first store receipt (business to update later). Scorecard on 17 Dec: life-over stock in full-price stores 24% (42% with one life from the earliest intro date; 26% under the rule before today); 1,027 article × country rows (15K store units) held for a next season. Sell-through for carry-overs is still the whole-history reading (TD-18) | Chida |
| 2026-12-17 | A-18, R-23 | Launch date added: later of Retail Intro Date (TRASIX files, `cfg_article_launch_trasix`, loader `load_launch_dates.py`) and first receipt at any store. New columns in `article_age` (01b); the life-cycle scorecard (20) starts each life at it. Scorecard effect on 17 Dec: launch date earlier for 61,041 of 103,532 article × country rows (median 67 days; the earlier rule used the country's own first receipt and never started before the season), later for 5,555 (carry-overs restart); life-over stock in full-price stores 26% → 42%. Age for pull-outs unchanged (A-14) | Chida (business 17 Dec) |
| 2026-12-17 | R-18, P-24, R-26 | Business remarks of 16 Dec: 130% is the stop; Beacon (1172) stops at 150% (`CAPACITY_STOP_PCT_BY_STORE` = 1172:150), replacing the exemption set earlier the same day. Beacon is above 150% in apparel and accessories and stops receiving there; its pull-out is measured against 150%. Young Athletes at 150% in all stores: to build. Effective from the 18 Dec run | Business 16 Dec / Chida |
| 2026-12-17 | R-18, P-24, R-26 | Capacity locked: `NIKE FALL27 Capacity File_v4.xlsx` now also loaded for Beacon (1172) and Jordan Dubai Mall (1122), so all 59 stores in the file use it. Beacon is exempt from the capacity limit (`CAPACITY_EXEMPT_STORES` = 1172; band `EXEMPT` in 01b, no receive block, no capacity pull-out in 09). Jordan Dubai Mall is above 130% in all three divisions on the new values and stops receiving. Effective from the 18 Dec run | Chida |
| 2026-12-17 | R-18, P-24 | Capacity: new file `NIKE FALL27 Capacity File_v4.xlsx` loaded for 57 stores (Beacon 1172 and Jordan Dubai Mall 1122 held on the earlier file; stores not in the file unchanged; backup `cfg_store_capacity_bak_20261217`). Utilisation formula: ATP on hand + in transit − stock SAP already marks for pull-out (`CAPACITY_NET_OF_SAP_APO` = Y; 01b), worked out in units (drives the band) and in options (measure only). Effective from the 18 Dec run | Chida |
| 2026-12-17 | all | The engine called "dev" became the live engine: daily run 07:15 GST (job `nike_stock_movement_pipeline`), article scorecard 07:45. The earlier 9-store engine is retired (job paused, app stopped). No rule or parameter changed. In entries below, "dev" means today's live engine and "prod" the retired one | Chida |
| 2026-12-14 | L-30 | Review e-mail list follows the same size-only rule for dev runs (`nike_consolidation_dev.agent_review_actions_for`, `build_review_pack.py --env dev`). The prod list keeps its earlier rule: prod has no store tiers | Chida |
| 2026-12-14 | L-30, P-19, P-20, P-33, R-21 | Auto-approval follows the business rule only: size max per tier. High value, large qty, style-speed, A+ display and top-up triggers switched off (`REVIEW_RULE = SIZE_MAX`). Review lines 1,138 → 290 | Chida |
| 2026-12-14 | A-14, P-32, R-22, R-26 | Age counted from the store's last receipt of the style (`AGE_BASIS = LAST_GRN`), then the DC's, then the earlier basis. For now; business to confirm (Q5). Dev only | Chida |
| 2026-12-14 | R-26 | APO figures are review numbers only, not for action | Chida |
| 2026-12-14 | L-30 | (Superseded the same day by the size-only rule.) A 1-unit full-size top-up is routine unless high value or above the tier size max (trial). "Above tier size max" worked out from stock, not the engine flag | Chida |
| 2026-12-14 | R-21 | Lines above the tier size max go to the allocator: confirmed | Chida |
| 2026-12-14 | R-16, L-33, L-34, P-34, P-35 | Approval flow written down (routine → allocator → line manager → Send); review queue grouped by reason and store; SAP order upload file in the business template | Chida |
| 2026-12-14 | A-14 | Bug fix: articles with no parent style shared one first-sale date; each now uses its own | Code review |
| 2026-12-12 | R-17, R-18, R-20, R-21, R-26, R-27 | Tiers, capacity, DC-or-region and size min/max switched on in dev (`BUSINESS_RULES_ON`). APO added as a movement type (country DC, 120% target, core = CORE + YEAR, no volume cap). Zero sellers → markdown list | Chida (business decisions 12 Dec) |
| 2026-12-12 | A-15 | First-arrival fallback: store GRN → DC GRN → first day of the current season. Tier-file grades confirmed | Chida (business call) |
| 2026-12-12 | R-17, R-25, A-06 | Active store list and grades now come from the tier file (70 stores): **added** 3630 City Centre Bahrain, 3213 Al Khuwair, 6 Egypt stores (Egypt WH 8D01); **removed** 2006, 2022, 2205, 2232, 2236, 2239, 3620, 2038, 1406 (no tier). Grades changed to the tier file's: 2016 NVS→C, 2044 B→A, 2054 A+→A, 2056 A+→A, 3622 A→B | Tier file 11 Dec |
| 2026-12-11 | all `C-xx` → `R-xx` | "Constraints" renamed **business rules**; IDs renumbered C → R, numbers unchanged | Chida |
| 2026-12-11 | R-17 – R-25, A-14 – A-17, P-24 – P-30 | Business inputs of 8 Dec: tiers, capacity band, slow / zero sellers, DC-or-region, size min / max, age ladder, PLC target, stock health, Egypt. Agreed, to build | Gagan (comments 8 Dec), tier file 11 Dec |
| 2026-12-06 | R-15, L-11c | A+ display sizes only for A+ doors that sold the style | Validation 30 Nov (Toufail) |
| 2026-12-06 | L-02, L-16 | Style ROS counts sold-out sizes (was in-stock sizes only) | Code review |
| 2026-12-06 | R-09 | One role per store × style (IBT and DC) | Validation 30 Nov (Toufail) |
| 2026-12-07 | A-08 | Season = current SAP season (RF_SEASON + RT_SEAYR), raw code; original season shown separately | Validation 30 Nov |
| 2026-12-06 | L-30 | Review flags extended; Review reason column | Validation 30 Nov |
| 2026-11-26 | A-05 | Currency: divide by exchange rate (KW / BH / OM sales were understated) | Code review |
| 2026-11-26 | R-05, L-18, R-13 | In-process skip; Return to DC list; consolidation cap | Validation 25 Nov (points 5, 9, TD-12) |
| 2026-11-25 | R-03, L-12, L-13, R-11, L-23, P-12 | APO memory 90 days; slowest donor first; fast-donor keep; core-size protection; size fill; DC window 90 → 28 days | Validation 25 Nov (Ajaya, Sonam: points 1–4, 8, 10, 11) |
| 2026-10-07 | R-04 | No move-back for 30 days | Business |
| 2026-09-22 | R-06, A-09, A-10, L-21 | Unified DC map; DC-first rule; flat 14-day cover; display floor = 1 per key size | Business |
