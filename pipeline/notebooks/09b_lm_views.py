# Databricks notebook source
# MAGIC %md
# MAGIC # 09b · Line manager review views (dev, 2026-12-13)
# MAGIC
# MAGIC Facts for the line manager page (LM Review deck, 11 Dec), built once per run so the app only reads small tables.
# MAGIC
# MAGIC | Table | Grain |
# MAGIC |---|---|
# MAGIC | `lm_store_div_cat` | store × division × business category: units, options, full / cut size, age bands, pull-outs, markdown, 13-week sales, capacity where the file has the category |
# MAGIC | `lm_store_div` | store × division: the same totals plus the division capacity (units and options) |
# MAGIC
# MAGIC Definitions (business answers 13 Dec): option = a style (generic article) with any stock · fulfilment = options ÷
# MAGIC capacity options, leaving out styles with an active APO flag · in process = in transit + lines approved / sent from the
# MAGIC app (open STOs not visible yet) · pull-outs = units with the SAP APO flag in today's ATP **and** this run's APO
# MAGIC recommendations · weeks of cover = on hand ÷ average weekly sales of the last 13 weeks · full / cut size = engine
# MAGIC definition (key sizes held > threshold) · age bands from `article_age` (0–6 / 6–9 / 9–18 / 18+ months, core apart).
# MAGIC Depends on 09 (APO, markdown) and 01b.

# COMMAND ----------
CATALOG = "sports_analytics_test"; SCHEMA = "nike_consolidation_dev"; FQ = f"{CATALOG}.{SCHEMA}"
cfg = {r["param_name"]: r["param_value"] for r in spark.table(f"{FQ}.run_config").collect()}
AS_OF = cfg["AS_OF_DATE"]; ATP_AS_OF = cfg.get("ATP_AS_OF") or AS_OF
BR = {r["param_name"]: r["param_value"] for r in spark.table(f"{FQ}.cfg_business_rules").collect()}
T1 = int(BR.get("TIER1_MAX_AGE_MONTHS", "6")); T2 = int(BR.get("TIER2_MAX_AGE_MONTHS", "9")); T3 = int(BR.get("TIER3_MAX_AGE_MONTHS", "18"))
PM = "prod_mena.gold.mena_sports_product_master_view"
LAST_GRN = (BR.get("AGE_BASIS", "SEASON_FIRST_SALE").strip().upper() == "LAST_GRN")   # same switch as 09 (business 14 Dec)
AGE = "COALESCE(sst.age_months_last_grn, ag.age_months)" if LAST_GRN else "ag.age_months"
print(f"AS_OF={AS_OF} age limits {T1}/{T2}/{T3} AGE_BASIS={'LAST_GRN' if LAST_GRN else 'SEASON_FIRST_SALE'}")

# COMMAND ----------
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.lm_article_pos AS
WITH stores AS (SELECT store_code AS store_id FROM {FQ}.cfg_store_tier),
art AS (
  SELECT p.MATERIAL AS article_code, MAX(COALESCE(NULLIF(TRIM(p.RT_CONFMAT), ''), p.MATERIAL)) AS generic_article,
         MAX(CASE WHEN UPPER(TRIM(p.`/BIC/ZRWGH2_T`)) = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE UPPER(TRIM(p.`/BIC/ZRWGH2_T`)) END) AS division,
         MAX(UPPER(TRIM(cc.business_category))) AS category
  FROM {PM} p
  LEFT JOIN {FQ}.cfg_category_converter cc
    ON UPPER(cc.converter_key) = UPPER(CONCAT(COALESCE(p.RF_BNDID,''), COALESCE(p.`/BIC/ZRWGH3_T`,''),
                                             COALESCE(p.`/BIC/ZCHWGH5`,''), COALESCE(p.`/BIC/ZRWGH2_T`,'')))
  WHERE p.MATERIAL IN (SELECT article_code FROM {FQ}.effective_stock
                       UNION SELECT article_code FROM {FQ}.store_intransit
                       UNION SELECT article_code FROM {FQ}.inprocess_block)
  GROUP BY p.MATERIAL),
snap AS (SELECT MAX(c_file_date) d FROM sap_gmg_datalake.bronze.atp_detail WHERE c_file_date <= DATE'{ATP_AS_OF}'),
apof AS (   -- units carrying an active SAP APO flag in today's ATP snapshot
  SELECT a.site_code AS store_id, a.article_code, SUM(a.atp_qty) AS q FROM sap_gmg_datalake.bronze.atp_detail a
  WHERE a.storage_location = 'SL01' AND a.apo_recieving_site <> '#' AND a.c_file_date = (SELECT d FROM snap)
    AND a.site_code IN (SELECT store_id FROM stores) GROUP BY 1, 2),
apor AS (SELECT store_id, article_code, SUM(apo_qty) AS q FROM {FQ}.apo_recommendations GROUP BY 1, 2),
s13 AS (SELECT site_code AS store_id, variant_article_code AS article_code, SUM(GREATEST(txn_qty, 0)) AS q
        FROM sap_gmg_datalake.silver.fct_sap_sales_detail_v
        WHERE distr_channel = '10' AND txn_date > date_sub(DATE'{AS_OF}', 91) AND txn_date <= DATE'{AS_OF}'
          AND site_code IN (SELECT store_id FROM stores) GROUP BY 1, 2),
keys AS (SELECT store_id, article_code FROM {FQ}.effective_stock WHERE effective_stock > 0
         UNION SELECT store_id, article_code FROM {FQ}.store_intransit WHERE intransit_qty > 0
         UNION SELECT store_id, article_code FROM {FQ}.inprocess_block WHERE last_qty > 0
         UNION SELECT store_id, article_code FROM s13 WHERE q > 0)
SELECT k.store_id, k.article_code, a.generic_article, COALESCE(a.division, 'UNKNOWN') AS division,
       COALESCE(a.category, 'NOT MAPPED') AS category,
       COALESCE(e.effective_stock, 0) AS on_hand, COALESCE(it.intransit_qty, 0) AS in_transit,
       COALESCE(ip.last_qty, 0) AS in_app_process, COALESCE(f.q, 0) AS apo_flag_units, COALESCE(r.q, 0) AS apo_reco_units,
       COALESCE(s.q, 0) AS sold_13w, COALESCE(ak.is_key_size, 0) AS is_key_size, COALESCE(ak.group_defined, 0) AS group_defined,
       ak.threshold, ag.is_core, {AGE} AS age_months
FROM keys k
JOIN art a ON a.article_code = k.article_code
LEFT JOIN {FQ}.effective_stock e ON e.store_id = k.store_id AND e.article_code = k.article_code
LEFT JOIN {FQ}.store_intransit it ON it.store_id = k.store_id AND it.article_code = k.article_code
LEFT JOIN {FQ}.inprocess_block ip ON ip.store_id = k.store_id AND ip.article_code = k.article_code
LEFT JOIN apof f ON f.store_id = k.store_id AND f.article_code = k.article_code
LEFT JOIN apor r ON r.store_id = k.store_id AND r.article_code = k.article_code
LEFT JOIN s13 s ON s.store_id = k.store_id AND s.article_code = k.article_code
LEFT JOIN {FQ}.art_size_key ak ON ak.article_code = k.article_code
LEFT JOIN {FQ}.article_age ag ON ag.article_code = k.article_code
LEFT JOIN {FQ}.style_sell_through sst ON sst.store_id = k.store_id AND sst.generic_article = a.generic_article
WHERE k.store_id IN (SELECT store_id FROM stores)
""")

# COMMAND ----------
# Style level per store: option live, APO-flagged, full / cut size on ATP and on ATP + in process.
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.lm_style AS
SELECT store_id, generic_article, MAX(division) AS division, MAX(category) AS category,
       SUM(on_hand) AS on_hand, SUM(in_transit + in_app_process) AS in_process, SUM(apo_flag_units) AS apo_flag_units,
       SUM(apo_reco_units) AS apo_reco_units, SUM(sold_13w) AS sold_13w,
       MAX(group_defined) AS group_defined, MAX(threshold) AS threshold,
       COUNT(DISTINCT CASE WHEN is_key_size = 1 AND on_hand > 0 THEN article_code END) AS keys_atp,
       COUNT(DISTINCT CASE WHEN is_key_size = 1 AND on_hand + in_transit + in_app_process > 0 THEN article_code END) AS keys_atp_ip,
       MAX(CASE WHEN is_core THEN 1 ELSE 0 END) AS is_core, MAX(age_months) AS age_months
FROM {FQ}.lm_article_pos GROUP BY store_id, generic_article
""")

# COMMAND ----------
def facts(group_cols):
    g = ", ".join(f"s.{c}" for c in group_cols)
    return f"""
    WITH mdc AS (SELECT store_id, generic_article, units FROM {FQ}.markdown_candidates),
    age AS (   -- units by age band, from the article level (core apart)
      SELECT {", ".join(f"p.{c}" for c in group_cols)},
             SUM(CASE WHEN p.is_core THEN p.on_hand ELSE 0 END) AS units_core,
             SUM(CASE WHEN NOT COALESCE(p.is_core, FALSE) AND p.age_months <= 6 THEN p.on_hand ELSE 0 END) AS units_0_6,
             SUM(CASE WHEN NOT COALESCE(p.is_core, FALSE) AND p.age_months > 6 AND p.age_months <= 9 THEN p.on_hand ELSE 0 END) AS units_6_9,
             SUM(CASE WHEN NOT COALESCE(p.is_core, FALSE) AND p.age_months > 9 AND p.age_months <= 18 THEN p.on_hand ELSE 0 END) AS units_9_18,
             SUM(CASE WHEN NOT COALESCE(p.is_core, FALSE) AND p.age_months > 18 THEN p.on_hand ELSE 0 END) AS units_18p,
             SUM(CASE WHEN NOT COALESCE(p.is_core, FALSE) AND p.age_months IS NULL THEN p.on_hand ELSE 0 END) AS units_age_unknown,
             SUM(CASE WHEN NOT COALESCE(p.is_core, FALSE) AND p.age_months > CASE t.tier WHEN 1 THEN {T1} WHEN 2 THEN {T2} ELSE {T3} END
                      THEN p.on_hand ELSE 0 END) AS units_outside_ladder,
             SUM(CASE WHEN NOT COALESCE(p.is_core, FALSE) THEN p.on_hand ELSE 0 END) AS units_non_core
      FROM {FQ}.lm_article_pos p JOIN {FQ}.cfg_store_tier t ON t.store_code = p.store_id
      GROUP BY {", ".join(f"p.{c}" for c in group_cols)})
    SELECT {g},
           SUM(s.on_hand) AS units_on_hand, SUM(s.in_process) AS units_in_process,
           SUM(s.apo_flag_units) AS units_apo_flag, SUM(s.apo_reco_units) AS units_apo_reco, SUM(s.sold_13w) AS sold_13w,
           COALESCE(SUM(m.units), 0) AS units_markdown,
           COUNT(CASE WHEN s.on_hand > 0 THEN 1 END) AS options_live,
           COUNT(CASE WHEN s.on_hand > 0 AND s.apo_flag_units = 0 THEN 1 END) AS options_live_excl_apo,
           COUNT(CASE WHEN s.on_hand + s.in_process > 0 AND s.apo_flag_units = 0 THEN 1 END) AS options_live_ip_excl_apo,
           COUNT(CASE WHEN s.apo_reco_units > 0 THEN 1 END) AS options_apo_reco,
           COUNT(m.generic_article) AS options_markdown,
           COUNT(CASE WHEN s.on_hand > 0 AND s.group_defined = 1 AND s.keys_atp > s.threshold THEN 1 END) AS fs_atp,
           COUNT(CASE WHEN s.on_hand > 0 AND s.group_defined = 1 AND s.keys_atp <= s.threshold THEN 1 END) AS cs_atp,
           COUNT(CASE WHEN s.on_hand + s.in_process > 0 AND s.group_defined = 1 AND s.keys_atp_ip > s.threshold THEN 1 END) AS fs_atp_ip,
           COUNT(CASE WHEN s.on_hand + s.in_process > 0 AND s.group_defined = 1 AND s.keys_atp_ip <= s.threshold THEN 1 END) AS cs_atp_ip,
           MAX(a.units_core) AS units_core, MAX(a.units_0_6) AS units_0_6, MAX(a.units_6_9) AS units_6_9,
           MAX(a.units_9_18) AS units_9_18, MAX(a.units_18p) AS units_18p, MAX(a.units_age_unknown) AS units_age_unknown,
           MAX(a.units_outside_ladder) AS units_outside_ladder, MAX(a.units_non_core) AS units_non_core
    FROM {FQ}.lm_style s
    LEFT JOIN mdc m ON m.store_id = s.store_id AND m.generic_article = s.generic_article
    LEFT JOIN age a ON {" AND ".join(f"a.{c} = s.{c}" for c in group_cols)}
    GROUP BY {g}"""

spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.lm_store_div_cat AS
WITH f AS ({facts(["store_id", "division", "category"])}),
cap AS (SELECT store_code, UPPER(TRIM(division)) AS division, UPPER(TRIM(category)) AS category,
               SUM(options) AS cap_options, SUM(units) AS cap_units, SUM(floor_units) AS cap_floor, SUM(back_units) AS cap_back
        FROM {FQ}.cfg_store_capacity_detail GROUP BY 1, 2, 3)
SELECT t.country_iso AS country, f.store_id, t.store_name, t.tier, t.grade, f.division, f.category,
       c.cap_options, c.cap_units, c.cap_floor, c.cap_back, f.* EXCEPT (store_id, division, category), DATE'{AS_OF}' AS as_of_date
FROM f JOIN {FQ}.cfg_store_tier t ON t.store_code = f.store_id
LEFT JOIN cap c ON c.store_code = f.store_id AND c.division = f.division AND c.category = f.category
""")

spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.lm_store_div AS
WITH f AS ({facts(["store_id", "division"])})
SELECT t.country_iso AS country, f.store_id, t.store_name, t.tier, t.grade, f.division,
       c.options AS cap_options, c.units AS cap_units, c.floor_units AS cap_floor, c.back_units AS cap_back,
       f.* EXCEPT (store_id, division), DATE'{AS_OF}' AS as_of_date
FROM f JOIN {FQ}.cfg_store_tier t ON t.store_code = f.store_id
LEFT JOIN {FQ}.cfg_store_capacity c ON c.store_code = f.store_id AND UPPER(c.division) = f.division
""")

# COMMAND ----------
chk = spark.sql(f"""SELECT (SELECT SUM(units_on_hand) FROM {FQ}.lm_store_div) a,
                           (SELECT SUM(units_on_hand) FROM {FQ}.lm_store_div_cat) b,
                           (SELECT SUM(effective_stock) FROM {FQ}.effective_stock) c""").first()
print(chk)
if not (chk["a"] == chk["b"] == chk["c"]):
    raise ValueError(f"LM views do not reconcile to stock: div={chk['a']} cat={chk['b']} stock={chk['c']}")
display(spark.sql(f"SELECT division, SUM(units_on_hand) u, SUM(options_live) o, SUM(cap_options) cap_o FROM {FQ}.lm_store_div GROUP BY 1"))
