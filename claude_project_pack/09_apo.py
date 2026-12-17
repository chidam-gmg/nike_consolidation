# Databricks notebook source
# MAGIC %md
# MAGIC # 09 · Auto pull-out (APO) — fourth movement type (dev, 2026-12-12)
# MAGIC
# MAGIC Runs **after** store-to-store moves (08 final `match_reshaped`) and **before** the DC output (12): stock that no
# MAGIC other store will sell is pulled back to the **country's own DC** (`cfg_country_dc`). Business decisions 12 Dec:
# MAGIC
# MAGIC | Priority | Trigger | What is pulled |
# MAGIC |---|---|---|
# MAGIC | 1 | `AGE_18M` — non-core, older than 18 months (any tier) | every unit left of the style |
# MAGIC | 2 | `AGE_TIER` — Tier 1 older than 6 months, Tier 2 older than 9 months (non-core) | every unit left (goes to NFS via the DC) |
# MAGIC | 3 | `CAPACITY` — store × division still above APO_CAPACITY_TARGET_PCT (120%) after the moves and triggers 1–2 | lowest sell-through styles first until back at 120%; a style that sells keeps SLOW_SELLER_KEEP_UNITS |
# MAGIC
# MAGIC Core = CORE + YEAR (never pulled by age). Never pulled: stock under 3 weeks in the store, a style the store
# MAGIC receives this run (store-to-store or DC), lines already on the Return-to-DC list. **Zero sellers** that no store took
# MAGIC go to `markdown_candidates` (business: other stores first, then markdown, then pull out) — not APO.
# MAGIC Nike brands only (`cfg_brand_mapping.is_nike`): non-Nike items in Nike stores (shoe care, gift cards ...) are left out.
# MAGIC No weekly volume cap for now (quantities shown as they are). DC lines for a style the store is pulling out are dropped.

# COMMAND ----------
CATALOG = "sports_analytics_test"; SCHEMA = "nike_consolidation_dev"; FQ = f"{CATALOG}.{SCHEMA}"
cfg = {r["param_name"]: r["param_value"] for r in spark.table(f"{FQ}.run_config").collect()}
AS_OF = cfg["AS_OF_DATE"]; RUN_ID = cfg.get("RUN_ID", "")
BR = ({r["param_name"]: r["param_value"] for r in spark.table(f"{FQ}.cfg_business_rules").collect()}
      if spark.catalog.tableExists(f"{FQ}.cfg_business_rules") else {})
RULES_ON = (BR.get("BUSINESS_RULES_ON", "N").strip().upper() == "Y")
T1_AGE = int(BR.get("TIER1_MAX_AGE_MONTHS", "6")); T2_AGE = int(BR.get("TIER2_MAX_AGE_MONTHS", "9"))
EXIT_AGE = int(BR.get("TIER3_MAX_AGE_MONTHS", "18"))
CAP_TARGET = float(BR.get("APO_CAPACITY_TARGET_PCT", "120"))
MIN_WEEKS = int(BR.get("SLOW_SELLER_WEEKS", "3")); KEEP = int(BR.get("SLOW_SELLER_KEEP_UNITS", "2"))
# AGE_BASIS (business 14 Dec, "for now"): LAST_GRN = months since the store last received the style (01b
# style_sell_through.age_months_last_grn; falls back to the article age when no receipt is on record).
# SEASON_FIRST_SALE (default) = months since the earlier of season start and first sale anywhere (article_age, A-14).
LAST_GRN = (BR.get("AGE_BASIS", "SEASON_FIRST_SALE").strip().upper() == "LAST_GRN")
AGE = "COALESCE(s.age_months_last_grn, a.age_months)" if LAST_GRN else "a.age_months"
print(f"AGE_BASIS={'LAST_GRN' if LAST_GRN else 'SEASON_FIRST_SALE'}")
print(f"RULES_ON={RULES_ON} age limits T1={T1_AGE} T2={T2_AGE} exit={EXIT_AGE} capacity target={CAP_TARGET}% keep={KEEP}")

# COMMAND ----------
# Stock left per store x size after this run's store-to-store moves, with everything the triggers need.
spark.sql(f"""
CREATE OR REPLACE TEMP VIEW _apo_base AS
WITH ibt_out AS (SELECT donor_store AS store_id, article_code, SUM(recommended_qty) AS q FROM {FQ}.match_reshaped GROUP BY 1, 2),
recv AS (   -- styles the store receives this run (store-to-store or DC): never pulled out
  SELECT DISTINCT receiver_store AS store_id, generic_article FROM {FQ}.match_reshaped
  UNION SELECT DISTINCT store_id, generic_article FROM {FQ}.replen_final WHERE final_qty >= 1
  UNION SELECT DISTINCT store_id, generic_article FROM {FQ}.fullsize_topup),
div AS (SELECT MATERIAL AS article_code,
               CASE WHEN UPPER(TRIM(MAX(`/BIC/ZRWGH2_T`))) = 'EQUIPMENT' THEN 'ACCESSORIES'
                    ELSE UPPER(TRIM(MAX(`/BIC/ZRWGH2_T`))) END AS division,
               MAX(RF_BNDID) AS brand_id
        FROM prod_mena.gold.mena_sports_product_master_view
        WHERE MATERIAL IN (SELECT article_code FROM {FQ}.effective_stock) GROUP BY MATERIAL),
nike AS (SELECT brand_id FROM {FQ}.cfg_brand_mapping WHERE is_nike)   -- business 12 Dec: APO / markdown for Nike brands only
SELECT e.country, e.store_id, e.store_name, t.tier, e.generic_article, e.article_code, e.product_size, d.division,
       e.effective_stock - COALESCE(o.q, 0) AS units_left, e.unit_cost_aed, COALESCE(sc.ros, 0) AS ros,
       a.season_tag, a.is_core, {AGE} AS age_months,
       CASE WHEN a.is_core THEN 'CORE (exempt)' WHEN {AGE} IS NULL THEN 'UNKNOWN' WHEN {AGE} <= 6 THEN '0-6m'
            WHEN {AGE} <= 9 THEN '6-9m' WHEN {AGE} <= 18 THEN '9-18m' ELSE '18m+' END AS age_band,
       s.st_store, s.st_class, s.weeks_in_store, s.first_arrival,
       c.dc_site AS to_dc, c.dc_name AS to_dc_name
FROM {FQ}.effective_stock e
JOIN {FQ}.cfg_store_tier t ON t.store_code = e.store_id
LEFT JOIN ibt_out o ON o.store_id = e.store_id AND o.article_code = e.article_code
JOIN div d ON d.article_code = e.article_code
JOIN nike nb ON nb.brand_id = d.brand_id
LEFT JOIN {FQ}.stock_classified sc ON sc.store_id = e.store_id AND sc.article_code = e.article_code
LEFT JOIN {FQ}.article_age a ON a.article_code = e.article_code
LEFT JOIN {FQ}.style_sell_through s ON s.store_id = e.store_id AND s.generic_article = e.generic_article
LEFT JOIN {FQ}.cfg_country_dc c ON c.country = e.country
LEFT ANTI JOIN recv r ON r.store_id = e.store_id AND r.generic_article = e.generic_article
LEFT ANTI JOIN {FQ}.return_to_dc rd ON rd.store_id = e.store_id AND rd.article_code = e.article_code
WHERE e.effective_stock - COALESCE(o.q, 0) > 0
  AND COALESCE(s.weeks_in_store, 999) >= {MIN_WEEKS}          -- never pull stock under 3 weeks in the store
""")

# COMMAND ----------
# Triggers 1-2 (age) and 3 (capacity), then the final APO lines.
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.apo_recommendations AS
WITH age AS (
  SELECT b.*,
         CASE WHEN NOT COALESCE(b.is_core, FALSE) AND b.age_months > {EXIT_AGE} THEN 'AGE_18M'
              WHEN NOT COALESCE(b.is_core, FALSE) AND b.tier = 1 AND b.age_months > {T1_AGE} THEN 'AGE_TIER'
              WHEN NOT COALESCE(b.is_core, FALSE) AND b.tier = 2 AND b.age_months > {T2_AGE} THEN 'AGE_TIER' END AS age_trigger
  FROM _apo_base b
),
-- capacity: division units after this run's moves in / out and the age pull-outs, vs the APO target (120%)
flows AS (
  SELECT store_id, article_code, SUM(q) AS q FROM (
    SELECT receiver_store AS store_id, article_code, recommended_qty AS q FROM {FQ}.match_reshaped
    UNION ALL SELECT donor_store, article_code, -recommended_qty FROM {FQ}.match_reshaped
    UNION ALL SELECT store_id, article_code, final_qty FROM {FQ}.replen_final WHERE final_qty >= 1
    UNION ALL SELECT store_id, article_code, topup_qty FROM {FQ}.fullsize_topup) GROUP BY 1, 2),
fdiv AS (SELECT f.store_id, UPPER(TRIM(CASE WHEN UPPER(TRIM(p.`/BIC/ZRWGH2_T`)) = 'EQUIPMENT' THEN 'ACCESSORIES'
                                       ELSE p.`/BIC/ZRWGH2_T` END)) AS division, SUM(f.q) AS q
         FROM flows f JOIN prod_mena.gold.mena_sports_product_master_view p ON p.MATERIAL = f.article_code GROUP BY 1, 2),
agep AS (SELECT store_id, division, SUM(units_left) AS q FROM age WHERE age_trigger IS NOT NULL GROUP BY 1, 2),
excess AS (
  SELECT u.store_id, u.division,
         u.units_held + COALESCE(fd.q, 0) - COALESCE(ap.q, 0)
           - u.capacity_units * COALESCE(u.stop_override_pct, {CAP_TARGET}) / 100 AS excess_units   -- a store with its own stop (01b) is pulled back to that
  FROM {FQ}.store_capacity_util u
  LEFT JOIN fdiv fd ON fd.store_id = u.store_id AND fd.division = u.division
  LEFT JOIN agep ap ON ap.store_id = u.store_id AND ap.division = u.division
  WHERE u.capacity_units > 0),
cap_sty AS (   -- non-core styles not already pulled by age, worst sell-through first; a selling style keeps KEEP units
  SELECT a.store_id, a.division, a.generic_article, MIN(COALESCE(a.st_store, 0)) AS st, MAX(a.age_months) AS age,
         MAX(a.st_class) AS st_class, SUM(a.units_left) AS units,
         GREATEST(SUM(a.units_left) - CASE WHEN MAX(a.st_class) = 'SELLING' THEN {KEEP} ELSE 0 END, 0) AS pullable
  FROM age a WHERE a.age_trigger IS NULL AND NOT COALESCE(a.is_core, FALSE)
  GROUP BY a.store_id, a.division, a.generic_article),
cap_pick AS (
  SELECT c.*, x.excess_units,
         SUM(c.pullable) OVER (PARTITION BY c.store_id, c.division
                               ORDER BY c.st ASC, c.age DESC, c.generic_article
                               ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS cum_before
  FROM cap_sty c JOIN excess x ON x.store_id = c.store_id AND x.division = c.division
  WHERE x.excess_units > 0 AND c.pullable > 0),
cap_sel AS (SELECT store_id, generic_article, st_class, LEAST(pullable, excess_units - COALESCE(cum_before, 0)) AS take
            FROM cap_pick WHERE COALESCE(cum_before, 0) < excess_units),
cap_lines AS (   -- spread the style's take over its sizes; a selling style keeps its best-selling sizes
  SELECT a.*, cs.take,
         SUM(a.units_left) OVER (PARTITION BY a.store_id, a.generic_article ORDER BY a.ros ASC, a.units_left DESC, a.article_code
                                 ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS cum_sz
  FROM age a JOIN cap_sel cs ON cs.store_id = a.store_id AND cs.generic_article = a.generic_article
  WHERE a.age_trigger IS NULL),
lines AS (
  SELECT country, store_id, store_name, tier, generic_article, article_code, product_size, division, units_left AS apo_qty,
         unit_cost_aed, season_tag, age_months, st_store, st_class, weeks_in_store, to_dc, to_dc_name, age_trigger AS apo_trigger
  FROM age WHERE age_trigger IS NOT NULL
  UNION ALL
  SELECT country, store_id, store_name, tier, generic_article, article_code, product_size, division,
         CAST(LEAST(units_left, GREATEST(take - COALESCE(cum_sz, 0), 0)) AS BIGINT),
         unit_cost_aed, season_tag, age_months, st_store, st_class, weeks_in_store, to_dc, to_dc_name, 'CAPACITY'
  FROM cap_lines
)
SELECT l.*, ROUND(l.apo_qty * l.unit_cost_aed, 2) AS value_at_cost_aed,
       CASE l.apo_trigger WHEN 'AGE_18M' THEN '{"No receipt in this store for more than" if LAST_GRN else "Older than"} {EXIT_AGE} months: out of all stores to DC'
            WHEN 'AGE_TIER' THEN CONCAT('{"Last received longer ago than the" if LAST_GRN else "Older than"} Tier ', l.tier, ' limit (', CASE l.tier WHEN 1 THEN {T1_AGE} ELSE {T2_AGE} END,
                                        ' months): to DC for NFS')
            ELSE CONCAT('Store division above ', CAST(COALESCE(o.pct, {CAP_TARGET}) AS INT), '% of capacity: lowest sell-through pulled first') END AS apo_reason,
       t.approver, DATE'{AS_OF}' AS as_of_date
FROM lines l LEFT JOIN {FQ}.cfg_store_tier t ON t.store_code = l.store_id
LEFT JOIN (SELECT store_id, MAX(stop_override_pct) AS pct FROM {FQ}.store_capacity_util GROUP BY 1) o ON o.store_id = l.store_id
WHERE l.apo_qty >= 1 AND {'TRUE' if RULES_ON else 'FALSE'}
""")

# COMMAND ----------
# Zero sellers no store took (R-19, business 12 Dec: other stores first -> markdown -> pull out). Markdown list only for
# now; not pulled out. Excludes what APO already pulls.
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.markdown_candidates AS
SELECT b.country, b.store_id, b.store_name, b.tier, b.generic_article, b.division, MAX(b.season_tag) AS season_tag,
       MAX(b.age_months) AS age_months, MAX(b.weeks_in_store) AS weeks_in_store, SUM(b.units_left) AS units,
       ROUND(SUM(b.units_left * b.unit_cost_aed), 2) AS value_at_cost_aed,
       'Zero seller after 3+ weeks; no other store took it this run' AS reason, DATE'{AS_OF}' AS as_of_date
FROM _apo_base b
LEFT ANTI JOIN {FQ}.apo_recommendations a ON a.store_id = b.store_id AND a.generic_article = b.generic_article
WHERE b.st_class = 'ZERO_SELLER' AND {'TRUE' if RULES_ON else 'FALSE'}
GROUP BY b.country, b.store_id, b.store_name, b.tier, b.generic_article, b.division
""")

# COMMAND ----------
# No DC line for a style the store is pulling out (whole style pulled by age; capacity pulls too).
if RULES_ON:
    spark.sql(f"""
    MERGE INTO {FQ}.replen_final f
    USING (SELECT DISTINCT store_id, generic_article FROM {FQ}.apo_recommendations) a
      ON f.store_id = a.store_id AND f.generic_article = a.generic_article AND f.final_qty > 0
    WHEN MATCHED THEN UPDATE SET f.final_qty = 0
    """)
    spark.sql(f"""DELETE FROM {FQ}.fullsize_topup t WHERE EXISTS (SELECT 1 FROM {FQ}.apo_recommendations a
                  WHERE a.store_id = t.store_id AND a.generic_article = t.generic_article)""")

# COMMAND ----------
# Archive per run (same pattern as 07 / 13: replace-by-run_id, schema drift absorbed).
from pyspark.sql import functions as F
for src in ["apo_recommendations", "markdown_candidates"]:
    hist = f"{FQ}.{src}_history"
    df = spark.table(f"{FQ}.{src}").withColumn("run_id", F.lit(RUN_ID))
    if spark.catalog.tableExists(hist):
        spark.sql(f"DELETE FROM {hist} WHERE run_id = '{RUN_ID}'")
    df.write.mode("append").option("mergeSchema", "true").saveAsTable(hist)

# Invariants: never pull more than the stock left; never pull core by age; never pull a style the store receives.
bad = spark.sql(f"""
  SELECT (SELECT COUNT(*) FROM (SELECT a.store_id, a.article_code, SUM(a.apo_qty) q FROM {FQ}.apo_recommendations a GROUP BY 1, 2) x
          JOIN _apo_base b ON b.store_id = x.store_id AND b.article_code = x.article_code WHERE x.q > b.units_left)
       + (SELECT COUNT(*) FROM {FQ}.apo_recommendations a JOIN {FQ}.article_age g ON g.article_code = a.article_code
          WHERE a.apo_trigger LIKE 'AGE%' AND g.is_core)
       + (SELECT COUNT(*) FROM (SELECT store_id, article_code FROM {FQ}.apo_recommendations GROUP BY 1, 2 HAVING COUNT(*) > 1)) AS n
""").first()["n"]
if bad:
    raise ValueError(f"APO invariants failed: {bad}")
display(spark.sql(f"""SELECT apo_trigger, tier, COUNT(DISTINCT store_id, generic_article) styles, SUM(apo_qty) units,
                      ROUND(SUM(value_at_cost_aed)) value_aed FROM {FQ}.apo_recommendations GROUP BY 1, 2 ORDER BY 1, 2"""))
