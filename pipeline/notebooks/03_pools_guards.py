# Databricks notebook source
# MAGIC %md
# MAGIC # 03 · Donor / Receiver Pools + Guards — Nike Consolidation POC
# MAGIC
# MAGIC Spec Steps 4, 5, 5a; C4/C7/C8. **Donor pool**: DEAD/SLOW_MOVING with `effective_stock > ROS*PROTECT`.
# MAGIC **Receiver pool**: HEALTHY, `cover_days < TARGET`, not APO-blocked. **APO guard (C4)**: per store, any
# MAGIC child APO (`atp_detail.apo_recieving_site <> '#'`) blocks the whole parent as receiver. Country carried
# MAGIC on every row; intra-country (C7) enforced at matching (04). BU eligibility (C8) via `cfg_bu_eligibility`.
# MAGIC Multi-country aware (`COUNTRY='ALL'` ⇒ no country filter). Reads frozen `run_config`.

# COMMAND ----------
CATALOG = "sports_analytics_test"; SCHEMA = "nike_consolidation_dev"; FQ = f"{CATALOG}.{SCHEMA}"
cfg = {r["param_name"]: r["param_value"] for r in spark.table(f"{FQ}.run_config").collect()}
COUNTRY = cfg["COUNTRY"]; AS_OF = cfg["AS_OF_DATE"]
# grade rank (active store list): BEACON/JORDAN=0, A+=1, A=2, B=3, C=4, NVS=5, else 6. "A+ class" = rank<=1.
def GRK(c):
    return (f"(CASE {c} WHEN 'BEACON' THEN 0 WHEN 'JORDAN' THEN 0 WHEN 'A+' THEN 1 "
            f"WHEN 'A' THEN 2 WHEN 'B' THEN 3 WHEN 'C' THEN 4 WHEN 'NVS' THEN 5 ELSE 6 END)")
PROTECT = int(cfg["PROTECT_COVER_DAYS"]); TARGET = int(cfg["TARGET_COVER_DAYS"])
ATP_AS_OF = cfg.get("ATP_AS_OF") or AS_OF   # inventory anchor (D) — APO is an inventory-snapshot flag
RUN_ID = cfg.get("RUN_ID", "")
MOVEBACK_DAYS = int(cfg.get("MOVEBACK_BLOCK_DAYS") or 30)   # no move-back window (business 2026-10-07)
# APO memory (validation 2026-11-25, point 1): an APO flag lives only on stock still in the store, so once the
# pull-out executes the flag vanishes and the store looked clean. Remember any flag seen in the last N days.
APO_MEMORY_DAYS = int(cfg.get("APO_MEMORY_DAYS") or 90)
# IN-PROCESS interim (validation 2026-11-25, point 9): an STO the store has already been sent is invisible until goods
# issue, so the engine re-recommends it. Until the open-STO feed lands (TD-8), skip any store × article recommended
# INTO that store (IBT or DC) in a run of the previous N days, or sent to SAP from the app in that window. 0 = off.
INPROCESS_DAYS = int(cfg.get("INPROCESS_SKIP_DAYS") or 2)
# Source of "in process": ACTIONED (default) = lines an allocator approved / changed / added in the app or sent to SAP;
# ALL_RECOMMENDED = every line the engine recommended (dev run 2026-11-26: blocks ~28K store × SKUs and hides every line
# nobody executed for N days — too blunt while execution happens outside the app).
INPROCESS_SOURCE = (cfg.get("INPROCESS_SOURCE") or "ACTIONED").strip().upper()
_cc = ", ".join("'" + c.strip() + "'" for c in COUNTRY.split(",") if c.strip())   # COUNTRY may be a list
atp_country = "" if COUNTRY == "ALL" else f"AND a.country_code IN ({_cc})"
# Current-season ordinal for the freshness gate; recompute from AS_OF if a partial rerun left it unset.
if (cfg.get("CURRENT_SEASON_ORDINAL") or "").strip():
    CUR_ORDINAL = int(cfg["CURRENT_SEASON_ORDINAL"]); CUR_LABEL = cfg.get("CURRENT_SEASON_LABEL", "")
else:
    from datetime import date
    _d = date.fromisoformat(AS_OF); _i = (_d.month - 1) // 3
    CUR_ORDINAL = _d.year * 4 + _i; CUR_LABEL = ["SPRG","SUMR","FALL","HOLI"][_i] + f" {_d.year}"
print(f"COUNTRY={COUNTRY} AS_OF={AS_OF} PROTECT={PROTECT} TARGET={TARGET} CURRENT_SEASON={CUR_LABEL}(ord {CUR_ORDINAL})")
# BUSINESS RULES of 8 Dec (dev, week 2 — 2026-12-12). Off unless cfg_business_rules exists and BUSINESS_RULES_ON = Y.
#   R-18 capacity: receivers in a store x division above CAPACITY_HARD_PCT get nothing; above CAPACITY_SOFT_PCT only
#        styles the store already holds (no new styles). From 01b `store_capacity_util`.
#   R-20 DC or region: a store may receive a size store-to-store unless the DC serving it holds MORE than
#        DC_SENDS_ABOVE_UNITS of it (replaces the old DC-first rule R-06).
BR = ({r["param_name"]: r["param_value"] for r in spark.table(f"{FQ}.cfg_business_rules").collect()}
      if spark.catalog.tableExists(f"{FQ}.cfg_business_rules") else {})
RULES_ON = (BR.get("BUSINESS_RULES_ON", "N").strip().upper() == "Y")
DC_SENDS = int(BR.get("DC_SENDS_ABOVE_UNITS", "50"))
# DC guard for store-to-store receivers: new rule (R-20) or the old DC-first rule (R-06)
DC_GUARD_RECV = (f"COALESCE(ws.wh_atp, 0) <= {DC_SENDS}" if RULES_ON
                 else "(COALESCE(ws.wh_atp, 0) = 0 OR (u.country <> 'AE' AND u.cover_days >= 28))")
print(f"BUSINESS_RULES_ON={RULES_ON} DC_SENDS_ABOVE={DC_SENDS}")

# COMMAND ----------
# APO block set (store × parent) — C4. Any APO flag in the ATP snapshots of the last APO_MEMORY_DAYS days
# (not just the latest snapshot, which loses the flag once the pull-out has left the store).
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.apo_block AS
SELECT a.country_code AS country, a.site_code AS store_id, a.generic_article, MAX(a.c_file_date) AS last_apo_seen
FROM sap_gmg_datalake.bronze.atp_detail a
WHERE a.storage_location = 'SL01' AND a.apo_recieving_site <> '#' {atp_country}
  AND ((a.c_file_date > date_sub(DATE'{ATP_AS_OF}', {APO_MEMORY_DAYS}) AND a.c_file_date <= DATE'{ATP_AS_OF}')
       OR a.c_file_date = (SELECT MAX(c_file_date) FROM sap_gmg_datalake.bronze.atp_detail
                           WHERE c_file_date <= DATE'{ATP_AS_OF}'))   -- always at least the latest snapshot
GROUP BY a.country_code, a.site_code, a.generic_article
""")

# COMMAND ----------
# NO MOVE-BACK block (business 2026-10-07, point 1): if an article was recommended OUT of a store (as donor) in
# any run of the last MOVEBACK_DAYS days, never send that article back INTO the same store — neither by store
# consolidation (receiver pool, 05 display branch) nor by DC replenishment (11) nor full-size top-up (08).
# Source = our own recommendations_history (APO in atp_detail carries no date, so it can't express "30 days").
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.moveback_block AS
SELECT donor_store AS store_id, article AS article_code, MAX(parent_article) AS generic_article,
       MAX(as_of_date) AS last_moved_out, COUNT(DISTINCT run_id) AS runs
FROM {FQ}.recommendations_history
WHERE as_of_date > date_sub(DATE'{AS_OF}', {MOVEBACK_DAYS}) AND as_of_date < DATE'{AS_OF}'   -- earlier days only:
  AND run_id <> '{RUN_ID}'                     -- a same-day rerun must not treat the first run's lines as executed
GROUP BY donor_store, article
""")

# COMMAND ----------
# IN-PROCESS block (point 9 interim) — store × article approved / sent INTO the store from the app in the previous
# INPROCESS_DAYS days (or, with INPROCESS_SOURCE=ALL_RECOMMENDED, recommended in a run of an earlier day). Applied to every receiver path: receiver pool (here), 05 consolidation, 08 top-up /
# size fill, 11 DC replen. Archived per run so the skipped lines stay visible (07).
def _hist(t):
    return spark.catalog.tableExists(f"{FQ}.{t}")
_win = f"as_of_date >= date_sub(DATE'{AS_OF}', {INPROCESS_DAYS}) AND as_of_date < DATE'{AS_OF}' AND recommended_qty >= 1"
_src = []
if INPROCESS_DAYS > 0 and _hist("wb_decisions"):
    _src.append(f"""SELECT CAST(to_site AS STRING) AS store_id, article AS article_code, parent_article AS generic_article,
                   CONCAT('APPROVED_', movement_type) AS src, CAST(decided_at AS DATE) AS rec_date, run_id, qty FROM {FQ}.wb_decisions
                   WHERE status IN ('APPROVED', 'CHANGED', 'ADDED') AND qty >= 1 AND movement_type <> 'RETURN_TO_DC'
                     AND CAST(decided_at AS DATE) >= date_sub(DATE'{AS_OF}', {INPROCESS_DAYS})""")
if INPROCESS_DAYS > 0 and INPROCESS_SOURCE == "ALL_RECOMMENDED" and _hist("recommendations_history"):
    _src.append(f"""SELECT CAST(receiver_store AS STRING) AS store_id, article AS article_code, parent_article AS generic_article,
                   'IBT' AS src, as_of_date AS rec_date, run_id, recommended_qty AS qty
                   FROM {FQ}.recommendations_history WHERE {_win}""")
if INPROCESS_DAYS > 0 and INPROCESS_SOURCE == "ALL_RECOMMENDED" and _hist("replen_recommendations_history"):
    _src.append(f"""SELECT CAST(receiver_store AS STRING), article, parent_article, 'DC', as_of_date, run_id, recommended_qty
                   FROM {FQ}.replen_recommendations_history WHERE {_win}""")
if INPROCESS_DAYS > 0 and _hist("wb_sap_sends"):
    _src.append(f"""SELECT CAST(to_site AS STRING) AS store_id, article AS article_code, parent_article AS generic_article,
                   CONCAT('SAP_', movement_type) AS src, CAST(sent_at AS DATE) AS rec_date, run_id, qty FROM {FQ}.wb_sap_sends
                   WHERE CAST(sent_at AS DATE) >= date_sub(DATE'{AS_OF}', {INPROCESS_DAYS}) AND qty >= 1""")
_rec = " UNION ALL ".join(_src) if _src else (
    "SELECT CAST(NULL AS STRING) store_id, CAST(NULL AS STRING) article_code, CAST(NULL AS STRING) generic_article, "
    "CAST(NULL AS STRING) src, CAST(NULL AS DATE) rec_date, CAST(NULL AS STRING) run_id, CAST(NULL AS DOUBLE) qty WHERE 1 = 0")
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.inprocess_block AS
WITH rec AS ({_rec}),
last AS (   -- the most recent recommendation per store × article (its qty / source are what the allocator saw)
  SELECT store_id, article_code, generic_article, src, rec_date, qty,
         ROW_NUMBER() OVER (PARTITION BY store_id, article_code ORDER BY rec_date DESC, qty DESC) AS rn
  FROM rec)
SELECT store_id, article_code, MAX(generic_article) AS generic_article, MAX(rec_date) AS last_recommended,
       MAX(CASE WHEN rn = 1 THEN src END) AS last_source, CAST(MAX(CASE WHEN rn = 1 THEN qty END) AS INT) AS last_qty,
       COUNT(*) AS times_recommended
FROM last GROUP BY store_id, article_code
""")

# COMMAND ----------
# Article -> size-curve key lookup (shared by 04 receiver-completion boost, 05 reshape, 08 guard, 10-11 replen).
# ONE definition table `cfg_size_curve` holds ALL genders (business 2026-10-28: combined upload).
# ADULT (MENS/WOMENS/UNISEX): AH2 = CM_CDT3_TXTMD for footwear / constant 'APPAREL' for apparel, one ladder per
# (division, ah2, gender). KIDS: ah2 = the product-master SUB-CATEGORY (CM_CDT3_TXTMD, e.g. HOODIES, SANDALS)
# for apparel AND footwear, and each kids size belongs to an AGE BAND (id1) via `cfg_kids_size_band`
# (size -> id1, e.g. 2T->l, 1C->CRIB/T). A kids LADDER = (division, sub-category, id1) with one threshold.
# A size can sit in several bands (1C-4C = CRIB and T), so each kids PARENT is assigned its band by best
# Jaccard fit of its size footprint vs each ladder's key sizes; every article inherits that ladder's
# threshold + key sizes. Sizes/sub-categories not in the definition -> group_defined=0 => NO_SIZE_DEF fallback.
# Merge point = this one table, so 04/05/06/08/10-11 need no change.
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.art_size_key AS
WITH art AS (
  SELECT p.MATERIAL AS article_code, TRIM(p.`/BIC/ZRWGH2_T`) AS division,
         CASE WHEN TRIM(p.`/BIC/ZRWGH2_T`) = 'APPAREL' THEN 'APPAREL' ELSE TRIM(p.CM_CDT3_TXTMD) END AS ah2,
         TRIM(p.`/BIC/ZCHWGH5`) AS gender, TRIM(p.RT_SIZE) AS size
  FROM prod_mena.gold.mena_sports_product_master_view p WHERE p.MATL_CAT = '02'
),
grp AS (SELECT UPPER(division) d, UPPER(ah2_description) a, UPPER(gender) g, MAX(threshold) threshold
        FROM {FQ}.cfg_size_curve WHERE UPPER(gender) <> 'KIDS' GROUP BY 1,2,3),
sz  AS (SELECT DISTINCT UPPER(division) d, UPPER(ah2_description) a, UPPER(gender) g, TRIM(size) s
        FROM {FQ}.cfg_size_curve WHERE UPPER(gender) <> 'KIDS'),
adult AS (   -- unchanged adult logic; kids excluded (handled by the kids branch below)
  SELECT art.article_code, grp.threshold,
         CASE WHEN grp.threshold IS NOT NULL THEN 1 ELSE 0 END AS group_defined,
         CASE WHEN sz.s IS NOT NULL THEN 1 ELSE 0 END AS is_key_size
  FROM art
  LEFT JOIN grp ON grp.d = UPPER(art.division) AND grp.a = UPPER(art.ah2) AND grp.g = UPPER(art.gender)
  LEFT JOIN sz  ON sz.d = UPPER(art.division) AND sz.a = UPPER(art.ah2) AND sz.g = UPPER(art.gender) AND sz.s = art.size
  WHERE UPPER(art.gender) <> 'KIDS'
),
-- ===== KIDS module: gender = KIDS; ladder = (division, sub-category, age band id1) =====
kart AS (   -- kids articles + parent + sub-category (CM_CDT3_TXTMD, apparel and footwear alike)
  SELECT p.MATERIAL AS article_code, p.RT_CONFMAT AS parent, UPPER(TRIM(p.`/BIC/ZRWGH2_T`)) AS d,
         UPPER(TRIM(p.CM_CDT3_TXTMD)) AS a,
         UPPER(TRIM(CASE WHEN TRIM(p.RT_SIZE) = '-' THEN '0.5' ELSE TRIM(p.RT_SIZE) END)) AS size
  FROM prod_mena.gold.mena_sports_product_master_view p
  WHERE p.MATL_CAT = '02' AND UPPER(TRIM(p.`/BIC/ZCHWGH5`)) = 'KIDS'
),
kc   AS (   -- kids key sizes per ladder: definition rows (gender KIDS) x size->age-band mapping
  SELECT DISTINCT UPPER(TRIM(sc.division)) d, UPPER(TRIM(sc.ah2_description)) a, b.id1 g,
         UPPER(TRIM(sc.size)) s, CAST(sc.threshold AS INT) threshold
  FROM {FQ}.cfg_size_curve sc
  JOIN (SELECT DISTINCT UPPER(TRIM(size)) s, UPPER(TRIM(id1)) id1 FROM {FQ}.cfg_kids_size_band) b
    ON b.s = UPPER(TRIM(sc.size))
  WHERE UPPER(sc.gender) = 'KIDS'
),
kgrp AS (SELECT d, a, g, MAX(threshold) threshold, COUNT(DISTINCT s) grp_n FROM kc GROUP BY d, a, g),
kfoot AS (   -- parent size footprint, restricted to sizes defined in SOME grouping of that (div, id2)
  SELECT DISTINCT ka.parent, ka.d, ka.a, ka.size AS s
  FROM kart ka JOIN (SELECT DISTINCT d, a, s FROM kc) ks ON ks.d = ka.d AND ks.a = ka.a AND ks.s = ka.size
),
kpar AS (SELECT parent, d, a, COUNT(DISTINCT s) par_n FROM kfoot GROUP BY parent, d, a),
kscore AS (   -- |footprint ∩ grouping| per (parent, grouping)
  SELECT f.parent, kgrp.d, kgrp.a, kgrp.g, kgrp.threshold, kgrp.grp_n,
         COUNT(DISTINCT CASE WHEN kc2.s IS NOT NULL THEN f.s END) AS inter
  FROM kfoot f
  JOIN kgrp ON kgrp.d = f.d AND kgrp.a = f.a
  LEFT JOIN kc kc2 ON kc2.d = kgrp.d AND kc2.a = kgrp.a AND kc2.g = kgrp.g AND kc2.s = f.s
  GROUP BY f.parent, kgrp.d, kgrp.a, kgrp.g, kgrp.threshold, kgrp.grp_n
),
kbest AS (   -- best-fit grouping per parent = max Jaccard; deterministic tiebreak by grouping name
  SELECT s.parent, s.g AS grouping, s.threshold
  FROM kscore s JOIN kpar p ON p.parent = s.parent AND p.d = s.d AND p.a = s.a
  WHERE s.inter > 0
  QUALIFY ROW_NUMBER() OVER (PARTITION BY s.parent
            ORDER BY (s.inter * 1.0) / NULLIF(s.grp_n + p.par_n - s.inter, 0) DESC, s.g ASC) = 1
),
kids AS (
  SELECT ka.article_code, kb.threshold,
         CASE WHEN kb.grouping IS NOT NULL THEN 1 ELSE 0 END AS group_defined,
         CASE WHEN kk.s IS NOT NULL THEN 1 ELSE 0 END AS is_key_size
  FROM kart ka
  LEFT JOIN kbest kb ON kb.parent = ka.parent
  LEFT JOIN kc kk ON kk.d = ka.d AND kk.a = ka.a AND kk.g = kb.grouping AND kk.s = ka.size
)
SELECT article_code, threshold, group_defined, is_key_size FROM adult
UNION ALL
SELECT article_code, threshold, group_defined, is_key_size FROM kids
""")

# COMMAND ----------
# Article -> season identity (C10 freshness). season = RF_SEASON + RT_SEAYR (product master).
# Carry-forward codes (FACF/SPCF/SUCF/HOCF) count as their base season for the freshness ordinal; the label keeps
# the raw SAP code (HOCF 2026). CORE/YEAR (and any
# unmapped/blank season, or non-numeric year) => always_allowed=1 (season-agnostic, never blocked).
# ordinal = year*4 + {SPRG:0,SUMR:1,FALL:2,HOLI:3}; consecutive seasons differ by 1.
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.art_season AS
WITH s AS (
  SELECT p.MATERIAL AS article_code, UPPER(TRIM(p.RF_SEASON)) AS season_raw, TRIM(p.RT_SEAYR) AS season_yr_raw,
         CASE UPPER(TRIM(p.RF_SEASON))
           WHEN 'SPRG' THEN 0 WHEN 'SPCF' THEN 0
           WHEN 'SUMR' THEN 1 WHEN 'SUCF' THEN 1
           WHEN 'FALL' THEN 2 WHEN 'FACF' THEN 2
           WHEN 'HOLI' THEN 3 WHEN 'HOCF' THEN 3 ELSE NULL END AS season_idx
  FROM prod_mena.gold.mena_sports_product_master_view p WHERE p.MATL_CAT = '02'
),
d AS (
  SELECT article_code,
         MAX(CASE WHEN season_yr_raw RLIKE '^[0-9]{{4}}$' THEN CAST(season_yr_raw AS INT) END) AS season_year,
         MAX(season_idx) AS season_idx,
         MAX(season_raw) AS season_raw
  FROM s GROUP BY article_code
)
SELECT article_code,
       CASE WHEN season_idx IS NOT NULL AND season_year IS NOT NULL THEN season_year * 4 + season_idx END AS season_ordinal,
       CASE WHEN season_idx IS NULL OR season_year IS NULL OR season_raw IN ('CORE','YEAR') THEN 1 ELSE 0 END AS always_allowed,
       CASE WHEN season_idx IS NULL OR season_year IS NULL THEN COALESCE(season_raw,'UNKNOWN')
            ELSE CONCAT(season_raw, ' ', season_year) END AS season_label   -- raw SAP code, e.g. HOCF 2026 (2026-12-07)
FROM d
""")

# COMMAND ----------
# Donor pool (Step 4). parent_ros = the store's sales speed on the whole style (all sizes, incl. sizes now out of
# stock, from sales_demand) — used by 04 to rank donors slowest-first (validation points 6/8).
# CORE-SIZE PROTECTION (validation point 3): a donor that still sells the style (parent_ros > 0) never gives away
# its LAST unit of a key size. A donor whose style is dead (parent_ros = 0) may still be emptied entirely
# (whole-run consolidation is the intended outcome there). Rows capped to 0 stay in the pool (06 partition).
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.donor_pool AS
WITH pr AS (SELECT store_id, generic_article, SUM(ros) AS parent_ros
            FROM {FQ}.sales_demand WHERE generic_article IS NOT NULL GROUP BY store_id, generic_article)
SELECT sc.country, sc.store_id, sc.store_name, sc.bu, sc.store_grade, sc.generic_article, sc.article_code, sc.product_size,
       sc.atp_qty, sc.intransit_qty, sc.effective_stock, sc.unit_cost_aed,
       sc.units_sold, sc.net_sales, sc.net_sales_per_unit, sc.ros, sc.cover_days, sc.classification, sc.as_of_date,
       CASE WHEN COALESCE(ak.is_key_size, 0) = 1 AND COALESCE(ak.group_defined, 0) = 1 AND COALESCE(pr.parent_ros, 0) > 0
            THEN GREATEST(LEAST(sc.effective_stock - sc.ros * {PROTECT}, sc.effective_stock - 1), 0)
            ELSE sc.effective_stock - sc.ros * {PROTECT} END AS donor_can_give,
       COALESCE(pr.parent_ros, 0) AS parent_ros
FROM {FQ}.stock_classified sc
LEFT JOIN pr ON pr.store_id = sc.store_id AND pr.generic_article = sc.generic_article
LEFT JOIN {FQ}.art_size_key ak ON ak.article_code = sc.article_code
WHERE sc.classification IN ('DEAD', 'SLOW_MOVING') AND sc.effective_stock > sc.ros * {PROTECT}
""")

# COMMAND ----------
# A+ SIZE-CURVE COMPLETION demand (point 3, 2026-07-28) — flagship display, no ROS required. For A+ grade
# doors, CURRENT SEASON only, complete the size ladder of parents the store ALREADY carries: for each KEY
# size the store is MISSING (no ATP row) that is NOT in the country DC, create 1 unit of demand (display goal
# = one of each on the wall), sourced from dead/slow donors. Skip if the size is already inbound (in-transit).
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.aplus_missing_sizes AS
WITH aplus AS (   -- A+ class doors (incl BEACON/JORDAN, grade_rank<=1) + parents they already carry (>=1 size)
                 -- that the door SELLS: style sold at the store in the ROS window (business validation 2026-11-30 —
                 -- "MOE sold 0 / still IBT": display completion for a style the A+ door does not sell is not wanted)
  SELECT DISTINCT e.store_id, e.country, e.store_name, e.bu, e.store_grade, e.generic_article
  FROM {FQ}.effective_stock e
  JOIN (SELECT store_id, generic_article FROM {FQ}.sales_demand WHERE generic_article IS NOT NULL
        GROUP BY store_id, generic_article HAVING SUM(units_sold) > 0) sold
    ON sold.store_id = e.store_id AND sold.generic_article = e.generic_article
  WHERE {GRK('e.store_grade')} <= 1 AND e.effective_stock > 0
),
parent_key_arts AS (   -- current-season KEY-size article_codes per parent that EXIST in the network (fillable)
  SELECT DISTINCT e.generic_article, e.article_code, e.product_size
  FROM {FQ}.effective_stock e
  JOIN {FQ}.art_size_key ak ON ak.article_code = e.article_code
  JOIN {FQ}.art_season   s  ON s.article_code = e.article_code
  WHERE ak.is_key_size = 1 AND ak.group_defined = 1 AND s.season_ordinal = {CUR_ORDINAL}
)
SELECT ap.country, ap.store_id, ap.store_name, ap.bu, ap.store_grade,
       pk.generic_article, pk.article_code, pk.product_size
FROM aplus ap
JOIN parent_key_arts pk ON pk.generic_article = ap.generic_article
LEFT JOIN {FQ}.effective_stock es ON es.store_id = ap.store_id AND es.article_code = pk.article_code
LEFT JOIN {FQ}.warehouse_stock ws ON ws.country = ap.country AND ws.article_code = pk.article_code
LEFT JOIN {FQ}.store_intransit it ON it.store_id = ap.store_id AND it.article_code = pk.article_code
WHERE es.article_code IS NULL              -- key size MISSING at the A+ store
  AND COALESCE(ws.wh_atp, 0) <= {DC_SENDS if RULES_ON else 0}   -- not in the country DC (R-20: DC holds <= 50)
  AND COALESCE(it.intransit_qty, 0) = 0    -- nothing already inbound
""")

# COMMAND ----------
# R-18 CAPACITY (business 8 Dec): store x style pairs that may NOT receive (store-to-store here; DC in 10). Hard band ->
# every style of that division; soft band -> only styles the store does not hold (on hand or in transit). Styles in
# scope = any style in the network stock or sold in the window. Empty when the rules are off.
if RULES_ON:
    spark.sql(f"""
    CREATE OR REPLACE TABLE {FQ}.capacity_recv_block AS
    WITH sty AS (SELECT DISTINCT generic_article FROM {FQ}.effective_stock
                 UNION SELECT DISTINCT generic_article FROM {FQ}.sales_demand WHERE generic_article IS NOT NULL),
    div AS (SELECT p.RT_CONFMAT AS generic_article,
                   CASE WHEN UPPER(TRIM(MAX(p.`/BIC/ZRWGH2_T`))) = 'EQUIPMENT' THEN 'ACCESSORIES'
                        ELSE UPPER(TRIM(MAX(p.`/BIC/ZRWGH2_T`))) END AS division
            FROM prod_mena.gold.mena_sports_product_master_view p JOIN sty ON sty.generic_article = p.RT_CONFMAT
            WHERE p.MATL_CAT = '02' GROUP BY p.RT_CONFMAT),
    held AS (SELECT store_id, generic_article FROM {FQ}.effective_stock WHERE effective_stock > 0
             UNION SELECT it.store_id, p.RT_CONFMAT FROM {FQ}.store_intransit it
             JOIN prod_mena.gold.mena_sports_product_master_view p ON p.MATERIAL = it.article_code WHERE it.intransit_qty > 0),
    cap AS (SELECT store_id, division, capacity_band, util_pct FROM {FQ}.store_capacity_util
            WHERE capacity_band IN ('OVER_SOFT', 'OVER_HARD'))
    SELECT cap.store_id, d.generic_article, cap.division, cap.capacity_band, cap.util_pct,
           CASE WHEN cap.capacity_band = 'OVER_HARD' THEN 'Store over capacity (division above hard limit)'
                ELSE 'Store near capacity: no new styles' END AS block_reason
    FROM cap JOIN div d ON d.division = cap.division
    LEFT JOIN held h ON h.store_id = cap.store_id AND h.generic_article = d.generic_article
    WHERE cap.capacity_band = 'OVER_HARD' OR h.store_id IS NULL
    """)
else:
    spark.sql(f"""CREATE OR REPLACE TABLE {FQ}.capacity_recv_block (store_id STRING, generic_article STRING,
                  division STRING, capacity_band STRING, util_pct DOUBLE, block_reason STRING)""")

# COMMAND ----------
# Receiver pool (Step 5 + APO guard 5a + season-freshness gate C10) — a UNION of THREE demand universes:
#   • OOS_SELLING (demand_priority 0) — sells it (ros>0) but STOCKED OUT (no ATP row); point 1. From `sales_demand`.
#   • IN_STOCK  (demand_priority 1) — classic receivers: HEALTHY, ATP>0, under target cover.
#   • APLUS_CURVE (demand_priority 2) — A+ flagship current-season size-curve completion (no ROS); point 3.
# All branches carry (point 4) INTRANSIT-aware need/cover — receiver_can_take = ros*TARGET-(ATP+intransit),
# gate on (ATP+intransit)/ros < TARGET — and (point 2, D-guard=ALL receivers) the WAREHOUSE GUARD: drop any
# receiver whose size the country DC still holds (`warehouse_stock`) — replenishment DC->store fulfils it,
# this engine is consolidation only. `receiver_in_warehouse` kept for audit (always 'N' after the guard).
# Season-freshness (C10) + APO guard apply to all branches. DONORS are unaffected (they give ATP only).
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.receiver_pool AS
WITH in_stock AS (
  SELECT r.country, r.store_id, r.store_name, r.bu, r.store_grade, r.generic_article, r.article_code, r.product_size,
         r.atp_qty, r.intransit_qty, r.effective_stock, r.unit_cost_aed,
         r.units_sold, r.net_sales, r.net_sales_per_unit, r.ros, r.cover_days, r.classification,
         (r.ros * {TARGET} - (r.effective_stock + r.intransit_qty)) AS receiver_can_take,
         (r.effective_stock + r.intransit_qty) / r.ros AS receiver_cover_incl_intransit,
         'IN_STOCK' AS demand_type, 1 AS demand_priority
  FROM {FQ}.stock_classified r
  WHERE r.classification = 'HEALTHY' AND ((r.effective_stock + r.intransit_qty) / r.ros) < {TARGET}
),
oos AS (   -- out-of-stock but selling: ros>0, no ATP row (effective_stock=0), intransit-aware need
  SELECT sd.country, sd.store_id, sd.store_name, sd.bu, sd.store_grade, sd.generic_article, sd.article_code, sd.product_size,
         0 AS atp_qty, COALESCE(it.intransit_qty, 0) AS intransit_qty, 0 AS effective_stock,
         CAST(NULL AS double) AS unit_cost_aed,
         sd.units_sold, sd.net_sales, sd.net_sales_per_unit, sd.ros, CAST(0 AS double) AS cover_days, 'OOS_SELLING' AS classification,
         (sd.ros * {TARGET} - COALESCE(it.intransit_qty, 0)) AS receiver_can_take,
         COALESCE(it.intransit_qty, 0) / sd.ros AS receiver_cover_incl_intransit,
         'OOS_SELLING' AS demand_type, 0 AS demand_priority
  FROM {FQ}.sales_demand sd
  LEFT JOIN {FQ}.stock_classified sc ON sc.store_id = sd.store_id AND sc.article_code = sd.article_code
  LEFT JOIN {FQ}.store_intransit  it ON it.store_id = sd.store_id AND it.article_code = sd.article_code
  WHERE sd.ros > 0
    AND COALESCE(sc.effective_stock, 0) = 0                               -- pure stocked-out (in-stock owned by in_stock branch)
    AND (sd.ros * {TARGET} - COALESCE(it.intransit_qty, 0)) > 0           -- still needs a unit after inbound intransit
),
aplus AS (   -- A+ curve completion: 1 unit per missing current-season key size, ros=0
  SELECT ams.country, ams.store_id, ams.store_name, ams.bu, ams.store_grade,
         ams.generic_article, ams.article_code, ams.product_size,
         0 AS atp_qty, 0 AS intransit_qty, 0 AS effective_stock, CAST(NULL AS double) AS unit_cost_aed,
         CAST(0 AS bigint) AS units_sold, CAST(0 AS double) AS net_sales, CAST(NULL AS double) AS net_sales_per_unit,
         CAST(0 AS double) AS ros, CAST(0 AS double) AS cover_days, 'APLUS_CURVE' AS classification,
         CAST(1 AS double) AS receiver_can_take, CAST(0 AS double) AS receiver_cover_incl_intransit,
         'APLUS_CURVE' AS demand_type, 2 AS demand_priority
  FROM {FQ}.aplus_missing_sizes ams
),
u AS (SELECT * FROM in_stock UNION ALL SELECT * FROM oos UNION ALL SELECT * FROM aplus)
SELECT u.country, u.store_id, u.store_name, u.bu, u.store_grade, u.generic_article, u.article_code, u.product_size,
       u.atp_qty, u.intransit_qty, u.effective_stock, u.unit_cost_aed,
       u.units_sold, u.net_sales, u.net_sales_per_unit, u.ros, u.cover_days, u.classification,
       DATE'{AS_OF}' AS as_of_date, u.receiver_can_take, u.receiver_cover_incl_intransit,
       u.demand_type, u.demand_priority,
       CASE WHEN ws.article_code IS NOT NULL THEN 'Y' ELSE 'N' END AS receiver_in_warehouse
FROM u
LEFT ANTI JOIN {FQ}.apo_block ab
  ON ab.store_id = u.store_id AND ab.generic_article = u.generic_article
LEFT ANTI JOIN {FQ}.moveback_block mb                                     -- no move-back within 30 days
  ON mb.store_id = u.store_id AND mb.article_code = u.article_code
LEFT ANTI JOIN {FQ}.inprocess_block ip                                    -- recommended in the last N days (point 9)
  ON ip.store_id = u.store_id AND ip.article_code = u.article_code
LEFT ANTI JOIN {FQ}.capacity_recv_block cb                                -- R-18 capacity (empty when rules are off)
  ON cb.store_id = u.store_id AND cb.generic_article = u.generic_article
LEFT JOIN {FQ}.warehouse_stock ws ON ws.country = u.country AND ws.article_code = u.article_code  -- point 2 guard
LEFT JOIN {FQ}.art_season asn ON asn.article_code = u.article_code
LEFT JOIN {FQ}.cfg_store_season cs ON cs.store_id = u.store_id
WHERE {DC_GUARD_RECV}                                                     -- R-20 (rules on) / UNIFIED DC GUARD (2026-09-22):
                                                                          -- UAE: DC-first whenever the hub (1D00+1D01)
                                                                          -- holds it. Outstation: DC-first only when the
                                                                          -- receiver's size cover < 4 weeks (28d); else
                                                                          -- keep for in-country store consolidation.
  AND (cs.store_id IS NULL                                                -- store not season-restricted
       OR COALESCE(asn.always_allowed, 1) = 1                            -- CORE/YEAR/unknown season
       OR (asn.season_ordinal IS NOT NULL
           AND asn.season_ordinal >= {CUR_ORDINAL} - cs.allow_seasons_back))  -- current-or-newer window
-- DEDUPE to ONE demand per (store, article): a stocked-out size at an A+ door can qualify as BOTH
-- OOS_SELLING and APLUS_CURVE (both need ATP=0). Keep the highest priority (OOS 0 > IN_STOCK 1 > A+ 2) so
-- the same store×size is never counted/served twice (else a donor over-allocates, e.g. 4+1 > stock 4).
QUALIFY ROW_NUMBER() OVER (PARTITION BY u.store_id, u.article_code
                           ORDER BY u.demand_priority ASC, u.demand_type ASC) = 1
""")

# COMMAND ----------
# ONE ROLE PER STORE × STYLE (business validation 2026-11-30 — "1009 gives 7.5 to 1124 while 1124 gives 11 back"):
# a store with receiving demand for a style this run is a RECEIVER of that style only — 04 drops it from the donors,
# 08/11 drop DC lines for a style the store donates. Every receiver sells the style (OOS/IN_STOCK need ros>0, A+ needs
# a style sale), so "receiver" = the store sells it; a store whose style does not sell keeps the donor role.
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.dual_role_block AS
SELECT DISTINCT store_id, generic_article FROM {FQ}.receiver_pool
WHERE receiver_can_take > 0 AND generic_article IS NOT NULL
""")

# COMMAND ----------
# Season-block diagnostic (C10): receiver candidates that WOULD qualify (HEALTHY, cover<TARGET,
# not APO-blocked, positive need) but were dropped purely because their season is too old for the
# store's freshness rule. Counted in run_stats for business visibility (mirrors the APO guard KPI).
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.season_block AS
SELECT r.country, r.store_id, r.store_name, r.generic_article, r.article_code, asn.season_label,
       cs.allow_seasons_back, '{CUR_LABEL}' AS current_season,
       (r.ros * {TARGET} - r.effective_stock) AS receiver_can_take, r.ros
FROM {FQ}.stock_classified r
LEFT ANTI JOIN {FQ}.apo_block ab
  ON ab.store_id = r.store_id AND ab.generic_article = r.generic_article
JOIN {FQ}.cfg_store_season cs ON cs.store_id = r.store_id
LEFT JOIN {FQ}.art_season asn ON asn.article_code = r.article_code
WHERE r.classification = 'HEALTHY' AND r.cover_days < {TARGET}
  AND (r.ros * {TARGET} - r.effective_stock) > 0
  AND COALESCE(asn.always_allowed, 1) = 0
  AND (asn.season_ordinal IS NULL OR asn.season_ordinal < {CUR_ORDINAL} - cs.allow_seasons_back)
""")

# COMMAND ----------
# APO receiver-block diagnostic (C4): receiver candidates that WOULD qualify (HEALTHY, cover<TARGET,
# positive need) but were removed by the APO guard (store×parent in apo_block). Mirror of season_block;
# lets 06 attribute donor stock that could not move to an APO-blocked receiver.
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.apo_recv_block AS
SELECT r.country, r.store_id, r.store_name, r.generic_article, r.article_code,
       (r.ros * {TARGET} - r.effective_stock) AS receiver_can_take, r.ros
FROM {FQ}.stock_classified r
JOIN {FQ}.apo_block ab ON ab.store_id = r.store_id AND ab.generic_article = r.generic_article
WHERE r.classification = 'HEALTHY' AND r.cover_days < {TARGET}
  AND (r.ros * {TARGET} - r.effective_stock) > 0
""")

# COMMAND ----------
# Move-back receiver-block diagnostic: receiver candidates (HEALTHY, cover<TARGET, positive need, not APO) removed
# only because the article left that store in the last 30 days. Feeds 06 held Part B ('Move-back <30d').
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.moveback_recv_block AS
SELECT r.country, r.store_id, r.store_name, r.generic_article, r.article_code,
       (r.ros * {TARGET} - (r.effective_stock + r.intransit_qty)) AS receiver_can_take, r.ros, mb.last_moved_out
FROM {FQ}.stock_classified r
JOIN {FQ}.moveback_block mb ON mb.store_id = r.store_id AND mb.article_code = r.article_code
LEFT ANTI JOIN {FQ}.apo_block ab ON ab.store_id = r.store_id AND ab.generic_article = r.generic_article
WHERE r.classification = 'HEALTHY' AND ((r.effective_stock + r.intransit_qty) / r.ros) < {TARGET}
  AND (r.ros * {TARGET} - (r.effective_stock + r.intransit_qty)) > 0
""")

# COMMAND ----------
# In-process receiver-block diagnostic (point 9): receiver candidates removed only because the size was approved / sent
# into that store in the last INPROCESS_SKIP_DAYS days. Feeds 06 held Part B ('In process').
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.inprocess_recv_block AS
SELECT r.country, r.store_id, r.store_name, r.generic_article, r.article_code,
       (r.ros * {TARGET} - (r.effective_stock + r.intransit_qty)) AS receiver_can_take, r.ros, ip.last_recommended
FROM {FQ}.stock_classified r
JOIN {FQ}.inprocess_block ip ON ip.store_id = r.store_id AND ip.article_code = r.article_code
LEFT ANTI JOIN {FQ}.apo_block ab ON ab.store_id = r.store_id AND ab.generic_article = r.generic_article
LEFT ANTI JOIN {FQ}.moveback_block mb ON mb.store_id = r.store_id AND mb.article_code = r.article_code
WHERE r.classification = 'HEALTHY' AND ((r.effective_stock + r.intransit_qty) / r.ros) < {TARGET}
  AND (r.ros * {TARGET} - (r.effective_stock + r.intransit_qty)) > 0
""")

# COMMAND ----------
display(spark.sql(f"""
  SELECT 'donor_pool' pool, COUNT(*) rows, COUNT(DISTINCT store_id) stores, ROUND(SUM(donor_can_give),0) units FROM {FQ}.donor_pool
  UNION ALL SELECT 'receiver_pool', COUNT(*), COUNT(DISTINCT store_id), ROUND(SUM(receiver_can_take),0) FROM {FQ}.receiver_pool
  UNION ALL SELECT 'apo_block', COUNT(*), COUNT(DISTINCT store_id), NULL FROM {FQ}.apo_block
  UNION ALL SELECT 'season_block', COUNT(*), COUNT(DISTINCT store_id), NULL FROM {FQ}.season_block
  UNION ALL SELECT 'apo_recv_block', COUNT(*), COUNT(DISTINCT store_id), NULL FROM {FQ}.apo_recv_block
  UNION ALL SELECT 'moveback_block', COUNT(*), COUNT(DISTINCT store_id), NULL FROM {FQ}.moveback_block
  UNION ALL SELECT 'moveback_recv_block', COUNT(*), COUNT(DISTINCT store_id), NULL FROM {FQ}.moveback_recv_block
  UNION ALL SELECT 'inprocess_block', COUNT(*), COUNT(DISTINCT store_id), SUM(last_qty) FROM {FQ}.inprocess_block
  UNION ALL SELECT 'dual_role_block', COUNT(*), COUNT(DISTINCT store_id), NULL FROM {FQ}.dual_role_block
"""))
