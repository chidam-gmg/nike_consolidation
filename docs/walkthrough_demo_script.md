# Walkthrough demo script — Nike Stock Movement Engine (dev app)

**Total:** ~45 min · slides 1–13 (~20 min) → live demo on **dev** (~25 min) → close.
**Deck:** https://claude.ai/artifact/CcRtVyCVmfMPyV46MS228y (speaker notes on every slide)

Everything live is shown from **dev**. It has the latest changes: pull-backs, tiers, capacity, approval flow, SAP file, Egypt. Say so at the start of the demo: "This is the dev environment, which runs daily on the full store list. The business is validating it before it goes to prod."

---

## What dev has (checked in Databricks, 15 Dec)

| Item | Detail |
|---|---|
| **Dev app** | `nike-consolidation-dev`. Reads schema `sports_analytics_test.nike_consolidation_dev` only, never prod tables. |
| **App hours** | Auto-starts **07:00** and stops **19:00 GST, Mon–Fri** (jobs `nike-app-dev-autostart` / `-autostop`). **Not up at weekends or in the evening** unless started by hand. |
| **Scheduled pipeline** | `nike_stock_movement_pipeline_DEV` (job 209452681291751). **Daily 11:00 GST**, unpaused, 16 tasks, ~10–14 min. **Last 7 runs all succeeded** (8–14 Dec). |
| **Tasks** | Same core as prod (00–08, 10–13) **plus** `business_inputs` (01b), `apo` (09 pull-backs) and `lm_views` (09b line manager views). |
| **Notebooks** | Workspace folder `/Users/chidambaram.s@gmg.com/nike-consolidation-pipeline-dev` |
| **New launch** | `nike_new_launch_pipeline_DEV` (job 428307392125814): forecast (21) → opening pack (22). **No schedule**; last run 21 Nov. |
| **CORE forecast** | Notebook `20_core_forecast_alloc`. **No job**; run by hand. Results show in the app's Forecast & allocation tab. |
| **Runs from the app** | The dev app **cannot trigger runs or change config** (`APP_MODE=dev`). Approvals and sends write only to the dev decision tables. |

---

## Before the meeting

- [ ] **Book it Mon–Fri, after ~11:20 GST and before 19:00.** Then today's dev run has finished and the app is up.
- [ ] Confirm today's 11:00 run of `nike_stock_movement_pipeline_DEV` succeeded (Workflows → job → Runs). If it failed, demo from yesterday's run and say so.
- [ ] Open these tabs, in this order:
  1. **Dev app**. Check the top caption "Data refreshed" shows today.
  2. **Databricks → Workflows → `nike_stock_movement_pipeline_DEV`**, Tasks tab.
  3. **Catalog Explorer → `sports_analytics_test.nike_consolidation_dev` → `recommendations`**.
  4. **Workspace → `nike-consolidation-pipeline-dev`** folder.
  5. **Rulebook**: `docs/stock_movement_rulebook.html`, opened locally.
- [ ] Pick **one example line**: an out-of-stock receiver at a Beacon or A+ door, fed by a dead giver in the same country. Note the store, SKU and qty.
- [ ] Pick **one Held line** (size-run break or season gate) and **one pull-back line** (age or capacity).
- [ ] **Don't press Send on real lines.** It records a send in dev, and the engine then skips those store × SKUs for 2 days (R-05), which changes what the business sees. Show the Send screen only, or use one line you're happy to block.
- [ ] Zoom the browser to 125%. Close anything sensitive.

---

## Part 1 — The dev app (12 min)

### 1a. Engine view (role = Engine) · 5 min
| Click | Say |
|---|---|
| **Live monitor** | "Today's 11:00 run: when it finished, what it read, the headline numbers." |
| **Daily brief** | "The plain-language summary of the run." |
| **Store consolidation** → Recommended | "Each line is a store-to-store move with three reason columns: why the receiver needs it, why the giver qualifies, why it was safe." Open the **example line**. |
| Switch to **Held** | Open the Held line. "A guardrail blocked it. It shows the would-be receiver and qty, and needs a human call." |
| **Not moved** | "Every store × size lands in exactly one bucket." |
| **Replenishment (DC → store)** | "Warehouse-to-store lines (display, depletion, full size), plus the need we couldn't fill and why." |
| **Forecast & allocation** | "CORE: 8-week forecast per style × country, split to store × size, then shared out from the warehouse." |
| **New launches** | "Spring 2027 styles: launch forecast from look-alike launches, and the opening pack within the buy." |

### 1b. Role pages · 7 min (switch role in the sidebar)
| Role → page | Say |
|---|---|
| **Allocator → Today** | "The allocator sees only what needs them. Lines inside the tier size max (Tier 1: 5, Tier 2: 3) are auto-approved: on 14 Dec, 290 of 11,402 needed a person. Approve, change qty, or reject with a reason; or approve a whole group after a preview." |
| **Allocator → Return to DC** | Open the pull-back line. "Stock no store will sell: over 18 months, past the tier age limit, or store over 120% capacity. Approved lines produce the pull-back file." |
| **Allocator → Sent to SAP** | "Send builds the business's 15-column SAP upload file. Nothing reaches SAP until someone presses Send." *(Don't press it; see prep.)* |
| **Line manager → Review** | "Store × division view from the 11 Dec LM review deck: options, full vs cut size, age bands, pull-outs, capacity." |
| **Line manager → Approvals** | "Changes over ±1 unit, rejections and added lines land here: Approve, Keep the engine's qty, or Send back." |
| **Line manager → Rules** | "The settings the engine runs on: opening pack, size rules, transfers, what needs a person, stores, plus a change log. Read-only here." |
| **Executive → Impact** | "The leadership view of what the moves are worth." |

> If a page is slow, say "this reads live from Databricks" and move on. Don't wait more than 10 seconds.

---

## Part 2 — Databricks (8 min)

| Show | Say |
|---|---|
| **`nike_stock_movement_pipeline_DEV` → Tasks** (graph) | "Same picture as the slide: 16 tasks. Shared steps, then the store-to-store branch (04–05) and the warehouse branch (10–11). They meet at 08, the receiver guard. Then 09 pull-backs, then publish (06, 12) and the line manager views (09b)." |
| **Schedule** (job details panel) | "Every day at 11:00 Dubai time, about 10–14 minutes. Prod runs the same core at 10:30. Dev adds the new steps while the business validates them." |
| **Runs** tab | "Seven green runs in a row." Open today's run and show the per-task durations. |
| Notebook **04_match_size** (top markdown only) | "Per country × SKU, the fastest receiver draws from the slowest giver. Country is in the partition key, so nothing crosses a border." |
| Notebook **09_apo** (top markdown) | "Pull-back triggers in priority order: age over 18 months, tier age limit, capacity." |
| Catalog → `nike_consolidation_dev.recommendations` → **Lineage** | "Upstream: SAP sales, ATP, in-transit, product and store masters, business config. Downstream: the app." |
| Catalog → `run_stats_history` → Sample data | "One row per run, with the reconciliation that every unit is accounted for." |
| **`nike_new_launch_pipeline_DEV`** | "New launch forecast, then opening pack. Run on demand when a season's catalogue is loaded; last run 21 Nov." |

Say it plainly: "The CORE forecast notebook (20) has no job yet. It's run by hand while we validate it."

---

## Part 3 — Rulebook and docs (5 min)

| Show | Say |
|---|---|
| Rulebook → **How to use this document** | "Four ID types: R business rules, A assumptions, L logic, P parameters. Only the business changes an R." |
| **Section 3.1**, rules agreed 8 Dec | "Tiers, capacity, size min/max, age ladder, pull-backs. Each shows its status, and these are the ones running in dev now." |
| **Section 7, Issue lookup** | "When the business challenges a line, we match its reason to a rule. Rule followed: we discuss changing the rule. Rule broken: it's a bug, and we fix it and add a check." Tie it back to your example line. |
| **Section 9, Change log** | "Nothing changes silently: date, requester, rule IDs." |
| `TECH_DEBT.md` | "TD-15 store capacity and TD-14 business clarifications need your help." |

---

## Close (2 min) — the asks
1. A **sign-off date** with the business to promote dev to prod (pull-backs, tiers, capacity, approval flow, SAP file, Egypt).
2. Help unblock **SAP transfer (STO) feed access**: stock in process is invisible until goods issue.
3. Chase the **store capacity file** (TD-15) and the **kids size rules**.

---

## Likely questions

| Question | Answer |
|---|---|
| Why show dev, not prod? | Dev has the latest business rules (8–14 Dec) and runs daily on the full store list. Prod stays stable until the business signs off. |
| Does it push to SAP automatically? | No. The allocator presses Send and uploads the file (R-16). |
| Why move store-to-store if the warehouse has stock? | It doesn't. Warehouse first (R-06 / R-20). |
| How accurate is the forecast? | CORE: model contest back-tested on 3 past cut-offs. New launch: SP26 79% style error, 45% within 2×, +3% bias. Launches are noisy; the aim is to beat the manual guess and stay unbiased. |
| Lead time? | Not modelled. Flat 14 days for every country (A-10). Cross-border lanes take longer. |
| Can other brands use it? | Built for Nike. Onboarding inputs are already collected for Timberland, Converse, Vans, Columbia and The North Face (`brand_onboarding/`). |
| Is the money benefit measured? | Shown (3-week sales − AED 5/unit) but not used to decide (L-31). Post-move sales tracking isn't built yet. |
| Can the app start a run? | The dev app can't (read-only for runs and config); the scheduled job does it. The prod app can trigger the prod job. |

---

## If something breaks
- **Dev app is stopped** (outside 07:00–19:00 Mon–Fri): start it from Databricks → Compute → Apps → `nike-consolidation-dev` → Start (takes a few minutes), or run the `nike-app-dev-autostart` job.
- **Today's dev run failed:** open the failed task and show the error. "This is what monitoring looks like." Then demo yesterday's run.
- **Databricks login:** keep screenshots of the job graph and lineage as a fallback.
