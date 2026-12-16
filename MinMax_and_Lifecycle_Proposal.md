# Min/Max Replenishment and Article Lifecycle Management — Proposal

*Prepared 2026-12-07. Proposal only: nothing here is built. Builds on `Replenishment_Approach.md` (2026-08-18) and
the current dev engine (consolidation 00–08, DC replenishment 10–13, opening packs, return to DC).*

---

## Part A — Min/max replenishment

### A1. What business is asking for, in our terms

"Min/max" is the retail name for a periodic-review **(R, s, S)** policy:

- **Min (s)** = the reorder point. When a store's inventory position for a SKU (on hand + in transit + open
  orders) falls to or below min, we send stock.
- **Max (S)** = the order-up-to level. We send enough to bring the position back up to max.
- **Safety stock** is the part of min that protects against demand being higher than expected during the lead
  time. It is not a separate number to manage; it is built into min.

The business goal behind it ("auto-generated so we reduce the approval button"): if min and max are set by a
policy everyone has agreed, the lines inside policy can be auto-approved and people only review exceptions.

### A2. What the engine does today

`10_replen_demand` already runs an order-up-to model, without a min:

- `S = max(rate × (review period + lead time), display floor)`; send `S − (on hand + in transit)` whenever it is
  positive.
- Rate = a single sales rate per store × size (28 days), with no distribution behind it.

Three consequences:

1. **No min means drip-feeding.** Any shortfall of 1 unit creates a line, so we get many 1-unit lines (60% of
   transfer lines were single units in the August analysis). A min batches these.
2. **No explicit service level.** Protection comes only from rounding up and the display floor, so a fast core
   style and a slow fashion style get the same protection.
3. **Size-level rates over 14–28 days are noisy.** A size that sold once looks like 0.036/day; one that sold zero
   looks dead, even when the style sells well at that store.

### A3. Literature review

| Topic | Key work | What it says | What we take |
|---|---|---|---|
| (R, s, S) policies | Silver, Pyke & Thomas, *Inventory and Production Management in Supply Chains* (4th ed., 2017); Axsäter, *Inventory Control* (3rd ed., 2015) | Periodic review with a reorder point and an order-up-to level is the standard policy for items reviewed on a fixed cycle with a fixed cost per shipment. Min covers demand over the lead time, max covers the review period + lead time | The policy shape. Min also stops 1-unit lines |
| Safety stock under normal demand | Same texts (`z·σ·√L`) | Valid when demand per period is large and roughly normal | **Not for us.** 85% of store × size sell ≤3 units in 90 days; the normal approximation gives negative or meaningless quantities |
| Slow and intermittent demand | Croston (1972), *Operational Research Quarterly* 23(3); Syntetos & Boylan (2005), *Int. J. Forecasting* 21(2); Syntetos, Boylan & Croston (2005), *JORS* 56 | Separate "how often it sells" from "how many when it sells". Classify SKUs by average gap between sales (ADI) and size variability (CV²) into smooth / erratic / intermittent / lumpy, and pick the method per class | Classify store × SKU; use count models for the intermittent majority |
| Obsolescence | Teunter, Syntetos & Babai (2011), *EJOR* 214 | Croston-type methods keep forecasting demand for items that have stopped selling; TSB updates the probability of a sale every period, so it decays for dying items | Fashion items die by design; the rate must decay at end of life (ties to Part B) |
| Count distributions and lost sales | Agrawal & Smith (1996), *Naval Research Logistics* 43 | Retail store-SKU demand fits the **negative binomial** better than Poisson or normal, and the model can be estimated when stock-outs hide true demand | Use negative binomial (NB) for min/max quantiles; correct the rate for days the size was out of stock |
| Store replenishment with lost sales and fill rate | van Donselaar & Broekmeulen (2013), *Int. J. Production Economics* 143 | Practical safety-stock formulas for periodic review, positive lead time, minimum shipment sizes and a fill-rate target when unmet demand is lost (not back-ordered) | Retail stores lose the sale; set targets as **fill rate**, account for the minimum line qty |
| Fashion store replenishment | Caro & Gallien (2010), *Operations Research* 58(2) — Zara | Ships to stores from a limited central stock, using size-level forecasts and the effect of a broken size run on sales; deployed company-wide, increased sales | Same structure as us: a finite DC pool rationed across stores, sizes matter |
| Broken assortment | Smith & Achabal (1998), *Management Science* 44(3) | Once key sizes run out, the remaining sizes sell more slowly too | Supports the full-size threshold and the display floor inside max |
| Pooling noisy store data | Hyndman et al. (2011), *Computational Statistics & Data Analysis* 55(9); Wickramasuriya, Athanasopoulos & Hyndman (2019), *JASA* 114 | Forecasts at a higher level (style, store cluster) are more stable. Reconcile them down to the size and store level instead of forecasting every size separately | Forecast the **style** at the store, split into sizes with a size curve |
| Allocating a short DC pool | Silver, Pyke & Thomas (ch. on multi-echelon / allocation); Caro & Gallien (2010) | When supply is short, give each next unit to the store where it adds the most expected sales (marginal analysis). This is optimal when the value of extra units falls as a store gets more | Replace "grade first" rationing with expected-sales-first rationing, grade as a tie-break |
| Early sales signals | Fisher & Raman (1996), *Operations Research* 44(1) | Early sales of a new item predict its season far better than pre-season plans | Re-estimate new styles' rates quickly after launch (Part B) |

**Conclusion of the review:** the textbook FMCG approach is wrong for us, as the August document found. The right
version of min/max for a fashion network is (R, s, S) with three changes:
1. Discrete (negative binomial) demand quantiles instead of normal safety stock.
2. Style-level demand split into sizes.
3. A rationing step for the finite DC pool.

Business gets the min/max they asked for, and the maths fits demand that is slow and lumpy.

### A4. Recommended model

**Step 1 — demand rate per store × style (more stable than per size)**
- Units sold over the last 8 weeks, weighted towards recent weeks (exponential weights, ~3-week half-life).
- Leave out days the style was not displayable at the store (censoring correction).
- **Shrink towards the store cluster's rate.** A store with little history borrows from similar stores; one with
  a lot of history mostly keeps its own rate:
  `λ_store,style = (weighted units + α · λ_cluster · T) / (T + α)`.
- Multiply by a lifecycle factor (launch ramp, in season, end of life) from Part B.

**Step 2 — split into sizes**
- `λ_sku = λ_store,style × share_size`, where the size share comes from the **cluster's size curve**
  (smoothed towards the network curve when the cluster has little data).
- This removes the "size sold once = 0.036/day, sold zero = dead" noise that drove several of the validation
  complaints.

**Step 3 — set min and max from the negative binomial distribution**
- Demand over a horizon H days is NB with mean `μ = λ_sku · H`. The dispersion parameter is estimated per category
  from history (variance = μ + μ²/k).
- **Max** `S = max(display floor, NB quantile at the target fill rate over R + L)`.
- **Min** `s = max(display floor − 1, NB quantile over L)`. If `S − s` is smaller than the minimum line qty, lower
  `s` so every shipment is at least that qty.
- **L** = lead time for the actual lane (UAE hub → KSA differs from 2D22 → KSA; see TD-6). R = how often the store
  can receive (daily run, but deliveries 2–3 times a week).
- **Target fill rate by segment**, set with business:

  | Segment | Suggested fill rate |
  |---|---|
  | Core / carry-over (CORE, YEAR, xxCF) | 95% |
  | In-season, selling | 90% |
  | In-season, slow (behind target sell-through) | 80% |
  | Last 4 weeks of the product life cycle | 0% — no replenishment; sell down, consolidate or return |

**Step 4 — cap and ration**
- Cap max by store capacity (TD-15) once the file arrives.
- When the DC cannot fill all stores, allocate unit by unit to the store × SKU with the highest **expected extra
  sales × margin**, with grade as a tie-break. This replaces today's grade-first order.

**Step 5 — auto-approval**
- Lines inside policy (position ≤ min, qty = max − position, no capacity breach, normal value) are
  **auto-approved**.
- Only exceptions go to people: high value, the capacity bound hit, a manual override of min/max, kids until
  their rules exist, and A+ display-only lines.
- This is what "reduce the approval button" needs.

**What carries over unchanged:** APO block, move-back block, in-process block, season gate, DC-first guard,
one role per store × style. Min/max replaces only the need calculation in 10 and the rationing order in 11.

### A5. How we prove it before switching

Back-test on the last 26 weeks of actual sales and stock, per store × SKU, replaying day by day:

| Policy | Measures |
|---|---|
| Current (rate × window, no min) | Fill rate (sales ÷ (sales + estimated lost sales)), days a key size was missing, average stock cover, number of lines and units shipped, DC stock used |
| Min/max at 90% fill rate | Same |
| Min/max at 95% fill rate | Same |

**Pass criteria (proposed):** same or better fill rate with **≥30% fewer lines** and no increase in cover. Then a
shadow run in dev beside the current logic for 2 weeks, and an allocator review, before it replaces anything.

**Decisions needed from business:**
- fill-rate targets by segment;
- the minimum line qty;
- delivery days per store;
- the auto-approval rules;
- store clusters (or let us derive them from sales mix).

---

## Part B — End-to-end article lifecycle management (the target state)

### B1. The objective

Every article launches with a plan:
- a product life cycle (PLC), e.g. 12 weeks;
- a target sell-through, e.g. 80% by end of PLC, where sell-through = units sold ÷ units received, per style ×
  country.

The system's job:

> Get each style to its sell-through target by the end of its life cycle, at the highest possible margin. It uses
> the cheapest lever first: put stock where it sells, keep the size run sellable, and mark down only when moving
> stock cannot close the gap.

All the engine's moves (allocation, replenishment, consolidation, return to DC, markdown) become levers serving
one goal per article, instead of separate rule sets.

### B2. The levers, in order of margin cost

| Lever | Margin cost | Status |
|---|---|---|
| 1. Initial allocation / opening packs (right stores, right size curve) | none | Built (SP27 opening packs, forecast for new launches) |
| 2. Replenishment from DC (min/max, Part A) | low (shipping) | Built as order-up-to; min/max proposed |
| 3. Store-to-store rebalancing (consolidation, size-run repair) | low–medium (transfer cost) | Built |
| 4. Return to DC / move to outlet (NVS) | medium (transfer + slower channel) | Return-to-DC review built; NVS rule missing |
| 5. Promotion (temporary price cut) | medium | Not built; needs promo calendar |
| 6. Markdown (permanent price cut, in steps) | high | Not built; needs price elasticity |

### B3. The weekly decision loop

For every live style (country level, drilling to store × size), every week:

1. **Where is it?** Weeks since launch, weeks left in PLC, sell-through to date, stock by location, size-run health.
2. **Where will it end without action?** Forecast the remaining weeks (Part A demand model × lifecycle curve) and
   project the end-of-PLC sell-through.
3. **Is it on track?** Compare with the target curve: the expected sell-through for this week of life, from past
   styles of the same category, price band and launch season.
4. **If behind, try the cheapest lever first:**
   - Can moving stock to stores where it sells (and fixing broken size runs) close the gap? → transfers.
   - If not, what is the **smallest markdown step** that closes it, given the style's price elasticity? → markdown
     proposal.
   - If the PLC is nearly over and markdown is not allowed or worth it → outlet / return to DC.
5. **If ahead** (selling faster than plan), protect margin: no markdown; replenish and rebalance to keep size runs
   full; flag for a re-buy if the line is continuous.
6. **Zero sellers and low sell-through** fall out of this loop naturally: they are the styles furthest behind
   their curve, with a recommended action instead of a flag only.

### B4. The optimisation behind it (final phase)

Per style, over the remaining weeks t = 1…T, rolling and re-solved weekly (the approach Caro & Gallien deployed at
Zara for clearance pricing, *Operations Research* 60(6), 2012):

- **Decide:** price step per week (from the allowed markdown ladder), store allocations and transfers.
- **Maximise:** expected revenue − cost of goods − transfer cost − end-of-life residual cost.
- **Subject to:**
  - sell-through by end of PLC ≥ target (or a penalty for missing it);
  - stock balances by location;
  - store capacity;
  - prices only go down (markdown, no re-raise within PLC);
  - **Nike brand pricing rules** (markdown timing and depth windows for a mono-brand partner — must be confirmed);
  - maximum transfers a store can execute per week.
- **Demand model:** base rate × lifecycle curve × price effect `(price / full price)^elasticity` × broken
  assortment effect (fewer key sizes → slower sales; Smith & Achabal 1998).
- **Price elasticity:** estimated by category × price band × lifecycle stage from past markdowns and promotions,
  pooled across categories so thin data is usable. Seasonality and stock levels must be separated from the price
  effect, using debiased machine learning (Chernozhukov et al., 2018, *Econometrics Journal* 21). The dynamic
  pricing foundations are Gallego & van Ryzin (1994, *Management Science* 40(8)) and the review by Elmaghraby &
  Keskinocak (2003, *Management Science* 49(10)). Ferreira, Lee & Simchi-Levi (2016, *M&SOM* 18(1)) show a
  deployed retail case of demand-learning plus price optimisation.

### B5. Agent versus deterministic code

| Part | Who does it | Why |
|---|---|---|
| Forecast, min/max, transfers, markdown optimisation, constraint checks | **Deterministic code** (SQL / Python, versioned, back-tested) | Numbers must be reproducible, auditable and the same every time |
| Weekly monitoring and triage ("which 50 styles need attention and why") | **Agent** over the deterministic outputs | Prioritising, explaining and summarising is where an agent adds value |
| Explaining a recommendation, answering "why not moved", what-if scenarios ("what if 20% off from week 8?") | **Agent** calling the optimiser as a tool | Natural-language access to the model for allocators and merchants |
| Approvals, overrides, sending to SAP | **People**, through the app; auto-approve within policy | Business owns price and stock decisions; the agent never sets a price on its own |

Guardrails for the agent:
- read-only on prices and stock;
- every proposal traces to an optimiser run id;
- markdowns always need human approval in phases 1–3;
- a full log of what was recommended, approved and executed.

### B6. Roadmap

| Phase | Scope | Builds on | Needs from business / data | Indicative effort |
|---|---|---|---|---|
| **0. Stabilise** | Close the validation fixes; business sign-off on the current engine; clarification items (TD-14) | Current dev engine | TD-14 answers; STO feed (TD-8); capacity file (TD-15) | 2–4 weeks |
| **1. Lifecycle tracker** | Per style: PLC dates, sell-through to date vs target curve, projected end sell-through, zero-seller and low sell-through flags with the recommended existing lever (rebalance, return to DC, NVS). Deterministic, in the app | Sales, stock, launch dates (SP27 catalogue intro dates), return to DC | PLC length and sell-through target per category; sell-through definition; NVS rules | 4–6 weeks |
| **2. Min/max replenishment** | Part A model; capacity cap; expected-sales rationing; auto-approval of in-policy lines; back-test, then shadow run | 10/11, lead times (TD-6) | Fill-rate targets, delivery days, minimum line qty, clusters | 6–8 weeks |
| **3. Price elasticity + markdown recommender** | Elasticity models; markdown suggestions for styles behind their curve (smallest step that closes the gap); simulate before / after; human approval; test on a subset of stores or one country first | Phase 1 projections | **Price and markdown history, promo calendar**, cost/margin, Nike markdown rules | 8–12 weeks |
| **4. Joint optimisation + agent** | One weekly optimiser per style across allocation, replenishment, transfers and markdown; agent layer for triage, explanation and scenarios; auto-approve within guardrails | Phases 1–3 | Governance on what may be auto-approved | 3–6 months |

### B7. How we measure it

**Per style, per season:**
- sell-through at end of PLC vs target;
- full-price sell-through;
- gross margin % and markdown cost as % of sales;
- end-of-life stock (units and AED) left after the PLC.

**Operational:**
- key-size availability;
- weeks of cover;
- transfers per 100 units sold;
- lines auto-approved vs reviewed.

**Baseline:** the same measures for the last two seasons, before any phase goes live.

### B8. Main risks

- **Price data:** elasticity needs history with real price variation. If markdowns were rare or always deep,
  estimates will be weak at first. Start with pooled category-level estimates and learn from controlled tests.
- **Brand rules:** Nike may restrict when and how much its partner can mark down. These constraints must be
  confirmed before phase 3 and could limit the markdown lever.
- **Execution capacity:** stores can only process so many transfers a week. This must be a constraint, otherwise
  the optimiser proposes moves stores cannot do.
- **Data gaps that block phases:**
  - open STOs (TD-8): needed for an accurate inventory position;
  - store capacity (TD-15);
  - launch dates and PLC per article beyond SP27;
  - the promo calendar.
