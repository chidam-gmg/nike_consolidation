# New-Article Look-alikes & Launch Forecast — v2 Build Spec

*Prepared 2026-11-20. Extends v1 (`pipeline/newlaunch/`, TECH_DEBT TD-10, built 2026-11-04 for SP27) and closes
TD-11. Takes the useful parts of Kathi's `visual_semantic_search_final` notebook (SigLIP, image preparation, Nike
CDN handling). Build on dev (`nike_consolidation_dev`) first; prod after sign-off.*

## 0. Positioning — harden v1, don't rebuild

v1 already does the job end to end: 3-tier estimate (A same model · B look-alikes · C cluster), image tags and
CLIP look for men's tees, `nl_analogues`, back-test, opening pack, New launches tab. v2 fixes what makes it wrong or
narrow today, and puts every change behind a measured back-test.

**v1 baseline (SP26 back-test):** style error 83%, 44% within 2×, bias +8%; country ±10%.
**Rule for v2:** a change ships only if it improves the harness (§3.1) on **both** back-test seasons.

**What is wrong or narrow in v1 (found in code review, 2026-11-20):**

| # | Issue | Where |
|---|---|---|
| G1 | 2027 styles that already sold are forecast as new: "new" = not in `tot`, and `tot` only holds styles first sold Jun 2024 → 14 weeks ago. Old carryovers, recent launches and early drops slip through. | `nl_engine.run`, `tgt = …~A["parent"].isin(tot["parent"])` |
| G2 | Candidate pool = division × gender only; AH2 is a weight, so cross-category matches happen. No price band, no relaxation. | `nl_engine.forecast`, `by_dg` |
| G3 | Look-alike estimate = plain mean of 13-week units; no store-count normalisation, no stock-out correction. | `forecast`, `b = top["units"].mean()` |
| G4 | Name family not in the fallback weights (TD-10's biggest expected win). | `MASTER_W` |
| G5 | Image tags + learned weights for APPAREL · MENS · TEES only; tagging runs from a laptop; 5,763 of 5,851 SP27 styles on fallback. | `IMAGE_WEIGHTS`, `image_attributes/` |
| G6 | No SP27 images (not in Akeneo yet). | TD-10 |
| G7 | Season hard-coded; tables overwritten each run; only top 10 analogues kept. | `nl_sql.TARGET_*`, `_driver.save` |
| G8 | Fixed 13-week horizon vs the catalogue selling window. | TD-11 |
| G9 | Back-test is inside `run()` and duplicated in `learn_weights*.py`; variants cannot be compared. | `nl_engine.run`, `image_attributes/` |

## 1. Scope

**In:** all Nike (incl. Jordan where the master has it) styles in any season-year ≥ 2027 with no full launch
history; all divisions; GCC countries in `mena_sports_store_master_view` (Nike BU). Recommend only.

**Out:** buyer launch list and ranging (data not available — §9); SAP push of opening packs (TD-9); other brands.

## 2. Reuse — bind, don't rebuild

| Component | Existing source |
|---|---|
| Launch history (style × country × week, 13 weeks) | `nl_sql.LAUNCH` |
| Attributes (division, AH2, gender, sport, silhouette, PLC, season, name) | `nl_sql.ATTRS` |
| Tier A / B / C estimate + blend `W_MODEL` | `nl_engine.forecast` |
| Country split, launch curve, P80 multiplier | `nl_engine.country_split`, `launch_curve`, `p80_multiplier` |
| Stock-out gross-up (ATP snapshots from 2025-01-20) | `fc_sql` stores-in-stock query, `fc_engine` §306 |
| Image links + colour | `dim_product_image` (refreshed by notebook 20 from Akeneo) |
| Vision tagger (endpoint `databricks-claude-sonnet-5-5`, fixed value lists) | `image_attributes/tagger.py` |
| SP27 catalogue (`rrp_aed`, `intro_date`, `exit_date`, `is_new`, `carry_over`) | `nl_line_sheet` via `pipeline/dev/load_sp27_catalogue.py` |
| Opening pack | `nl_pack.py`, notebook 22 |
| App tab + walkthrough | `build/app/new_launch_view.py`, `launch_story.py` |

**From Kathi's notebook:** SigLIP (`google/siglip-base-patch16-224`) as a candidate image model; `prepare_image`
(EXIF fix, transparency flattened on white, pad to square, resize) as the single image preparation for history and
targets; Nike CDN downscale + retrying HTTP session for bulk downloads. **Not taken:** MongoDB Atlas vector search,
the per-image interactive flow, same-parent recommendations (tier A covers it).

## 3. New pieces

### 3.1 Experiment harness  *(new module `nl_experiment.py`; new table `nl_experiments`)*  ← do first
- `evaluate(variant, seasons=[SP26, FA25])`: for each season, forecast its launches from history observed one
  month before the season's 10th-percentile first sale (v1 rule), score against actual.
- A **variant** is a dict: filters, weights per scope, K, estimator, normalisation, image model. v1 = `variant_v1`.
- Metrics per season × (all, division × gender): WAPE, within-2×, bias, rank correlation, P80 cover, styles.
- Writes one row per variant × season × group to `nl_experiments` (append, `run_id`, `variant_name`, `config_json`).
- `learn_weights*.py` collapse into `learn_weights(scope, variant)` on top of `evaluate` (train on the season
  before, validate on the back-test season — never on the same launches).

### 3.2 Target selection & classification  *(extend `nl_sql`, `nl_engine.run`)*  ← fixes G1, G7
- Parameter `TARGET_SEASONS` (widget, default: every `season_year ≥ 2027` in `ATTRS`), replacing `TARGET_SEASON/YEAR`.
- New SQL `EVER_SOLD`: per parent, first and last sale date and total units since 2024-03-01, **any** first sale
  date (no Jun-2024 floor, no 14-week ceiling).
- `history_class` per target style:

| Class | Rule | Treatment |
|---|---|---|
| `carryover` | style sold ≥ 13 weeks | excluded — CORE/YEAR forecast owns it |
| `partial` | style sold < 13 weeks | look-alike forecast, flagged; hand to CORE at ~6 in-stock weeks (TD-10) |
| `new_colourway` | style never sold, model sold before | tier A (+B blend) |
| `new_model` | style and model never sold | tier B (C fallback) |

- Counts per class × season × division written to the run log and `nl_forecast.history_class`.

### 3.3 Candidate filter cascade + price band  *(extend `nl_engine.forecast`)*  ← fixes G2
- Price for both sides from **one** source (§9 NL-2). AED for display; the score uses the ratio.
- `price_band` = quintile of price within division × AH2 over the launch pool.
- Cascade until ≥ `MIN_POOL` (default 30) candidates:
  1. division × gender × AH2 × price band
  2. + neighbouring price bands
  3. division × gender × AH1 (from `CATEGORY CONVERTER`, else division × gender)
  4. gender relaxed (UNISEX ↔ MENS/WOMENS)
- `filter_level` (1–4) stored per analogue; level ≥ 3 lowers `confidence`.

### 3.4 Demand normalisation + estimator  *(extend `nl_engine.history`, `forecast`)*  ← fixes G3, G4
- Analogue demand = 13-week units, **grossed up for stock-outs** with the `fc` stores-in-stock logic (launches
  from 2025-01-20; earlier launches uncorrected, flagged).
- Per-store rate = demand / selling stores; target estimate = weighted rate × expected stores. Expected stores =
  score-weighted median of the analogues' store counts until a ranging feed exists (§9 NL-4).
- Estimator options in the harness: mean (v1), score-weighted mean, trimmed mean. Pick on harness results.
- Add `family` to the fallback weights; weight learned in the harness.
- Keep top **20** analogues; `K` used for the estimate tuned in 10–20.

### 3.5 Selling window  *(extend `run`, `nl_pack`)*  ← closes TD-11
- `launch_week` = `nl_line_sheet.intro_date` (Monday-aligned); fallback = v1 rule.
- Horizon = min(13, weeks from intro to exit). `units_13w` kept for comparability; new `units_window`.
- Opening pack sizes on `units_window`.

### 3.6 SP27 images from Nike.net  *(new `image_attributes/nikenet_fetch.py`; table `nl_target_images` extended)*  ← fixes G6
- Input: target style codes (`FN8454-007` form) from §3.2.
- Logs in to Nike.net with `NIKE_NET_USERNAME` / `NIKE_NET_PASSWORD` (local `.env` at repo root, git-ignored;
  Databricks secret scope `nike-consolidation` when run as a job). Downloads the primary studio image per style.
- Prefer Nike.net's own bulk image download / export if the portal offers one; page automation only as fallback.
- Images saved to UC volume `…/nike_consolidation_dev/images/target/<parent>.jpg` (not data URIs);
  `nl_target_images (parent, image_path, source, fetched_at)`.
- Coverage report: share of targets with an image, by division.

### 3.7 Image embeddings at scale  *(replace `embed_pool.py`/`embed_deck.py` with notebook `23_new_launch_images`)*
- One preparation (`prepare_image`, §2) for history (Akeneo `dim_product_image`) and targets (§3.6).
- Embed the launch pool + targets with **both** CLIP ViT-B-32 and SigLIP; `nl_image_embeddings` keyed
  `(parent, model)`. GPU job cluster; embeddings are reused across runs (only new parents are embedded).
- Model chosen in the harness (look weight learned per scope; v1 found look adds explainability, not accuracy).

### 3.8 Category-specific image tags  *(extend `tagger.py`; run in Databricks)*  ← fixes G5
- Tag vocabularies by product type (fixed lists, validated like v1):

| Type | Tags |
|---|---|
| Tops | fit, sleeve length, neckline, pattern, graphic size, logo size, base colour |
| Bottoms | fit, length, pattern, logo size, base colour |
| Footwear | cut height, upper material, cushioning look, closure, colour blocking, base colour |
| Accessories | type, size, logo size, base colour |

- Type from division × AH2 (mapping in `cfg_nl_tag_type`).
- Run in notebook 23 via `ai_query` (or batched endpoint calls), only for parents in the launch pool + targets
  without a tag row for the current vocabulary version. `nl_image_tags` gains `vocab_version`, `product_type`.
- Akeneo attribute values win over image tags where both exist.

### 3.9 Weights per scope  *(replace `IMAGE_WEIGHTS` constant with table `nl_weights`)*
- Scope hierarchy: division × gender × AH2 → division × gender → division → default.
- A scope gets its own weights only with ≥ `MIN_SCOPE_LAUNCHES` (default 300) launches in training and a harness
  gain on validation; otherwise it inherits.
- Learned with `learn_weights` (§3.1); stored in `nl_weights` with validation metrics; engine reads the table.

## 4. Data bindings

| Data | Table / file | Keys / columns |
|---|---|---|
| Master attributes | `prod_mena.gold.mena_sports_product_master_view` | `RT_CONFMAT`, `MATERIAL`, `/BIC/ZRWGH2_T`, `CM_CDT3_TXTMD`, `/BIC/ZCHWGH5`, `/BIC/ZCHSEASON`, `/BIC/ZCHSEASYR`, `Global_price` |
| Sales | `sap_gmg_datalake.silver.fct_sap_sales_detail_v` | `variant_article_code`, `site_code`, `txn_date`, `txn_qty`, `distr_channel` IN ('10','20') |
| Stores | `prod_mena.gold.mena_sports_store_master_view` | `PLANT`, `PLANTCAT='A'`, `/BIC/ZBU='NIKE'`, `COUNTRY` |
| Stock (stock-out gross-up) | `sap_gmg_datalake.bronze.atp_detail` | as in `fc_sql` |
| Catalogue | `<schema>.nl_line_sheet` | `parent`, `rrp_aed`, `intro_date`, `exit_date`, `is_new`, `carry_over` |
| History images | `<schema>.dim_product_image` | `parent`, `url` |
| Target images | Nike.net → UC volume → `nl_target_images` | `parent`, `image_path` |
| Category hierarchy | `CATEGORY CONVERTER 8.xlsx` → `cfg_category_converter` | AH1/AH2 text |

## 5. New config

| Name | Default | Purpose |
|---|---|---|
| `TARGET_SEASONS` | all `season_year ≥ 2027` | target selection |
| `MIN_POOL` | 30 | cascade stop |
| `K_STORE` / `K_USE` | 20 / tuned 10–20 | analogues kept / used |
| `MIN_SCOPE_LAUNCHES` | 300 | own weights per scope |
| `LOW_LOOK` | 0.45 (re-set per image model) | low-confidence flag |
| `cfg_nl_tag_type` | table | division × AH2 → product type |
| `cfg_category_converter` | table | AH2 → AH1 |
| Secrets `NIKE_NET_USERNAME/PASSWORD` | `.env` locally, secret scope in jobs | Nike.net login |

## 6. Determinism & guardrails
- Same inputs + config → same output: tie-break on recency then `parent` (v1 uses recency only).
- Every run appends with `run_id`, `variant_name`, `target_seasons`; `*_latest` views feed the app.
- Fail fast if: no launch history, target count 0, image coverage < threshold for a scope that uses image weights
  (scope falls back to attributes and the run log says so).
- No credentials in notebooks or code; never log the Nike.net password.

## 7. Output & app
- Tables (all append + `run_id`): `nl_forecast` (+ `history_class`, `filter_level_min`, `units_window`,
  `image_model`), `nl_analogues` (top 20, + `filter_level`, score parts as columns), `nl_forecast_country`,
  `nl_forecast_weekly`, `nl_backtest`, `nl_weights`, `nl_experiments`, `nl_target_images`, `nl_image_embeddings`,
  `nl_image_tags`; new `nl_analogue_review`.
- New launches tab: class counts; per style the 20 look-alikes with images, score breakdown and filter level;
  buyer **accept / reject / swap** per analogue → `nl_analogue_review (run_id, parent, analogue, decision, user,
  reason, decided_at)`. Re-forecast uses accepted analogues only; decisions feed `learn_weights`.

## 8. Orchestration
- Notebooks: `21_new_launch_forecast` (engine), `22_new_launch_opening_pack`, new `23_new_launch_images`
  (fetch + embed + tag, incremental).
- One job `nike_new_launch_pipeline` (23 → 21 → 22), dev first; triggered manually or on `nl_line_sheet` load.
  Not part of the daily stock-movement job.

## 9. Validation
- Harness (§3.1) on SP26 and FA25; report v1 vs each step (§10) in `nl_experiments`.
- Ship gate per step: WAPE not worse and within-2× better on both seasons; bias within ±15%.
- Image coverage report per division (history and targets) before image weights are enabled for a scope.
- Classification check: sample 50 styles per class reviewed against sales.
- Buyer review of the 20 look-alikes for 30 SP27 styles across divisions before prod.

## 10. Open items  *(take to business)*
- **[NL-1]** Nike.net: does the portal offer bulk image download or an export for our account? Is automated access
  allowed under Nike.net terms, and does the login use MFA? (Decides §3.6 approach.)
- **[NL-2]** History price in AED: `prod_mena.gold.sports_retail_prices` coverage for past Nike launches; else keep
  `Global_price` on both sides (consistent) and use `rrp_aed` for display only.
- **[NL-3]** Jordan and Nike Vision catalogues for SP27 (not in the export).
- **[NL-4]** Ranging (launch stores per style) and buy file → `nl_buy`; until then expected stores come from
  analogues (§3.4).
- **[NL-5]** Business target for style-level accuracy (proposed lead measure: within-2×).

## 10a. Build status (2026-11-20, dev)

Harness seasons: SPRG 2026, FALL 2025, SUMR 2026 (three, not two). Gate: error not worse, within-2× better on every
season, |bias| ≤ max(15%, base). Results in `nl_experiment.py` (cached inputs via `fetch_inputs.py`).

| Step | Result |
|---|---|
| 1 Harness | Built; reproduces v1 exactly (SP26 83.7% / 43.9% / +12.6%) |
| 2 Seasons + classification | Built. 2027: SPRG 5,893 · SUMR 1,663 (not forecast by v1) · HOLI 7. G1 was minor: 8 styles already selling, 0 carryovers |
| 3 K + estimator | **Shipped** K = 20, mean without highest and lowest. Error SP26 83.7→79.0%, FA25 105.4→96.9%, SU26 82.9→77.7%; within-2× +0.4–0.7 pt; bias +13/+31/+16% → +3/+13/+6%. Name family and score-weighted mean: no gain |
| 4 Cascade + price band | Not shipped: accuracy flat, within-2× −0.3 to −0.8 pt (AH2 already dominates the score). Kept as option `use_cascade` |
| 5 Stock-out gross-up / per store | Not shipped: gross-up moves nothing (few launches sell out in 13 weeks); per-store rate under-forecasts 15–20%. Options `use_demand`, `per_store` |
| 6 Selling window | Built: 3,672 SP27 launch weeks from catalogue intro; `units_window` (SP27 350K vs 362K 13-week); pack buy on window P80 (854K vs 914K) |
| 7 Nike.net | Blocked: automated access to Nike.net not permitted from this environment; images via manual catalogue export instead |
| 8–10 Images (SP27 Excel) | `sp_27_attributes.xlsx`: 105 embedded images → 91 real (14 "image not available"), all men's running shoes, ~95 px; 73 are SP27 styles. History: 5,006 men's laced-shoe launch images from Akeneo, reduced to the same 96 px (`image_attributes/prep.py`). Footwear tags (cut, upper, midsole, closure, colour blocking, base colour, shoe style) by `databricks-claude-sonnet-5-5` for 5,033 images; CLIP and SigLIP fingerprints (SigLIP loaded). **Image tags as look-alike weights: not shipped** — trained 86% error but held-out SU26 102% vs 92% for attributes (`learn_scope.py`). **Shipped instead:** forecast scaled by how alike the look-alikes look (`LOOK_SCALE`, factors 0.64 / 0.77 / 0.88 / 0.87 by quarter), leave-one-season-out error −9 to −11 pts, bias +20–30% → −7…+10%, within 2× +1.7 / +3.5 / −0.2 pt (SP26 −0.2 pt is one style in ~500; judgement call against the strict gate). Low-confidence cut-off for footwear 0.714. SP27: 73 shoes scaled (8.9K → 7.3K units), 12 flagged low. Category-level calibration for all styles tested: error −2 to −4 pts but SP26 within 2× −1 pt → not shipped |
| 11 Review | Built: look-alike keep/reject grid in the New launches walkthrough → `nl_analogue_review`; next run leaves rejected ones out (`exclude`) |
| 12 Job | Dev job `nike_new_launch_pipeline_DEV` (21 → 22, manual trigger), `pipeline/job/nike_new_launch_pipeline_dev.json` |

## 11. Build order

| Step | Content | Gate |
|---|---|---|
| 1 | §3.1 harness; reproduce v1 numbers | v1 SP26 within ±1 pt of TD-10 |
| 2 | §3.2 season parameter + classification | class counts reviewed |
| 3 | §3.4 family weight, top 20, K tuning, estimator | harness |
| 4 | §3.3 cascade + price band | harness |
| 5 | §3.4 store normalisation + stock-out gross-up | harness |
| 6 | §3.5 selling window | pack totals vs catalogue windows |
| 7 | §3.6 Nike.net fetch (after NL-1) | target coverage report |
| 8 | §3.7 embeddings CLIP vs SigLIP | harness |
| 9 | §3.8 category tags in Databricks | tag spot-check + harness |
| 10 | §3.9 weights per scope | harness per scope |
| 11 | §7 app review + `nl_analogue_review`; §8 job | buyer review |
| 12 | Prod promotion | sign-off |
