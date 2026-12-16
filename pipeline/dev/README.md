# Dev schema for the dev app

Prod and the dev app used to share `sports_analytics_test.nike_consolidation`. The dev app now reads its own copy,
`nike_consolidation_dev`, so store-list and scope experiments never reach the scheduled prod run.

| Step | How |
|---|---|
| Copy prod tables | `python clone_dev_schema.py --stores baseline` (shallow clones; store list = all 71 baseline stores) |
| Engine notebooks | copies in `/Users/chidambaram.s@gmg.com/nike-consolidation-pipeline-dev` with `SCHEMA = "nike_consolidation_dev"` |
| Run the engine | `python run_dev_engine.py` (one-time submit of the prod DAG) |
| Dev-only config | `cfg_replen_params.CATEGORY_SCOPE = FOOTWEAR,APPAREL,ACCESSORIES,EQUIPMENT` (prod: FOOTWEAR,APPAREL) |
| Deploy the dev app | copy `build/app` to the dev workspace folder, replace `app.yaml` with `app.dev.yaml`, `databricks apps deploy` |

Workbench tables (`wb_decisions`, `wb_sap_sends`) exist in both schemas; the dev app writes only the dev ones.

## Nike SP27 catalogue (dev)
`load_sp27_catalogue.py` loads `nike_full_export_sp27.xlsx` (10,162 articles: AED retail, intro / first delivery / exit
dates, collection, category, composition, sizes; no images) into `nl_line_sheet_export`. `nl_line_sheet` is then rebuilt as
the export FULL OUTER JOIN the earlier Men's Running line sheet (`nl_line_sheet_v1`, 105 articles with images), keeping
v1's images / franchise / benefit and the export's price and dates. The app reads `nl_line_sheet` for launch dates and
prices (opening packs, executive view); articles not in it land at season start (Spring Jan, Summer Apr, Fall Jul, Holiday Oct).

## Scheduled dev run
Job `nike_stock_movement_pipeline_DEV (07:15 GST daily)` (id 209452681291751): same DAG as prod, notebooks from
`nike-consolidation-pipeline-dev`, every day 07:15 Asia/Dubai since 16 Dec (was 11:00; source tables finish loading before 06:00; prod runs 10:30). Business export from the dev app after it.
Dev app start/stop: `nike-app-dev-autostart (07:00 GST Mon-Fri)` (361640960001508) and `nike-app-dev-autostop (19:00 GST Mon-Fri)`
(520419458193204), notebooks `nike-app-control/nike-app-dev-start|stop`. The top caption shows "Data refreshed" = latest run_stats.computed_at.

## Week 1 of the 8 Dec business inputs (2026-12-12)
- `load_week1.py` loads `cfg_store_tier`, rebuilds `cfg_store_grade` from the tier file (backup `cfg_store_grade_bak_20261212`),
  `cfg_store_capacity` (+ `_detail`) and `cfg_business_rules` (P-24..P-30).
- New dev-only step `01b_business_inputs` (task `business_inputs`, after `effective_stock`, in the scheduled dev job and
  `run_dev_engine.py`): `style_sell_through` (from the weekly sell-through email's `Store_level_Sell_Through_v1`),
  `article_age`, `store_capacity_util`. Measures only; no rule uses them yet.
- Egypt: `cfg_country_dc` / `cfg_replen_dc` gain EG -> 8D01 (own pool, no hub) in notebook 01.
- Arrival date for slow/zero sellers: store GRN -> DC GRN (DCs serving the country) -> first day of the current season.

## Article life-cycle scorecard (dev, 16 Dec)
`plc_build.py` builds `plc_article_country`, `plc_article_store` and `plc_article_decision`, which the dev app's **Sell-through**
page reads (`build/app/plc_view.py`). It only reads the engine's tables and history; it never writes to them. Sell-through is
read from the sell-through pipeline (`bu_region_level_sell_through_v1`, received sell-through, BU `NIKE_RTL`), with the
store-level table as a labelled fallback where the country reading is missing, under 5 units or above 100%.
Scheduled since 16 Dec: job `nike_article_scorecard_DEV (07:45 GST daily)` (id 956538394917873) runs the notebook
`nike-consolidation-pipeline-dev/20_plc_scorecard` after the dev engine run (about 2 minutes). It writes only the three `plc_` tables.
If the engine job time changes, move this job to about 30 minutes after it. Manual run: `python pipeline/dev/plc_build.py all`.
Assumptions: life starts at the season start (or first receipt in the country if later); missing life = 3 months, target 75%;
a store new to an article sells at half the pace of stores that carry it (`EXPAND_HAIRCUT`).

### Dev app manifest (16 Dec)
The dev app's manifest is `build/deploy/app.dev.yaml` (it carries the dark theme). `pipeline/dev/app.dev.yaml` is now a copy of it.
Deploying with a manifest that lacks the `STREAMLIT_THEME_*` lines leaves dark text on the dark workbench and makes the pages unreadable.
