# Databricks notebook source
# MAGIC %md
# MAGIC # 01b · Business inputs of 8 Dec (week 1: measure only, no decisions yet)
# MAGIC
# MAGIC Builds the daily facts the Release 1a / 1b rules will use. **Nothing here changes a recommendation yet.**
# MAGIC
# MAGIC | Table | Grain | Rule |
# MAGIC |---|---|---|
# MAGIC | `style_sell_through` | style (generic article) × store | R-19 slow / zero sellers, R-23 life-cycle target |
# MAGIC | `article_age` | article (size) | R-22 age ladder, R-23 PLC, launch date (A-18) |
# MAGIC | `store_capacity_util` | store × division | R-18 capacity band |
# MAGIC
# MAGIC Sources: the weekly sell-through email's own output (`Store_level_Sell_Through_v1`, rebuilt Mondays by job
# MAGIC `0_Final_Mailer for Sell Through`; ST = net sold ÷ (opening stock + received), already at generic article × store),
# MAGIC `article_sell_through_target` (PLC per generic), GRN dates, product master, sales. Parameters: `cfg_business_rules`.
# MAGIC Depends on 01 (`effective_stock`, `store_intransit`, `dc_pool_stock`). Reads frozen `run_config`.

# COMMAND ----------
CATALOG = "sports_analytics_test"; SCHEMA = "nike_consolidation_dev"; FQ = f"{CATALOG}.{SCHEMA}"
cfg = {r["param_name"]: r["param_value"] for r in spark.table(f"{FQ}.run_config").collect()}
AS_OF = cfg["AS_OF_DATE"]
br = {r["param_name"]: r["param_value"] for r in spark.table(f"{FQ}.cfg_business_rules").collect()}
SLOW_WEEKS = int(br["SLOW_SELLER_WEEKS"]); SLOW_ST = float(br["SLOW_SELLER_ST_PCT"]) / 100
SOFT = float(br["CAPACITY_SOFT_PCT"]); HARD = float(br["CAPACITY_HARD_PCT"])
ATP_AS_OF = cfg.get("ATP_AS_OF") or AS_OF   # stock snapshot the run used (01), for the SAP pull-out flag below
CAP_NET_APO = (br.get("CAPACITY_NET_OF_SAP_APO", "Y").strip().upper() == "Y")
EARLY_DAYS = int(br.get("LAUNCH_EARLY_RECEIPT_DAYS", "60"))   # stock landing this many days before a first intro date still waits for it (A-18)
# Stores with their own stop (R-18, business 16 Dec: Beacon 150%, other doors 130%). 'store:pct, store:pct'. Such a store has
# one line only: nothing is restricted below its stop, it receives nothing above it, and 09 pulls it back to that stop.
STOP_BY_STORE = {k.strip(): float(v) for k, v in (x.split(":") for x in br.get("CAPACITY_STOP_PCT_BY_STORE", "").split(",") if x.strip())}
STOP_OVR = ("CASE t.store_code " + " ".join(f"WHEN '{k}' THEN {v}" for k, v in sorted(STOP_BY_STORE.items())) + " END"
            if STOP_BY_STORE else "CAST(NULL AS DOUBLE)")
CORE_TAGS = ", ".join("'" + t.strip().upper() + "'" for t in br["CORE_SEASON_TAGS"].split(",") if t.strip())
ST_TABLE = "project_mang_analytics.dev_test.Store_level_Sell_Through_v1"
PLC_TABLE = "project_mang_analytics.dev_test.article_sell_through_target"
PM = "prod_mena.gold.mena_sports_product_master_view"
print(f"AS_OF={AS_OF} slow={SLOW_WEEKS}w/<{SLOW_ST:.0%} capacity soft/hard={SOFT}/{HARD}% core tags={CORE_TAGS}")

# COMMAND ----------
# Style x store sell-through (R-19). ST is read from the email's table, never recomputed. First arrival in the store =
# earliest first-GRN of any size of the style there, else at the DC serving the country, else the season's first day.
# First arrival in GMG = earliest first-GRN anywhere.
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.style_sell_through AS
WITH held AS (   -- styles the store holds today (stock or in transit), from this run's universe
  SELECT store_id, country, generic_article, SUM(effective_stock) AS units_held
  FROM {FQ}.effective_stock GROUP BY store_id, country, generic_article
),
st AS (
  SELECT CAST(Site_Code AS STRING) AS store_id, Article_Code AS generic_article,
         SUM(Net_Sold_Qty) AS net_sold, SUM(Opening_SOH_Qty) AS opening_qty, SUM(total_grn_qty) AS received_qty,
         MAX(Last_SOH_Date) AS st_as_of
  FROM {ST_TABLE} GROUP BY 1, 2
),
gen AS (   -- article -> style; an article with no variant parent (bags, balls ...) is its own style
  SELECT MATERIAL AS article_code, MAX(COALESCE(NULLIF(TRIM(RT_CONFMAT), ''), MATERIAL)) AS generic_article FROM {PM}
  GROUP BY MATERIAL),
grn AS (SELECT CAST(g.Location AS STRING) AS store_id, gen.generic_article, MIN(g.First_GRN_Date) AS first_arrival,
               MAX(g.Last_GRN_Date) AS last_arrival
        FROM prod_mena.gold.sports_store_and_warehouse_grn_dates g JOIN gen ON gen.article_code = g.Material
        GROUP BY 1, 2),
gmg AS (SELECT generic_article, MIN(first_arrival) AS first_arrival_gmg FROM grn GROUP BY generic_article),
dcg AS (   -- first GRN of the style at the DC(s) serving the store's country (cfg_replen_dc)
  SELECT d.country, g.generic_article, MIN(g.first_arrival) AS first_arrival_dc, MAX(g.last_arrival) AS last_arrival_dc
  FROM grn g JOIN (SELECT DISTINCT country, dc_site FROM {FQ}.cfg_replen_dc) d ON d.dc_site = g.store_id
  GROUP BY d.country, g.generic_article),
sea AS (   -- last fallback: first day of the style's current season (SPRG 2025 -> 1 Jan 2025; CORE / YEAR -> 1 Jan)
  SELECT COALESCE(NULLIF(TRIM(RT_CONFMAT), ''), MATERIAL) AS generic_article,
         MIN(CASE WHEN RT_SEAYR RLIKE '^[0-9]{{4}}$' THEN make_date(CAST(RT_SEAYR AS INT),
              CASE WHEN UPPER(TRIM(RF_SEASON)) LIKE 'SU%' THEN 4 WHEN UPPER(TRIM(RF_SEASON)) LIKE 'FA%' THEN 7
                   WHEN UPPER(TRIM(RF_SEASON)) LIKE 'HO%' THEN 10 ELSE 1 END, 1) END) AS season_start
  FROM {PM} WHERE COALESCE(NULLIF(TRIM(RT_CONFMAT), ''), MATERIAL) IN (SELECT generic_article FROM held)
  GROUP BY 1),
arr AS (   -- first arrival in the store: store GRN -> DC GRN -> season start (business 2026-12-12)
  SELECT h.store_id, h.generic_article,
         COALESCE(g.first_arrival, d.first_arrival_dc, s.season_start) AS first_arrival,
         CASE WHEN g.first_arrival IS NOT NULL THEN 'STORE_GRN' WHEN d.first_arrival_dc IS NOT NULL THEN 'DC_GRN'
              WHEN s.season_start IS NOT NULL THEN 'SEASON_START' END AS arrival_source
  FROM held h
  LEFT JOIN grn g ON g.store_id = h.store_id AND g.generic_article = h.generic_article
  LEFT JOIN dcg d ON d.country = h.country AND d.generic_article = h.generic_article
  LEFT JOIN sea s ON s.generic_article = h.generic_article),
ctry AS (SELECT h.country, h.generic_article,
                SUM(st.net_sold) / NULLIF(SUM(st.opening_qty + st.received_qty), 0) AS st_country
         FROM held h JOIN st ON st.store_id = h.store_id AND st.generic_article = h.generic_article
         GROUP BY h.country, h.generic_article),
net AS (SELECT generic_article, SUM(net_sold) / NULLIF(SUM(opening_qty + received_qty), 0) AS st_gmg
        FROM st GROUP BY generic_article)
SELECT h.store_id, h.country, h.generic_article, h.units_held,
       st.net_sold, st.opening_qty, st.received_qty,
       st.net_sold / NULLIF(st.opening_qty + st.received_qty, 0) AS st_store,
       c.st_country, n.st_gmg, st.st_as_of,
       g.first_arrival, g.arrival_source, gm.first_arrival_gmg,
       FLOOR(datediff(DATE'{AS_OF}', g.first_arrival) / 7) AS weeks_in_store,
       FLOOR(datediff(DATE'{AS_OF}', gm.first_arrival_gmg) / 7) AS weeks_in_gmg,
       CASE WHEN st.store_id IS NULL OR g.first_arrival IS NULL THEN 'NO_DATA'
            WHEN datediff(DATE'{AS_OF}', g.first_arrival) < {SLOW_WEEKS} * 7 THEN 'TOO_NEW'
            WHEN COALESCE(st.net_sold, 0) <= 0 THEN 'ZERO_SELLER'
            WHEN st.net_sold / NULLIF(st.opening_qty + st.received_qty, 0) < {SLOW_ST} THEN 'SLOW_SELLER'
            ELSE 'SELLING' END AS st_class,
       -- AGE_BASIS = LAST_GRN (business 14 Dec, for now): age = months since the store last received the style (any size);
       -- no store receipt on record -> last receipt at the DC serving the country. NULL when neither exists.
       COALESCE(lg.last_arrival, ld.last_arrival_dc) AS last_grn,
       CASE WHEN lg.last_arrival IS NOT NULL THEN 'STORE_GRN' WHEN ld.last_arrival_dc IS NOT NULL THEN 'DC_GRN' END AS last_grn_source,
       GREATEST(FLOOR(months_between(DATE'{AS_OF}', COALESCE(lg.last_arrival, ld.last_arrival_dc))), 0) AS age_months_last_grn,
       DATE'{AS_OF}' AS as_of_date
FROM held h
LEFT JOIN grn lg ON lg.store_id = h.store_id AND lg.generic_article = h.generic_article
LEFT JOIN dcg ld ON ld.country = h.country AND ld.generic_article = h.generic_article
LEFT JOIN st  ON st.store_id = h.store_id AND st.generic_article = h.generic_article
LEFT JOIN arr g ON g.store_id = h.store_id AND g.generic_article = h.generic_article
LEFT JOIN gmg gm ON gm.generic_article = h.generic_article
LEFT JOIN ctry c ON c.country = h.country AND c.generic_article = h.generic_article
LEFT JOIN net n ON n.generic_article = h.generic_article
""")
display(spark.sql(f"""SELECT st_class, COUNT(*) styles_x_stores, SUM(units_held) units, MAX(st_as_of) st_as_of
                      FROM {FQ}.style_sell_through GROUP BY 1 ORDER BY 2 DESC"""))

# COMMAND ----------
# Article age (A-14) and PLC (A-16). Age = months since the EARLIER of season start (current SAP tag + year) and the
# style's first sale anywhere in GMG. Core = season tag in CORE_SEASON_TAGS (exempt from the age ladder, R-22).
# `launch_date` / `age_months_launch` (17 Dec) are carried next to it; 09 and 09b still read the AGE_BASIS columns.
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.article_age AS
WITH arts AS (SELECT DISTINCT article_code FROM {FQ}.effective_stock
              UNION SELECT DISTINCT article_code FROM {FQ}.dc_pool_stock WHERE pool_atp > 0),
pm AS (SELECT p.MATERIAL AS article_code,   -- an article with no variant parent is its own style (same as style_sell_through)
              MAX(COALESCE(NULLIF(TRIM(p.RT_CONFMAT), ''), p.MATERIAL)) AS generic_article, MAX(UPPER(TRIM(p.RF_SEASON))) AS season_tag,
              MAX(p.RT_SEAYR) AS season_year, MAX(p.`/BIC/ZCHSEASON`) AS orig_season, MAX(p.`/BIC/ZCHSEASYR`) AS orig_year,
              MAX(p.`/BIC/ZZPLC`) AS plc_master
       FROM {PM} p JOIN arts a ON a.article_code = p.MATERIAL GROUP BY p.MATERIAL),
fs AS (SELECT pm.generic_article, MIN(s.txn_date) AS first_sale_gmg
       FROM sap_gmg_datalake.silver.fct_sap_sales_detail_v s JOIN pm ON pm.article_code = s.variant_article_code
       WHERE s.txn_qty > 0 GROUP BY pm.generic_article),
plc AS (SELECT Article_Code AS generic_article, MAX(updated_PLC) AS plc_code, MAX(PLC_Description) AS plc_desc,
               MAX(OTB_Target_Percentage) AS otb_st_target
        FROM {PLC_TABLE} GROUP BY Article_Code),
b AS (
  SELECT pm.*, fs.first_sale_gmg, plc.plc_code, plc.plc_desc, plc.otb_st_target,
         pm.season_tag IN ({CORE_TAGS}) AS is_core,
         CASE WHEN pm.season_tag LIKE 'SP%' THEN 1 WHEN pm.season_tag LIKE 'SU%' THEN 4
              WHEN pm.season_tag LIKE 'FA%' THEN 7 WHEN pm.season_tag LIKE 'HO%' THEN 10 END AS start_month
  FROM pm LEFT JOIN fs ON fs.generic_article = pm.generic_article LEFT JOIN plc ON plc.generic_article = pm.generic_article
),
c AS (
  SELECT b.*,
         CASE WHEN start_month IS NOT NULL AND season_year RLIKE '^[0-9]{{4}}$'
              THEN make_date(CAST(season_year AS INT), start_month, 1) END AS season_start
  FROM b
),
-- Launch date (business 17 Dec, A-18). Per style-colour, a NEW LIFE FOR EACH SEASON it is listed in:
--   season intro = the latest Retail Intro Date that has passed (TRASIX season files, cfg_article_launch_trasix, one row per
--                  article and season; keyed on the style-colour without its 2-letter brand prefix)
--   launch date  = the LATER of that season intro and the style-colour's first receipt at any store of the run (DCs do
--                  not count). Old stock already in stores -> the life starts on the intro date.
--   not in the files, or listed only for a future season while the stock is long in stores -> first store receipt.
--   listed only for a future season and received at most {EARLY_DAYS} days before it (or not yet) -> waits for that intro date.
-- Stop-gap until the SAP article master holds the launch date (TECH_DEBT TD-17).
allsz AS (SELECT MATERIAL AS article_code, MAX(COALESCE(NULLIF(TRIM(RT_CONFMAT), ''), MATERIAL)) AS generic_article
          FROM {PM} GROUP BY MATERIAL),
sgrn AS (SELECT z.generic_article, MIN(to_date(g.First_GRN_Date)) AS first_grn_store
         FROM prod_mena.gold.sports_store_and_warehouse_grn_dates g JOIN allsz z ON z.article_code = g.Material
         WHERE CAST(g.Location AS STRING) IN (SELECT store_code FROM {FQ}.cfg_store_tier)
           AND z.generic_article IN (SELECT generic_article FROM pm)
         GROUP BY z.generic_article),
tx AS (SELECT article_number, MIN(retail_intro_date) AS intro_first, COUNT(DISTINCT season) AS seasons_listed,
              MAX(CASE WHEN retail_intro_date <= DATE'{AS_OF}' THEN retail_intro_date END) AS intro_cur,
              MAX_BY(season, CASE WHEN retail_intro_date <= DATE'{AS_OF}' THEN retail_intro_date END) AS season_cur,
              MIN(CASE WHEN retail_intro_date > DATE'{AS_OF}' THEN retail_intro_date END) AS intro_next
       FROM {FQ}.cfg_article_launch_trasix GROUP BY article_number),
l0 AS (SELECT c.*, sg.first_grn_store, tx.intro_first AS retail_intro_first, tx.intro_next AS retail_intro_next,
              COALESCE(tx.seasons_listed, 0) AS seasons_listed,
              CASE WHEN tx.intro_cur IS NOT NULL THEN tx.intro_cur
                   WHEN tx.intro_next IS NOT NULL AND (sg.first_grn_store IS NULL OR sg.first_grn_store >= date_sub(tx.intro_next, {EARLY_DAYS}))
                   THEN tx.intro_next END AS retail_intro_date,       -- intro date of the life the article is in (or waiting for)
              CASE WHEN tx.intro_cur IS NOT NULL THEN tx.season_cur END AS launch_season,
              CASE WHEN c.orig_season LIKE 'SP%' THEN 1 WHEN c.orig_season LIKE 'SU%' THEN 4 WHEN c.orig_season LIKE 'FA%' THEN 7
                   WHEN c.orig_season LIKE 'HO%' THEN 10 END AS orig_month
       FROM c LEFT JOIN tx ON tx.article_number = substr(c.generic_article, 3)
       LEFT JOIN sgrn sg ON sg.generic_article = c.generic_article),
l AS (SELECT l0.* EXCEPT (orig_month),
             GREATEST(COALESCE(retail_intro_date, first_grn_store), COALESCE(first_grn_store, retail_intro_date)) AS launch_date,
             -- carried over: a carry-forward tag, listed in more than one season, or the SAP season is later than the original one
             (season_tag LIKE '%CF' OR seasons_listed > 1
              OR (season_start IS NOT NULL AND orig_month IS NOT NULL AND orig_year RLIKE '^[0-9]{{4}}$'
                  AND make_date(CAST(orig_year AS INT), orig_month, 1) < season_start)) AS is_carry_over
      FROM l0)
SELECT c.*,
       CASE WHEN retail_intro_date IS NULL AND first_grn_store IS NULL THEN NULL
            WHEN first_grn_store IS NULL THEN 'RETAIL_INTRO_ONLY' WHEN retail_intro_date IS NULL THEN 'STORE_GRN_ONLY'
            WHEN retail_intro_date >= first_grn_store THEN 'RETAIL_INTRO' ELSE 'STORE_GRN' END AS launch_source,
       GREATEST(FLOOR(months_between(DATE'{AS_OF}', launch_date)), 0) AS age_months_launch,
       LEAST(COALESCE(season_start, first_sale_gmg), COALESCE(first_sale_gmg, season_start)) AS age_from,
       FLOOR(months_between(DATE'{AS_OF}', LEAST(COALESCE(season_start, first_sale_gmg), COALESCE(first_sale_gmg, season_start)))) AS age_months,
       CASE WHEN is_core THEN 'CORE (exempt)'
            WHEN COALESCE(season_start, first_sale_gmg) IS NULL THEN 'UNKNOWN'
            WHEN months_between(DATE'{AS_OF}', LEAST(COALESCE(season_start, first_sale_gmg), COALESCE(first_sale_gmg, season_start))) <= 6 THEN '0-6m'
            WHEN months_between(DATE'{AS_OF}', LEAST(COALESCE(season_start, first_sale_gmg), COALESCE(first_sale_gmg, season_start))) <= 9 THEN '6-9m'
            WHEN months_between(DATE'{AS_OF}', LEAST(COALESCE(season_start, first_sale_gmg), COALESCE(first_sale_gmg, season_start))) <= 18 THEN '9-18m'
            ELSE '18m+' END AS age_band,
       TRY_CAST(NULLIF(regexp_extract(COALESCE(plc_desc, ''), '([0-9]+) MONTHS', 1), '') AS INT) AS plc_months,
       DATE'{AS_OF}' AS as_of_date
FROM l AS c
""")
display(spark.sql(f"""SELECT age_band, COUNT(*) articles FROM {FQ}.article_age GROUP BY 1 ORDER BY 1"""))

# COMMAND ----------
# Capacity utilisation per store x division (R-18), formula of 17 Dec:
#     units counted = ATP on hand + in transit - stock SAP already marks for pull-out (APO)
# worked out twice: in units (`units_net` vs the file's Total Quantity -> `util_pct`, `capacity_band`) and in options
# (`options_net` = style-colours with units counted > 0, vs the file's Option Count -> `util_options_pct`).
# The band, and so the block in 03, stays on UNITS; the option % is a measure only.
#   ATP on hand  = `effective_stock` (SL01, snapshot of 01)
#   in transit   = `store_intransit`, every size, including sizes the store has no ATP row for yet
#   APO marked   = ATP rows with `apo_recieving_site` <> '#', same snapshot (switch CAPACITY_NET_OF_SAP_APO, default Y)
# `units_held` keeps its earlier meaning (ATP + in transit on ATP rows, gross) because 09 reads it.
# EQUIPMENT counts as ACCESSORIES (the capacity file has three divisions). Band: OK <= 100%, 100-soft, soft-hard, above hard.
# Stores in CAPACITY_STOP_PCT_BY_STORE use their own stop in place of both the soft and the hard % (`stop_override_pct`).
APO_QTY = "COALESCE(a.apo_qty, 0)" if CAP_NET_APO else "0"
NIKE_IT = (f"AND i.article_code IN (SELECT article_code FROM {FQ}.run_nike_articles)"
           if br.get("NIKE_BRANDS_ONLY", "N").strip().upper() == "Y" else "")
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.store_capacity_util AS
WITH div AS (SELECT MATERIAL AS article_code, MAX(RT_CONFMAT) AS generic_article,
                    CASE WHEN UPPER(TRIM(MAX(`/BIC/ZRWGH2_T`))) = 'EQUIPMENT' THEN 'ACCESSORIES'
                         ELSE UPPER(TRIM(MAX(`/BIC/ZRWGH2_T`))) END AS division
             FROM {PM} WHERE MATERIAL IN (SELECT article_code FROM {FQ}.effective_stock
                                          UNION SELECT article_code FROM {FQ}.store_intransit WHERE intransit_qty > 0)
             GROUP BY MATERIAL),
apo AS (SELECT a.site_code AS store_id, a.article_code, SUM(a.atp_qty) AS apo_qty   -- already in SAP for pull-out
        FROM sap_gmg_datalake.bronze.atp_detail a
        WHERE a.storage_location = 'SL01' AND a.apo_recieving_site <> '#'
          AND a.c_file_date = (SELECT MAX(c_file_date) FROM sap_gmg_datalake.bronze.atp_detail
                               WHERE c_file_date <= DATE'{ATP_AS_OF}')
        GROUP BY a.site_code, a.article_code),
base AS (SELECT e.store_id, e.article_code, e.generic_article, e.effective_stock AS atp,
                COALESCE(e.intransit_qty, 0) AS it, 1 AS has_atp_row
         FROM {FQ}.effective_stock e
         UNION ALL   -- in transit on a size the store has no ATP row for
         SELECT i.store_id, i.article_code, CAST(NULL AS STRING), 0, i.intransit_qty, 0
         FROM {FQ}.store_intransit i
         LEFT ANTI JOIN {FQ}.effective_stock e ON e.store_id = i.store_id AND e.article_code = i.article_code
         WHERE i.intransit_qty > 0 {NIKE_IT}),
art AS (SELECT b.store_id, d.division, COALESCE(b.generic_article, d.generic_article) AS generic_article,
               b.atp, b.it, b.has_atp_row, LEAST(GREATEST({APO_QTY}, 0), GREATEST(b.atp, 0)) AS apo
        FROM base b JOIN div d ON d.article_code = b.article_code
        LEFT JOIN apo a ON a.store_id = b.store_id AND a.article_code = b.article_code),
sty AS (SELECT store_id, division, generic_article, SUM(atp) AS atp, SUM(it) AS it, SUM(apo) AS apo,
               SUM(CASE WHEN has_atp_row = 1 THEN atp + it ELSE 0 END) AS held_gross,
               MAX(CASE WHEN atp > 0 THEN 1 ELSE 0 END) AS has_stock
        FROM art GROUP BY 1, 2, 3),
u AS (SELECT store_id, division, SUM(held_gross) AS units_held, SUM(atp) AS atp_units, SUM(it) AS intransit_units,
             SUM(apo) AS sap_apo_units, SUM(atp + it - apo) AS units_net,
             COUNT(DISTINCT CASE WHEN has_stock = 1 THEN generic_article END) AS styles_held,
             COUNT(DISTINCT CASE WHEN atp + it - apo > 0 THEN generic_article END) AS options_net
      FROM sty GROUP BY 1, 2)
SELECT t.store_code AS store_id, t.store_name, t.country_iso AS country, t.tier, c.division,
       c.units AS capacity_units, c.options AS capacity_options,
       COALESCE(u.units_held, 0) AS units_held, COALESCE(u.styles_held, 0) AS styles_held,
       ROUND(100 * COALESCE(u.units_net, 0) / NULLIF(c.units, 0), 1) AS util_pct,
       CASE WHEN c.units IS NULL OR c.units = 0 THEN 'NO_CAPACITY'
            WHEN COALESCE(u.units_net, 0) <= c.units THEN 'WITHIN'
            WHEN COALESCE(u.units_net, 0) <= c.units * COALESCE({STOP_OVR}, {SOFT}) / 100 THEN 'OVER_100'
            WHEN COALESCE(u.units_net, 0) <= c.units * COALESCE({STOP_OVR}, {HARD}) / 100 THEN 'OVER_SOFT'
            ELSE 'OVER_HARD' END AS capacity_band,
       DATE'{AS_OF}' AS as_of_date,
       COALESCE(u.atp_units, 0) AS atp_units, COALESCE(u.intransit_units, 0) AS intransit_units,
       COALESCE(u.sap_apo_units, 0) AS sap_apo_units, COALESCE(u.units_net, 0) AS units_net,
       COALESCE(u.options_net, 0) AS options_net,
       ROUND(100 * COALESCE(u.options_net, 0) / NULLIF(c.options, 0), 1) AS util_options_pct,
       {STOP_OVR} AS stop_override_pct
FROM {FQ}.cfg_store_tier t
JOIN {FQ}.cfg_store_capacity c ON c.store_code = t.store_code
LEFT JOIN u ON u.store_id = t.store_code AND u.division = c.division
""")
display(spark.sql(f"""SELECT division, capacity_band, COUNT(*) stores, SUM(units_held) units FROM {FQ}.store_capacity_util
                      GROUP BY 1, 2 ORDER BY 1, 2"""))

# COMMAND ----------
# Invariants: one row per key; every store in the run has a tier.
dups = spark.sql(f"""SELECT (SELECT COUNT(*) FROM (SELECT store_id, generic_article FROM {FQ}.style_sell_through GROUP BY 1, 2 HAVING COUNT(*) > 1))
                          + (SELECT COUNT(*) FROM (SELECT article_code FROM {FQ}.article_age GROUP BY 1 HAVING COUNT(*) > 1))
                          + (SELECT COUNT(*) FROM (SELECT store_id, division FROM {FQ}.store_capacity_util GROUP BY 1, 2 HAVING COUNT(*) > 1)) AS n""").first()["n"]
untiered = spark.sql(f"""SELECT COUNT(DISTINCT store_id) n FROM {FQ}.effective_stock
                         WHERE store_id NOT IN (SELECT store_code FROM {FQ}.cfg_store_tier)""").first()["n"]
if dups or untiered:
    raise ValueError(f"01b invariants failed: duplicate keys={dups}, stores without a tier={untiered}")
print("01b invariants OK")
