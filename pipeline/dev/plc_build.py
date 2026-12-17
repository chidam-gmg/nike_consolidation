"""Article life-cycle scorecard (dev only). Builds the plc_* tables that the dev app's Sell-through tab reads.

Read-only on the engine: it reads the dev engine's tables and history, and never writes to them. Sell-through is READ from
the sell-through pipeline's own tables (bu_region_level_sell_through_v1), never recomputed here.
Run:  python pipeline/dev/plc_build.py            (from the project root, venv active)
"""
import os, sys
sys.path.insert(0, os.path.dirname(__file__)); import sq

S    = "sports_analytics_test.nike_consolidation_dev"
STT  = "project_mang_analytics.dev_test.bu_region_level_sell_through_v1"      # article x BU x country (received sell-through)
PLC  = "project_mang_analytics.dev_test.article_sell_through_target"          # life (3 / 6 months ...) and target per article
PM   = "prod_mena.gold.mena_sports_product_master_view"
GRN  = "prod_mena.gold.sports_store_and_warehouse_grn_dates"
SALE = "sap_gmg_datalake.silver.fct_sap_sales_detail_v"
AGG  = "project_mang_analytics.dev_test.article_aggregated_data"               # sell-through pipeline base: article x date x site x BU x region (read only)
SPLIT = "project_mang_analytics.dev_test.WareHouse_SOH_Split_All_BU_Region"    # monthly split of shared warehouse stock by BU (read only)
MDT  = "project_mang_analytics.dev_test.retail_markdown_table"                 # every retail sale with its markdown % (pricing team's daily job, read only)
WH_BU, OUTLET_BU, OUTLET_FEEDER_BU = "COMMON_WH", "FOL_RTL", "NIKE_RTL"        # outlet receipts are charged to the Nike stores BU for now
SCORE_BU = "NIKE_RTL"                    # the BU the scorecard judges (Nike stores); other BUs are in plc_life_sell_through
CURVE_MIN_UNITS, CURVE_MIN_ARTICLES = 30, 100   # reference curve: articles with fewer units are left out; a division needs this many articles
# Margin test (A-21): what a unit earns at the outlet, and what an action costs
OUTLET_MIN_UNITS, OUTLET_MIN_ARTICLES = 5, 30   # an article's own outlet price needs this many units; a division ratio this many articles
OUTLET_DEFAULT_RATIO = 0.35                     # outlet price as a share of the full-price store price when nothing else is known
OUTLET_LEGS = 2                                 # a unit reaches the outlet through the DC: two movements
# Decision points (A-22): when each lever opens and closes in a life. Weeks.
READ_WEEK = 3            # first read: before it the article is in "Launch" and only DC replenishment runs
MARKDOWN_FROM_WEEK = 4   # a markdown can be flagged from here
MOVE_LEAD, MOVE_MIN_SELL = 1, 2       # a moved unit needs a week to arrive and at least two weeks to sell: moves and DC pushes close with under 3 weeks left
EXPAND_LEAD, EXPAND_MIN_SELL = 2, 4   # a new store needs two weeks to be set up and four to sell: wider placement closes with under 6 weeks left
OPEN_WEEKS = 8           # planning horizon for stock sent to a store; also used when the article is listed again next season (its life rolls on)
# Price response (A-23): markdown steps measured on our own history
PR_START = "2024-12-30"                 # a Monday; steps are measured from here
PR_CURRENCIES = "'AED', 'SAR', 'QAR'"   # countries whose markdown % is reliable in the source (Egypt, Kuwait, Bahrain and Oman are not)
PR_MD_CAP, PR_MIN_UNITS, PR_MIN_STEPS = 80, 8, 30   # a sale above this markdown is treated as a data error; units in the 4 weeks before; steps a cell needs
PR_MIN_COVER = 8                        # weeks of store stock at the step for it to count in the summary
PR_MAX_STALE_DAYS = 10                  # the markdown history may lag this many days; older than that, keep the last measurement
PR_MIN_CAT_STEPS = 120                  # steps a business category needs for its own factor
# Recommended markdown depth (A-24)
MD_MAX_TOTAL = 70                       # a recommended step never takes the total markdown above this
MD_MIN_GAIN_AED = 250                   # a markdown is recommended only when it earns at least this much more margin for the article and country
DEFAULT_LIFE_WEEKS, DEFAULT_TARGET, DECAY = 13, 0.75, 0.85
EXPAND_HAIRCUT = 0.5      # a store new to an article is assumed to sell it at half the pace of the stores that carry it (assumption)                    # business 16 Dec: missing life = 3 months, 75%

def q(sql): return sq.sql(sql)
_cfg = dict(q(f"SELECT param_name, param_value FROM {S}.run_config")[1])
AS_OF = _cfg["AS_OF_DATE"]
MOVE_COST = float(_cfg.get("MOVEMENT_COST_PER_UNIT", 5.0))     # AED per unit per movement, the engine's own setting

CTES = f"""
reg AS (SELECT * FROM VALUES ('UAE','AE'),('KSA','SA'),('QTR','QA'),('KWT','KW'),('OMN','OM'),('BAH','BH'),('EGY','EG') AS t(region, country)),
pm AS (SELECT p.MATERIAL AS article_code, MAX(COALESCE(NULLIF(TRIM(p.RT_CONFMAT), ''), p.MATERIAL)) AS generic_article,
              MAX(UPPER(TRIM(p.`/BIC/ZRWGH2_T`))) AS division,
              MAX(UPPER(TRIM(p.CM_CDT3_TXTMD))) AS ah2,                       -- product sub-category (TEES, HOODIES, SANDALS ...), the engine's AH2
              MAX(UPPER(TRIM(cc.business_category))) AS business_category     -- NSW MENS, RUNNING WOMENS ... (business converter, as in 09b)
       FROM {PM} p LEFT JOIN {S}.cfg_category_converter cc
         ON UPPER(cc.converter_key) = UPPER(CONCAT(COALESCE(p.RF_BNDID, ''), COALESCE(p.`/BIC/ZRWGH3_T`, ''), COALESCE(p.`/BIC/ZCHWGH5`, ''), COALESCE(p.`/BIC/ZRWGH2_T`, '')))
       GROUP BY p.MATERIAL),
gen AS (SELECT generic_article, MAX(division) division, MAX(ah2) ah2, MAX(business_category) business_category FROM pm GROUP BY 1),
tier AS (SELECT store_code AS store_id, country_iso AS country, CAST(tier AS INT) tier, store_name FROM {S}.cfg_store_tier),
plc AS (SELECT Article_Code AS generic_article, MAX(updated_PLC) plc_code, MAX(PLC_Description) plc_desc, MAX(OTB_Target_Percentage) target FROM {PLC} GROUP BY 1)
"""

def build_curve():
    """Reference sales curve (rulebook A-20): the share of a life's sales that has come by each 13th of the life, per
    division. Measured on new (not carry-over, not core) 3-month articles whose 13 weeks ended within the last year, from
    full-price Nike stores. Longer lives use the same curve at the same fraction of their life. step 0 = 0, step 13 = 1."""
    q(f"""CREATE OR REPLACE TABLE {S}.plc_reference_curve AS
WITH {CTES},
a AS (SELECT generic_article, MAX(launch_date) launch FROM {S}.article_age
      WHERE NOT COALESCE(is_core, FALSE) AND NOT COALESCE(is_carry_over, FALSE) AND launch_source IN ('RETAIL_INTRO', 'STORE_GRN')
        AND COALESCE(plc_months, 3) = 3
      GROUP BY 1 HAVING MAX(launch_date) BETWEEN date_sub(DATE'{AS_OF}', 91 + 365) AND date_sub(DATE'{AS_OF}', 91)),
w AS (SELECT a.generic_article, CASE WHEN MAX(p.division) = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE MAX(p.division) END division,
             CAST(FLOOR(datediff(f.txn_date, a.launch) / 7) AS INT) + 1 step, SUM(f.txn_qty) u
      FROM {SALE} f JOIN pm p ON p.article_code = f.variant_article_code JOIN a ON a.generic_article = p.generic_article
      JOIN tier t ON t.store_id = f.site_code AND t.tier IN (1, 2)
      WHERE f.distr_channel = '10' AND f.txn_date >= a.launch AND f.txn_date < date_add(a.launch, 91) GROUP BY 1, 3),
ok AS (SELECT generic_article FROM w GROUP BY 1 HAVING SUM(u) >= {CURVE_MIN_UNITS}),
d AS (SELECT division, step, SUM(u) u, COUNT(DISTINCT generic_article) n FROM w WHERE generic_article IN (SELECT generic_article FROM ok) GROUP BY 1, 2
      UNION ALL SELECT 'ALL', step, SUM(u), COUNT(DISTINCT generic_article) FROM w WHERE generic_article IN (SELECT generic_article FROM ok) GROUP BY 2),
s AS (SELECT x.division, g.step, COALESCE(d.u, 0) u, x.articles, x.tot
      FROM (SELECT division, SUM(u) tot, MAX(n) articles FROM d GROUP BY 1 HAVING MAX(n) >= {CURVE_MIN_ARTICLES} AND SUM(u) > 0) x
      CROSS JOIN (SELECT explode(sequence(0, 13)) step) g LEFT JOIN d ON d.division = x.division AND d.step = g.step)
SELECT division, 13 life_weeks, step, ROUND(GREATEST(u, 0) / tot, 4) step_share,
       ROUND(SUM(GREATEST(u, 0)) OVER (PARTITION BY division ORDER BY step) / SUM(GREATEST(u, 0)) OVER (PARTITION BY division), 4) cum_share,
       articles, DATE'{AS_OF}' as_of_date, current_timestamp() built_at
FROM s""")


def build_outlet():
    """What a unit earns at the factory outlet (rulebook A-21), for the margin test. Two tables, read-only sources.
    plc_outlet_value: per article x country, the list price (ORP) and the net price it sold for in the last 12 months in
    the scored BU's stores and in the outlet (net of VAT, AED; a price needs OUTLET_MIN_UNITS units).
    plc_outlet_ratio: per division and country (and all countries), the net price as a share of the list price, in the
    outlet and in the scored BU's stores. An article that has not been to the outlet is valued at its list price x the
    outlet's share: articles reach the outlet late and cheap, so comparing with their own full-price history would flatter it."""
    q(f"""CREATE OR REPLACE TABLE {S}.plc_outlet_value AS
WITH {CTES},
x AS (SELECT a.Article_Code generic_article, r.country, a.Sell_Through_BU bu, SUM(a.Net_Sold_Qty) u, SUM(a.Net_Sales_Value_without_VAT_AED) v,
             SUM(CASE WHEN a.Unit_ORP_AED > 0 THEN a.Net_Sold_Qty * a.Unit_ORP_AED END) list_value,
             SUM(CASE WHEN a.Unit_ORP_AED > 0 THEN a.Net_Sales_Value_without_VAT_AED END) v_listed
      FROM {AGG} a JOIN reg r ON r.region = a.Sell_Through_Region
      WHERE a.Date > CAST(date_sub(DATE'{AS_OF}', 365) AS STRING) AND a.Date <= '{AS_OF}' AND a.Sell_Through_BU IN ('{SCORE_BU}', '{OUTLET_BU}')
        AND a.Net_Sold_Qty <> 0 AND a.Article_Code IN (SELECT generic_article FROM {S}.article_age)
      GROUP BY 1, 2, 3),
s AS (SELECT generic_article, country,
             SUM(CASE WHEN bu = '{SCORE_BU}' THEN u ELSE 0 END) fp_units,
             MAX(CASE WHEN bu = '{SCORE_BU}' AND u >= {OUTLET_MIN_UNITS} AND v > 0 THEN v / u END) fp_price_u,
             SUM(CASE WHEN bu = '{SCORE_BU}' THEN list_value END) fp_list_value, SUM(CASE WHEN bu = '{SCORE_BU}' THEN v_listed END) fp_sales_listed,
             SUM(CASE WHEN bu = '{OUTLET_BU}' THEN u ELSE 0 END) outlet_units,
             MAX(CASE WHEN bu = '{OUTLET_BU}' AND u >= {OUTLET_MIN_UNITS} AND v > 0 THEN v / u END) outlet_price_u,
             SUM(CASE WHEN bu = '{OUTLET_BU}' THEN list_value END) outlet_list_value, SUM(CASE WHEN bu = '{OUTLET_BU}' THEN v_listed END) outlet_sales_listed
      FROM x GROUP BY 1, 2),
lp AS (SELECT a.Article_Code generic_article, r.country, MAX(a.Unit_ORP_AED) list_price_u     -- today's list price, from the last 60 days
       FROM {AGG} a JOIN reg r ON r.region = a.Sell_Through_Region
       WHERE a.Date > CAST(date_sub(DATE'{AS_OF}', 60) AS STRING) AND a.Date <= '{AS_OF}' AND a.Unit_ORP_AED > 0 AND a.Sell_Through_BU = '{SCORE_BU}'
         AND a.Article_Code IN (SELECT generic_article FROM {S}.article_age)
       GROUP BY 1, 2),
k AS (SELECT generic_article, country FROM s UNION SELECT generic_article, country FROM lp)
SELECT k.generic_article, k.country, CASE WHEN g.division = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE g.division END division,
       lp.list_price_u, COALESCE(s.fp_units, 0) fp_units, s.fp_price_u, COALESCE(s.outlet_units, 0) outlet_units, s.outlet_price_u,
       s.fp_list_value, s.fp_sales_listed, s.outlet_list_value, s.outlet_sales_listed, DATE'{AS_OF}' as_of_date
FROM k LEFT JOIN s ON s.generic_article = k.generic_article AND s.country = k.country
LEFT JOIN lp ON lp.generic_article = k.generic_article AND lp.country = k.country
LEFT JOIN gen g ON g.generic_article = k.generic_article""")
    q(f"""CREATE OR REPLACE TABLE {S}.plc_outlet_ratio AS
WITH b AS (SELECT * FROM {S}.plc_outlet_value WHERE division IS NOT NULL),
r AS (SELECT country, division, SUM(outlet_sales_listed) / NULLIF(SUM(outlet_list_value), 0) outlet_to_list, SUM(fp_sales_listed) / NULLIF(SUM(fp_list_value), 0) fp_to_list,
             SUM(CASE WHEN outlet_list_value > 0 THEN 1 ELSE 0 END) outlet_articles, SUM(outlet_units) outlet_units FROM b GROUP BY 1, 2
      UNION ALL
      SELECT 'ALL', division, SUM(outlet_sales_listed) / NULLIF(SUM(outlet_list_value), 0), SUM(fp_sales_listed) / NULLIF(SUM(fp_list_value), 0),
             SUM(CASE WHEN outlet_list_value > 0 THEN 1 ELSE 0 END), SUM(outlet_units) FROM b GROUP BY 2)
SELECT *, DATE'{AS_OF}' as_of_date FROM r WHERE outlet_articles >= {OUTLET_MIN_ARTICLES} AND outlet_to_list > 0""")


def build_country():
    q(f"""CREATE OR REPLACE TABLE {S}.plc_article_country AS
WITH {CTES},
st AS (SELECT r.country, b.Article_Code AS generic_article, MAX(b.product_title) product_title, MAX(b.gender) gender, MAX(b.level2) category,
         MAX(b.corrected_season) season, SUM(b.Net_Sold_Qty) sold, SUM(b.OBR_Delivered_Qty) delivered, SUM(b.OBR_Total_Qty) ordered,
         MAX(b.Received_Sell_Through) st_received, SUM(b.Net_Sales_Value_without_VAT_AED) net_sales_aed, SUM(b.Margin_Value_AED) margin_aed,
         MAX(b.Last_SOH_Date) st_as_of
       FROM {STT} b JOIN reg r ON r.region = b.Sell_Through_Region WHERE b.Sell_Through_BU = 'NIKE_RTL' GROUP BY 1, 2),
sst AS (SELECT country, generic_article, SUM(net_sold) store_sold, SUM(opening_qty + received_qty) store_base   -- store-level reading (same pipeline), the fallback
        FROM {S}.style_sell_through WHERE net_sold IS NOT NULL GROUP BY 1, 2),
stk AS (SELECT e.country, e.generic_article,
          SUM(CASE WHEN t.tier IN (1, 2) THEN e.effective_stock ELSE 0 END) store_stock,
          SUM(CASE WHEN t.tier = 3 THEN e.effective_stock ELSE 0 END) fol_stock,
          COUNT(DISTINCT CASE WHEN t.tier IN (1, 2) AND e.effective_stock > 0 THEN e.store_id END) stores_with_stock,
          MAX(e.unit_cost_aed) unit_cost_aed
        FROM {S}.effective_stock e LEFT JOIN tier t ON t.store_id = e.store_id GROUP BY 1, 2),
dc AS (SELECT d.country, p.generic_article, SUM(s.pool_atp) dc_stock,
              SUM(CASE WHEN d.pool_id <> 'HUB' THEN s.pool_atp ELSE 0 END) dc_stock_own, SUM(CASE WHEN d.pool_id = 'HUB' THEN s.pool_atp ELSE 0 END) dc_stock_hub
       FROM (SELECT DISTINCT country, pool_id FROM {S}.cfg_replen_dc) d JOIN {S}.dc_pool_stock s ON s.pool_id = d.pool_id
       JOIN pm p ON p.article_code = s.article_code GROUP BY 1, 2),
grn AS (SELECT t.country, p.generic_article, MIN(CASE WHEN t.tier IN (1, 2) THEN to_date(g.First_GRN_Date) END) launch_fp, MIN(to_date(g.First_GRN_Date)) launch_any
        FROM {GRN} g JOIN tier t ON t.store_id = CAST(g.Location AS STRING) JOIN pm p ON p.article_code = g.Material GROUP BY 1, 2),
sal AS (SELECT t.country, p.generic_article, CAST(FLOOR(datediff(DATE'{AS_OF}', f.txn_date) / 7) AS INT) k, SUM(f.txn_qty) u
        FROM {SALE} f JOIN tier t ON t.store_id = f.site_code AND t.tier IN (1, 2) JOIN pm p ON p.article_code = f.variant_article_code
        LEFT JOIN (SELECT generic_article, MAX(launch_date) launch FROM {S}.article_age GROUP BY 1) la ON la.generic_article = p.generic_article
        WHERE f.distr_channel = '10' AND f.txn_date > date_sub(DATE'{AS_OF}', 91) AND f.txn_date <= DATE'{AS_OF}'
          AND f.txn_date >= COALESCE(la.launch, DATE'1900-01-01')      -- sales of this life only (a carry-over's earlier seasons do not set its pace)
        GROUP BY 1, 2, 3),
rate AS (SELECT country, generic_article, SUM(CASE WHEN k < 4 THEN u ELSE 0 END) sold_4wk, SUM(u) sold_13wk, SUM(POW({DECAY}, k) * u) wu FROM sal GROUP BY 1, 2),
uni AS (SELECT country, generic_article FROM stk WHERE store_stock + fol_stock > 0
        UNION SELECT d.country, d.generic_article FROM dc d JOIN st ON st.country = d.country AND st.generic_article = d.generic_article WHERE d.dc_stock > 0),
b AS (SELECT u.country, u.generic_article, st.product_title, g.division, COALESCE(g.business_category, 'NOT MAPPED') business_category, COALESCE(g.ah2, 'NOT MAPPED') ah2,
        st.gender, st.category, COALESCE(st.season, aa.season) season,
        COALESCE(p.plc_desc, '3 MONTHS (assumed)') plc_desc,
        CASE p.plc_code WHEN '0001' THEN 13 WHEN '0002' THEN 26 WHEN '0004' THEN 39 WHEN '0005' THEN 52 WHEN '0006' THEN 78 WHEN '0003' THEN NULL ELSE {DEFAULT_LIFE_WEEKS} END life_weeks,
        CASE WHEN p.plc_code = '0003' THEN 1 ELSE 0 END long_life,
        COALESCE(p.target, {DEFAULT_TARGET}) target, COALESCE(gr.launch_fp, gr.launch_any) first_receipt,
        aa.retail_intro_date, aa.first_grn_store, aa.launch_article, aa.launch_season, aa.next_season_intro, COALESCE(aa.is_carry_over, FALSE) is_carry_over,
        CASE WHEN COALESCE(st.season, aa.season) LIKE 'CORE%' OR aa.is_core THEN 1 ELSE 0 END is_core,
        COALESCE(CASE WHEN st.season RLIKE '^(SP|SU|FA|HO)[A-Z]{{2}}-[0-9]{{4}}$' THEN make_date(CAST(RIGHT(st.season, 4) AS INT), CASE LEFT(st.season, 2) WHEN 'SP' THEN 1 WHEN 'SU' THEN 4 WHEN 'FA' THEN 7 ELSE 10 END, 1) END, aa.season_start) season_start,
        st.sold sold_country_table, st.delivered delivered_country_table, st.ordered, st.st_received, st.net_sales_aed, st.margin_aed, st.st_as_of,
        -- Since 18 Dec the scorecard judges on the sell-through per life of the Nike stores BU (plc_life_sell_through, A-19):
        -- sold = sold in the life, delivered = what the BU had available in the life (sold + on hand + sent to the outlet).
        CASE WHEN lf.base_units >= 5 AND lf.life_sell_through IS NOT NULL THEN 'Life, by BU' END st_source,
        CASE WHEN lf.base_units >= 5 AND lf.life_sell_through IS NOT NULL THEN lf.sold_life END sold,
        CASE WHEN lf.base_units >= 5 AND lf.life_sell_through IS NOT NULL THEN lf.base_units END delivered,
        CASE WHEN lf.base_units >= 5 AND lf.life_sell_through IS NOT NULL THEN lf.life_sell_through END st_now,
        lf.on_hand_now life_on_hand, lf.wh_share_now life_dc_share, lf.outlet_in_life, lf.net_sales_life_aed,
        CASE WHEN st.delivered >= 5 AND st.st_received <= 1 THEN st.st_received WHEN ss.store_base >= 5 THEN ss.store_sold / ss.store_base END st_email,   -- the e-mail's reading, for comparison
        COALESCE(k.store_stock, 0) store_stock, COALESCE(k.fol_stock, 0) fol_stock, COALESCE(k.stores_with_stock, 0) stores_with_stock, k.unit_cost_aed,
        COALESCE(d.dc_stock, 0) dc_stock, COALESCE(d.dc_stock_own, 0) dc_stock_own, COALESCE(d.dc_stock_hub, 0) dc_stock_hub, COALESCE(r.sold_4wk, 0) sold_4wk, COALESCE(r.sold_13wk, 0) sold_13wk, COALESCE(r.wu, 0) wu
      FROM uni u LEFT JOIN st ON st.country = u.country AND st.generic_article = u.generic_article
      LEFT JOIN (SELECT generic_article, MAX(season_start) season_start, MAX(CONCAT(season_tag, '-', season_year)) season, MAX(is_core) is_core,
                        MAX(retail_intro_date) retail_intro_date, MAX(first_grn_store) first_grn_store, MAX(launch_date) launch_article,
                        MAX(launch_season) launch_season, MAX(retail_intro_next) next_season_intro, MAX(is_carry_over) is_carry_over FROM {S}.article_age GROUP BY 1) aa ON aa.generic_article = u.generic_article
      LEFT JOIN plc p ON p.generic_article = u.generic_article LEFT JOIN gen g ON g.generic_article = u.generic_article
      LEFT JOIN grn gr ON gr.country = u.country AND gr.generic_article = u.generic_article
      LEFT JOIN stk k ON k.country = u.country AND k.generic_article = u.generic_article
      LEFT JOIN dc d ON d.country = u.country AND d.generic_article = u.generic_article
      LEFT JOIN sst ss ON ss.country = u.country AND ss.generic_article = u.generic_article
      LEFT JOIN (SELECT country, generic_article, sold_life, base_units, on_hand_now, wh_share_now, outlet_in_life, life_sell_through, net_sales_life_aed
                 FROM {S}.plc_life_sell_through WHERE bu = '{SCORE_BU}') lf ON lf.country = u.country AND lf.generic_article = u.generic_article
      LEFT JOIN rate r ON r.country = u.country AND r.generic_article = u.generic_article),
-- Launch date (business 17 Dec): the article's own, = later of the current season's Retail Intro Date (TRASIX; a carry-over gets a new
-- life each season it is listed in) and first receipt at any store (01b article_age),
-- once the country has received it. No article launch date -> the earlier rule (country's first receipt, not before season start).
b2 AS (SELECT *, CASE WHEN first_receipt IS NOT NULL THEN COALESCE(launch_article, GREATEST(first_receipt, COALESCE(season_start, first_receipt))) END launch_date FROM b),
c AS (SELECT *, CASE WHEN launch_date IS NOT NULL THEN GREATEST(datediff(DATE'{AS_OF}', launch_date) / 7.0, 0) END weeks_live,   -- 0 while the intro date is still ahead
        GREATEST(wu, 0) / ((1 - POW({DECAY}, LEAST(13, GREATEST(1, CEIL(COALESCE(datediff(DATE'{AS_OF}', launch_date) / 7.0, 13)))))) / (1 - {DECAY})) rate_wk FROM b2),
-- Pace against the reference sales curve (A-20), not a straight line: the life is cut in 13 steps; curve_now = the share of
-- the life's sales expected by now, week_share_now = the share one week is worth at this point of the life.
cv AS (SELECT division, step, cum_share FROM {S}.plc_reference_curve),
c1 AS (SELECT c.*, LEAST(weeks_live / life_weeks, 1) * 13 pos,
              CASE WHEN division = 'EQUIPMENT' THEN 'ACCESSORIES' WHEN division IN (SELECT division FROM cv) THEN division ELSE 'ALL' END curve_division FROM c),
c2 AS (SELECT c1.*, COALESCE(lo.cum_share + (pos - FLOOR(pos)) * (hi.cum_share - lo.cum_share), LEAST(weeks_live / life_weeks, 1)) curve_now,
              COALESCE((hi.cum_share - lo.cum_share) * 13 / life_weeks, 1 / life_weeks) week_share_now
       FROM c1 LEFT JOIN cv lo ON lo.division = c1.curve_division AND lo.step = CAST(FLOOR(c1.pos) AS INT)
       LEFT JOIN cv hi ON hi.division = c1.curve_division AND hi.step = LEAST(CAST(FLOOR(c1.pos) AS INT) + 1, 13)),
d1 AS (SELECT * EXCEPT (pos), GREATEST(life_weeks - weeks_live, 0) weeks_left, target * curve_now target_to_date,
        COALESCE(life_on_hand, store_stock + dc_stock) available FROM c2),
-- units still expected to sell in the life: today's weekly rate carried along the curve's decline, never above a flat rate
d2 AS (SELECT *, CASE WHEN weeks_left > 0 AND week_share_now > 0 THEN LEAST(rate_wk * (1 - curve_now) / week_share_now, rate_wk * weeks_left) ELSE 0 END proj_units FROM d1),
e AS (SELECT *, CASE WHEN delivered > 0 THEN (sold + LEAST(proj_units, available)) / delivered END projected_st,
        CASE WHEN weeks_left > 0 THEN GREATEST(target * delivered - sold, 0) / weeks_left END needed_wk,
        CASE WHEN st_source IS NULL THEN 'No reliable sell-through' END st_note
      FROM d2)
SELECT *,
  CASE WHEN long_life = 1 OR is_core = 1 THEN 'Core or long life'
       WHEN launch_date IS NULL OR (store_stock = 0 AND COALESCE(sold, 0) <= 0 AND weeks_live IS NULL) THEN 'Not in stores yet'
       WHEN weeks_live < 3 THEN 'Launch' WHEN weeks_live <= life_weeks / 3.0 THEN 'Early life' WHEN weeks_live <= life_weeks * 2 / 3.0 THEN 'Mid life'
       WHEN weeks_live <= life_weeks THEN 'Late life' ELSE 'Life over' END stage,
  CASE WHEN long_life = 1 OR is_core = 1 THEN 'Core or long life'
       WHEN launch_date IS NULL THEN 'Not launched'
       WHEN st_note = 'No reliable sell-through' THEN 'No reading'
       WHEN weeks_live > life_weeks THEN CASE WHEN st_now >= target THEN 'Life over, target met' ELSE 'Life over, target missed' END
       WHEN st_now >= target THEN 'Target met' WHEN projected_st >= target THEN 'On pace'
       WHEN projected_st >= target - 0.10 THEN 'Slightly behind' ELSE 'Behind' END status,
  DATE'{AS_OF}' as_of_date, current_timestamp() built_at
FROM e""")

def build_life_st():
    """Sell-through per life, per article x BU x country (rulebook A-19). A separate table: the sell-through e-mail's own
    tables and job are only READ here, never changed.
        life sell-through = sold in the life / (sold in the life + on hand now + sent to the outlet in the life)
    'In the life' = since the article's launch date (01b article_age; a carry-over restarts each season). The base is what
    the BU had available to sell: leftover at the start + everything that reached it since, whoever ordered it. Stock passed
    to another full-price BU leaves the giver's base and joins the receiver's; stock that entered the outlet stays in the
    giver's base. Shared warehouse stock is given to BUs by the latest monthly split's shares; where the split gives nobody a
    share, by what each full-price BU sold and holds in the region."""
    q(f"""CREATE OR REPLACE TABLE {S}.plc_life_sell_through AS
WITH reg AS (SELECT * FROM VALUES ('UAE','AE'),('KSA','SA'),('QTR','QA'),('KWT','KW'),('OMN','OM'),('BAH','BH'),('EGY','EG') AS t(region, country)),
a AS (SELECT generic_article, MAX(launch_date) launch_date, MAX(launch_season) launch_season, MAX(COALESCE(is_carry_over, FALSE)) is_carry_over,
             MAX(retail_intro_next) next_season_intro, MAX(COALESCE(is_core, FALSE)) is_core
      FROM {S}.article_age WHERE launch_date IS NOT NULL GROUP BY 1 HAVING MAX(launch_date) <= DATE'{AS_OF}'),
sd AS (SELECT MAX(Date) stock_date FROM {AGG} WHERE Soh_Qty > 0),
f AS (   -- per article x BU x region: sales since launch, stock now, stock on the launch date
  SELECT x.Article_Code generic_article, x.Sell_Through_BU bu, x.Sell_Through_Region region,
         SUM(x.Net_Sold_Qty) sold_life,
         SUM(x.Net_Sales_Value_without_VAT_AED) net_sales_life_aed, SUM(x.Margin_Value_AED) margin_life_aed,
         -- a site showing negative stock for the article counts as 0 (the feed carries negatives, e.g. Al Khuwair 3213)
         SUM(CASE WHEN x.Date = sd.stock_date THEN GREATEST(x.Soh_Qty, 0) ELSE 0 END) stock_now,
         SUM(CASE WHEN x.Date = sd.stock_date THEN GREATEST(x.Intransit_Qty, 0) ELSE 0 END) in_transit_now,
         SUM(CASE WHEN x.Date = CAST(a.launch_date AS STRING) THEN GREATEST(x.Soh_Qty, 0) + GREATEST(x.Intransit_Qty, 0) ELSE 0 END) stock_at_launch
  FROM {AGG} x JOIN a ON a.generic_article = x.Article_Code CROSS JOIN sd
  WHERE x.Date >= CAST(a.launch_date AS STRING) AND x.Date <= sd.stock_date
  GROUP BY 1, 2, 3),
wh AS (SELECT generic_article, region, SUM(stock_now + in_transit_now) wh_now FROM f WHERE bu = '{WH_BU}' GROUP BY 1, 2),
fs AS (SELECT * FROM f WHERE bu RLIKE '(_RTL|_ECOM|_WSL)$'),
sp AS (   -- BU shares of the shared warehouse, latest monthly split; a negative share counts as 0
  SELECT Article_Code generic_article, Sell_Through_Region region, Sell_Through_BU bu, GREATEST(COALESCE(Final_Share, 0), 0) sh
  FROM {SPLIT} WHERE Start_Date = (SELECT MAX(Start_Date) FROM {SPLIT} WHERE Start_Date <= DATE'{AS_OF}')
    AND Sell_Through_BU RLIKE '(_RTL|_ECOM|_WSL)$' AND Article_Code IN (SELECT generic_article FROM a)),
k AS (   -- every BU that sold or holds the article in the region, plus BUs whose only stock is their warehouse share
  SELECT generic_article, region, bu FROM fs
  UNION SELECT s.generic_article, s.region, s.bu FROM sp s JOIN wh w ON w.generic_article = s.generic_article AND w.region = s.region
        WHERE s.sh > 0 AND w.wh_now > 0),
ol AS (   -- net units that entered the outlet's stores in the life: outlet sales + outlet stock now - outlet stock at launch
  SELECT generic_article, region, GREATEST(SUM(sold_life + stock_now + in_transit_now - stock_at_launch), 0) outlet_in_life
  FROM f WHERE bu = '{OUTLET_BU}' GROUP BY 1, 2),
b0 AS (SELECT k.generic_article, k.region, k.bu, COALESCE(f.sold_life, 0) sold_life, COALESCE(f.net_sales_life_aed, 0) net_sales_life_aed,
              COALESCE(f.margin_life_aed, 0) margin_life_aed, COALESCE(f.stock_now, 0) stock_now, COALESCE(f.in_transit_now, 0) in_transit_now,
              COALESCE(w.wh_now, 0) wh_now, COALESCE(sp.sh, 0) sh,
              -- fallback weight where the split gives nobody a share: what each full-price BU sold and holds in the region
              CASE WHEN k.bu <> '{OUTLET_BU}' AND k.bu NOT LIKE 'PROMO%' THEN GREATEST(COALESCE(f.sold_life, 0), 0) + COALESCE(f.stock_now, 0) + COALESCE(f.in_transit_now, 0) ELSE 0 END act
       FROM k LEFT JOIN fs f ON f.generic_article = k.generic_article AND f.region = k.region AND f.bu = k.bu
       LEFT JOIN wh w ON w.generic_article = k.generic_article AND w.region = k.region
       LEFT JOIN sp ON sp.generic_article = k.generic_article AND sp.region = k.region AND sp.bu = k.bu),
b1 AS (SELECT b0.*, SUM(sh) OVER (PARTITION BY generic_article, region) sh_tot, SUM(act) OVER (PARTITION BY generic_article, region) act_tot FROM b0),
b AS (SELECT b1.*, CASE WHEN wh_now <= 0 THEN NULL WHEN sh_tot > 0 THEN 'Monthly split' WHEN act_tot > 0 THEN 'Sales and stock' END wh_share_basis,
             wh_now * CASE WHEN sh_tot > 0 THEN sh / sh_tot WHEN act_tot > 0 THEN act / act_tot ELSE 0 END wh_share_now,
             CASE WHEN b1.bu = '{OUTLET_FEEDER_BU}' THEN COALESCE(ol.outlet_in_life, 0) ELSE 0 END outlet_in_life
      FROM b1 LEFT JOIN ol ON ol.generic_article = b1.generic_article AND ol.region = b1.region),
c AS (SELECT b.*, stock_now + in_transit_now + wh_share_now on_hand_now,
             sold_life + stock_now + in_transit_now + wh_share_now + outlet_in_life base_units FROM b)
SELECT r.country, c.region, c.generic_article, c.bu,
       CASE WHEN c.bu = '{OUTLET_BU}' THEN 'Outlet' WHEN c.bu LIKE '%_ECOM' THEN 'E-com' WHEN c.bu LIKE '%_WSL' THEN 'Wholesale' ELSE 'Stores' END bu_type,
       a.launch_date, a.launch_season, a.is_carry_over, a.is_core, a.next_season_intro,
       ROUND(datediff(DATE'{AS_OF}', a.launch_date) / 7.0, 1) weeks_live,
       c.sold_life, c.stock_now, c.in_transit_now, ROUND(c.wh_share_now, 1) wh_share_now, c.wh_share_basis, ROUND(c.on_hand_now, 1) on_hand_now,
       c.outlet_in_life, ROUND(c.base_units, 1) base_units,
       CASE WHEN c.base_units >= 1 AND c.sold_life >= 0 THEN ROUND(c.sold_life / c.base_units, 4) END life_sell_through,
       c.net_sales_life_aed, c.margin_life_aed,
       e.Received_Sell_Through email_received_sell_through, e.Net_Sold_Qty email_sold, e.OBR_Delivered_Qty email_delivered, e.Opening_SOH_Qty email_opening,
       (SELECT stock_date FROM sd) stock_date, DATE'{AS_OF}' as_of_date, current_timestamp() built_at
FROM c JOIN a ON a.generic_article = c.generic_article LEFT JOIN reg r ON r.region = c.region
LEFT JOIN {STT} e ON e.Article_Code = c.generic_article AND e.Sell_Through_BU = c.bu AND e.Sell_Through_Region = c.region
WHERE c.sold_life <> 0 OR c.on_hand_now > 0 OR c.outlet_in_life > 0""")


def build_price_response():
    """How much a markdown lifts sales (rulebook A-23), measured on our own history. Two tables.
    plc_price_events: one row per markdown step: an article in a country whose average markdown rose by 10 points or more
    after 4 stable weeks and stayed up. Its sales in the 4 weeks from the step are compared with the 4 weeks before, and
    divided by the same ratio for articles of the division and country whose price did not move in those weeks (so the
    season, promotions and the normal slowing of sales are taken out). lift = that ratio; elasticity = ln(lift) / ln(price ratio).
    plc_price_response: the lift per division, country and depth of markdown, for steps taken with at least PR_MIN_COVER weeks
    of store stock (the case of an article that is behind). With little stock sales fall after a markdown whatever the price.
    Source: retail_markdown_table (every retail sale with its markdown against the original price; another team's daily
    job, read only), full-price Nike stores only (tiers 1 and 2: the BU 'NIKE' there also holds the factory stores).
    The source belongs to another team and lives in another workspace's job; only the table is shared. If it has gone
    stale the two tables are left as they are, so the scorecard keeps the last good measurement."""
    last = q(f"SELECT MAX(Sale_Date) FROM {MDT} WHERE Sale_Date <= DATE'{AS_OF}'")[1][0][0]
    behind = q(f"SELECT datediff(DATE'{AS_OF}', DATE'{last}')")[1][0][0] if last else None
    if behind is None or int(behind) > PR_MAX_STALE_DAYS:
        print(f"price response NOT rebuilt: {MDT} ends {last}, more than {PR_MAX_STALE_DAYS} days before {AS_OF}")
        return False
    q(f"""CREATE OR REPLACE TABLE {S}.plc_price_events AS
WITH {CTES},
w AS (SELECT m.Article_Code generic_article, m.Local_Currency cur, CAST(FLOOR(datediff(m.Sale_Date, DATE'{PR_START}') / 7) AS INT) wk,
             SUM(m.Net_Sold_Qty) units,
             SUM(CASE WHEN m.final_md_perc BETWEEN 0 AND {PR_MD_CAP} AND m.Net_Sold_Qty > 0 THEN m.final_md_perc * m.Net_Sold_Qty END)
               / NULLIF(SUM(CASE WHEN m.final_md_perc BETWEEN 0 AND {PR_MD_CAP} AND m.Net_Sold_Qty > 0 THEN m.Net_Sold_Qty END), 0) md
      FROM {MDT} m JOIN tier t ON t.store_id = m.Site_Code AND t.tier IN (1, 2)
      WHERE m.BU = 'NIKE' AND m.Channel = 'RTL' AND m.Local_Currency IN ({PR_CURRENCIES}) AND m.Sale_Date >= DATE'{PR_START}'
        AND m.Sale_Date < date_sub(DATE'{AS_OF}', pmod(datediff(DATE'{AS_OF}', DATE'{PR_START}'), 7))      -- complete weeks only
      GROUP BY 1, 2, 3 HAVING SUM(m.Net_Sold_Qty) > 0),
fs AS (SELECT m.Article_Code generic_article, m.Local_Currency cur, MIN(m.Sale_Date) first_sale
       FROM {MDT} m WHERE m.BU = 'NIKE' AND m.Channel = 'RTL' AND m.Net_Sold_Qty > 0 GROUP BY 1, 2),
x AS (SELECT w.*, MAX(wk) OVER () last_wk,
             SUM(units) OVER b units_b, COUNT(*) OVER b n_b, SUM(md * units) OVER b / NULLIF(SUM(CASE WHEN md IS NOT NULL THEN units END) OVER b, 0) md_b,
             MAX(md) OVER b md_bmax, MIN(md) OVER b md_bmin,
             SUM(units) OVER a units_a, SUM(md * units) OVER a / NULLIF(SUM(CASE WHEN md IS NOT NULL THEN units END) OVER a, 0) md_a,
             MAX(md) OVER a md_amax, MIN(md) OVER a md_amin,
             SUM(units) OVER pv units_p            -- the 4 weeks before the baseline, for the trend it was already on
      FROM w WHERE md IS NOT NULL
      WINDOW b AS (PARTITION BY generic_article, cur ORDER BY wk RANGE BETWEEN 4 PRECEDING AND 1 PRECEDING),
             pv AS (PARTITION BY generic_article, cur ORDER BY wk RANGE BETWEEN 8 PRECEDING AND 5 PRECEDING),
             a AS (PARTITION BY generic_article, cur ORDER BY wk RANGE BETWEEN CURRENT ROW AND 3 FOLLOWING)),
y AS (SELECT x.*, CASE WHEN g.division = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE g.division END division, g.business_category, g.ah2
      FROM x JOIN gen g ON g.generic_article = x.generic_article
      WHERE wk <= last_wk - 3 AND n_b >= 3 AND units_b >= {PR_MIN_UNITS} AND md_bmax - md_bmin <= 8),            -- a stable month before
ctl AS (SELECT cur, division, wk, SUM(units_a) / SUM(units_b) ratio, COUNT(*) n,          -- price did not move: the control
               SUM(CASE WHEN units_p > 0 THEN units_b END) / SUM(units_p) pre_ratio FROM y
        WHERE ABS(md_a - md_b) <= 3 AND md_amax - md_amin <= 8 GROUP BY 1, 2, 3 HAVING COUNT(*) >= 20),
stk AS (SELECT x.Article_Code generic_article, x.Sell_Through_Region region, x.Date d, SUM(GREATEST(x.Soh_Qty, 0)) stock      -- store stock on the day of the step
        FROM {AGG} x WHERE x.Sell_Through_BU = '{SCORE_BU}' AND x.Sell_Through_Region IN ('UAE', 'KSA', 'QTR') AND x.Date >= '{PR_START}' AND x.Soh_Qty > 0
          AND pmod(datediff(CAST(x.Date AS DATE), DATE'{PR_START}'), 7) = 0 GROUP BY 1, 2, 3)
SELECT y.generic_article, y.cur, CASE y.cur WHEN 'AED' THEN 'AE' WHEN 'SAR' THEN 'SA' WHEN 'QAR' THEN 'QA' END country, y.division, y.business_category, y.ah2,
       date_add(DATE'{PR_START}', y.wk * 7) step_week, CAST(datediff(date_add(DATE'{PR_START}', y.wk * 7), fs.first_sale) / 7 AS INT) weeks_since_first_sale,
       ROUND(y.md_b, 1) md_before, ROUND(y.md_a, 1) md_after, ROUND(y.md_a - y.md_b, 1) md_step,
       y.units_b units_before, y.units_a units_after, ROUND(c.ratio, 4) control_ratio, c.n control_articles,
       ROUND(y.units_a / y.units_b / c.ratio, 4) lift,
       CASE WHEN y.units_p > 0 AND c.pre_ratio > 0 THEN ROUND(y.units_b / y.units_p / c.pre_ratio, 4) END pre_trend,   -- below 1: it was already slowing faster than its peers
       k.stock stock_at_step, CASE WHEN k.stock IS NOT NULL THEN ROUND(k.stock / (y.units_b / 4.0), 1) END cover_weeks,
       ROUND((100 - y.md_a) / (100 - y.md_b), 4) price_ratio,
       CASE WHEN y.units_a > 0 THEN ROUND(LN(y.units_a / y.units_b / c.ratio) / LN((100 - y.md_a) / (100 - y.md_b)), 3) END elasticity,
       DATE'{AS_OF}' as_of_date
FROM y JOIN ctl c ON c.cur = y.cur AND c.division = y.division AND c.wk = y.wk
LEFT JOIN fs ON fs.generic_article = y.generic_article AND fs.cur = y.cur
LEFT JOIN stk k ON k.generic_article = y.generic_article AND k.region = CASE y.cur WHEN 'AED' THEN 'UAE' WHEN 'SAR' THEN 'KSA' ELSE 'QTR' END
                AND k.d = CAST(date_add(DATE'{PR_START}', y.wk * 7) AS STRING)
WHERE y.md >= y.md_b + 10 AND y.md_amin >= y.md_b + 7 AND y.md_a < 100 AND y.md_b < 100""")
    q(f"""CREATE OR REPLACE TABLE {S}.plc_price_response AS
WITH e AS (SELECT *, CASE WHEN md_step < 20 THEN '10-20' WHEN md_step < 30 THEN '20-30' WHEN md_step < 40 THEN '30-40' ELSE '40+' END depth,
                  COALESCE(cover_weeks >= {PR_MIN_COVER}, FALSE) stocked       -- enough stock for the markdown to show: with little cover sales fall whatever the price
           FROM {S}.plc_price_events),
k AS (SELECT country, division, depth FROM e GROUP BY 1, 2, 3
      UNION ALL SELECT country, division, 'Any' FROM e GROUP BY 1, 2
      UNION ALL SELECT 'ALL', division, depth FROM e GROUP BY 2, 3
      UNION ALL SELECT 'ALL', division, 'Any' FROM e GROUP BY 2)
SELECT k.country, k.division, k.depth, SUM(CASE WHEN e.stocked THEN 1 ELSE 0 END) steps, ROUND(AVG(CASE WHEN e.stocked THEN e.md_step END), 1) avg_step,
       -- the lift when the article had at least PR_MIN_COVER weeks of stock: all such steps together, weighted by volume
       ROUND(SUM(CASE WHEN e.stocked THEN e.units_after END) / SUM(CASE WHEN e.stocked THEN e.units_before * e.control_ratio END), 3) lift,
       ROUND(percentile(CASE WHEN e.stocked THEN e.lift END, 0.25), 3) lift_p25, ROUND(percentile(CASE WHEN e.stocked THEN e.lift END, 0.5), 3) lift_median,
       ROUND(percentile(CASE WHEN e.stocked THEN e.lift END, 0.75), 3) lift_p75,
       ROUND(LN(SUM(CASE WHEN e.stocked THEN e.units_after END) / SUM(CASE WHEN e.stocked THEN e.units_before * e.control_ratio END))
             / LN(SUM(CASE WHEN e.stocked THEN e.units_before * e.price_ratio END) / SUM(CASE WHEN e.stocked THEN e.units_before END)), 3) elasticity,
       COUNT(*) steps_any_cover, ROUND(SUM(e.units_after) / SUM(e.units_before * e.control_ratio), 3) lift_any_cover, DATE'{AS_OF}' as_of_date
FROM k JOIN e ON e.division = k.division AND (k.country = 'ALL' OR e.country = k.country) AND (k.depth = 'Any' OR e.depth = k.depth)
GROUP BY 1, 2, 3 HAVING SUM(CASE WHEN e.stocked THEN 1 ELSE 0 END) >= {PR_MIN_STEPS}""")
    # per business category: how its response compares with what its division, country and depth would predict
    # (so a category that is mostly marked down in a high-response country is not counted twice); applied to the part of the lift above 1
    q(f"""CREATE OR REPLACE TABLE {S}.plc_price_category AS
WITH e AS (SELECT e.*, COALESCE(rc.lift, ra.lift) cell_lift
           FROM (SELECT *, CASE WHEN md_step < 20 THEN '10-20' WHEN md_step < 30 THEN '20-30' WHEN md_step < 40 THEN '30-40' ELSE '40+' END depth
                 FROM {S}.plc_price_events WHERE cover_weeks >= {PR_MIN_COVER}) e
           LEFT JOIN {S}.plc_price_response rc ON rc.country = e.country AND rc.division = e.division AND rc.depth = e.depth
           LEFT JOIN {S}.plc_price_response ra ON ra.country = 'ALL' AND ra.division = e.division AND ra.depth = e.depth)
SELECT division, business_category, COUNT(*) steps, ROUND(SUM(units_after) / SUM(units_before * control_ratio), 3) lift,
       ROUND(SUM(units_before * control_ratio * cell_lift) / SUM(units_before * control_ratio), 3) expected_lift,
       ROUND(LEAST(GREATEST((SUM(units_after) / SUM(units_before * control_ratio) - 1)
                            / NULLIF(SUM(units_before * control_ratio * cell_lift) / SUM(units_before * control_ratio) - 1, 0), 0.5), 1.6), 3) factor,
       DATE'{AS_OF}' as_of_date
FROM e WHERE business_category IS NOT NULL AND cell_lift IS NOT NULL GROUP BY 1, 2 HAVING COUNT(*) >= {PR_MIN_CAT_STEPS}""")
    return True


def build_weekly():
    """Weekly sales of each article's current life, for the sell curve on the Sell-through page: units the scored BU sold
    in each week since the launch date, per article x country. Same source and BU as the life sell-through (A-19)."""
    q(f"""CREATE OR REPLACE TABLE {S}.plc_article_weekly AS
WITH reg AS (SELECT * FROM VALUES ('UAE','AE'),('KSA','SA'),('QTR','QA'),('KWT','KW'),('OMN','OM'),('BAH','BH'),('EGY','EG') AS t(region, country)),
a AS (SELECT country, generic_article, launch_date FROM {S}.plc_article_country
      WHERE launch_date IS NOT NULL AND launch_date >= date_sub(DATE'{AS_OF}', 420) AND stage IN ('Launch', 'Early life', 'Mid life', 'Late life', 'Life over'))
SELECT a.country, a.generic_article, CAST(FLOOR(datediff(CAST(x.Date AS DATE), a.launch_date) / 7) AS INT) + 1 week_no,
       SUM(x.Net_Sold_Qty) units, DATE'{AS_OF}' as_of_date
FROM {AGG} x JOIN reg r ON r.region = x.Sell_Through_Region JOIN a ON a.generic_article = x.Article_Code AND a.country = r.country
WHERE x.Sell_Through_BU = '{SCORE_BU}' AND x.Net_Sold_Qty <> 0 AND x.Date >= CAST(a.launch_date AS STRING) AND x.Date <= '{AS_OF}'
GROUP BY 1, 2, 3""")


def build_store():
    """Where each article's stock sits against where it sells (store level)."""
    q(f"""CREATE OR REPLACE TABLE {S}.plc_article_store AS
WITH {CTES},
a AS (SELECT country, generic_article, stage, status, life_weeks, weeks_live, weeks_left,
             CASE WHEN next_season_intro IS NOT NULL THEN {OPEN_WEEKS} ELSE COALESCE(weeks_left, 0) END wl   -- listed again next season: the life rolls on
      FROM {S}.plc_article_country),
stk AS (SELECT e.store_id, e.generic_article, SUM(e.effective_stock) stock, SUM(CASE WHEN e.effective_stock > 0 THEN 1 ELSE 0 END) sizes_in_stock
        FROM {S}.effective_stock e GROUP BY 1, 2),
sal AS (SELECT f.site_code AS store_id, p.generic_article, SUM(CASE WHEN f.txn_date > date_sub(DATE'{AS_OF}', 28) THEN f.txn_qty ELSE 0 END) sold_4wk,
          SUM(f.txn_qty) sold_13wk, SUM(POW({DECAY}, FLOOR(datediff(DATE'{AS_OF}', f.txn_date) / 7)) * f.txn_qty) wu
        FROM {SALE} f JOIN tier t ON t.store_id = f.site_code JOIN pm p ON p.article_code = f.variant_article_code
        WHERE f.distr_channel = '10' AND f.txn_date > date_sub(DATE'{AS_OF}', 91) AND f.txn_date <= DATE'{AS_OF}' GROUP BY 1, 2),
ss AS (SELECT store_id, generic_article, MAX(st_store) st_store, MAX(weeks_in_store) weeks_in_store, MAX(st_class) st_class FROM {S}.style_sell_through GROUP BY 1, 2),
u AS (SELECT store_id, generic_article FROM stk WHERE stock > 0 UNION SELECT store_id, generic_article FROM sal WHERE sold_13wk > 0),
b AS (SELECT t.country, u.store_id, t.store_name, t.tier, u.generic_article, COALESCE(k.stock, 0) stock, COALESCE(k.sizes_in_stock, 0) sizes_in_stock,
        COALESCE(s.sold_4wk, 0) sold_4wk, COALESCE(s.sold_13wk, 0) sold_13wk,
        GREATEST(COALESCE(s.wu, 0), 0) / ((1 - POW({DECAY}, LEAST(13, GREATEST(1, COALESCE(x.weeks_in_store, 13))))) / (1 - {DECAY})) rate_wk,
        x.st_store, x.weeks_in_store, x.st_class
      FROM u JOIN tier t ON t.store_id = u.store_id LEFT JOIN stk k ON k.store_id = u.store_id AND k.generic_article = u.generic_article
      LEFT JOIN sal s ON s.store_id = u.store_id AND s.generic_article = u.generic_article
      LEFT JOIN ss x ON x.store_id = u.store_id AND x.generic_article = u.generic_article)
SELECT b.*, a.stage, a.status, a.weeks_left, LEAST(COALESCE(a.weeks_left, 0), 8) horizon_weeks,
  -- weeks a unit sent to this store today still has to sell (A-22): nothing is sent with under MOVE_LEAD + MOVE_MIN_SELL weeks left
  CASE WHEN a.wl - {MOVE_LEAD} < {MOVE_MIN_SELL} THEN 0 ELSE LEAST(a.wl - {MOVE_LEAD}, {OPEN_WEEKS}) END recv_weeks,
  b.rate_wk * LEAST(COALESCE(a.weeks_left, 0), 8) expect_sell,
  -- surplus: stock this store will not sell in the rest of the article's life at its own rate (not counted in the first 3 weeks in the store)
  CASE WHEN b.tier IN (1, 2) AND COALESCE(b.weeks_in_store, 99) >= 3 THEN GREATEST(b.stock - CEIL(b.rate_wk * LEAST(COALESCE(a.weeks_left, 0), 8)), 0) ELSE 0 END surplus,
  -- short: what a full-price store would sell beyond what it holds
  CASE WHEN b.tier IN (1, 2) THEN GREATEST(FLOOR(b.rate_wk * CASE WHEN a.wl - {MOVE_LEAD} < {MOVE_MIN_SELL} THEN 0 ELSE LEAST(a.wl - {MOVE_LEAD}, {OPEN_WEEKS}) END - b.stock), 0) ELSE 0 END short,
  DATE'{AS_OF}' as_of_date
FROM b JOIN a ON a.country = b.country AND a.generic_article = b.generic_article""")


def build_decision():
    """One steering decision per article and country, with today's engine lines beside it (read only)."""
    run = q(f"SELECT run_id FROM {S}.replen_recommendations_history GROUP BY 1 ORDER BY MAX(run_ts) DESC LIMIT 1")[1][0][0]
    q(f"""CREATE OR REPLACE TABLE {S}.plc_article_decision AS
WITH s AS (SELECT country, generic_article, SUM(surplus) surplus_units, SUM(short) short_units,
             SUM(CASE WHEN tier = 1 THEN surplus ELSE 0 END) surplus_t1, SUM(CASE WHEN tier = 2 THEN short ELSE 0 END) short_t2,
             SUM(CASE WHEN tier IN (1, 2) AND stock > 0 AND sold_4wk <= 0 THEN 1 ELSE 0 END) idle_stores,
             SUM(CASE WHEN tier IN (1, 2) AND short > 0 THEN 1 ELSE 0 END) short_stores,
             SUM(CASE WHEN tier IN (1, 2) AND stock > 0 THEN 1 ELSE 0 END) fp_stores
           FROM {S}.plc_article_store GROUP BY 1, 2),
si AS (SELECT country, store_id, SUM(sold_13wk) / AVG(SUM(sold_13wk)) OVER (PARTITION BY country) idx FROM {S}.plc_article_store WHERE tier IN (1, 2) GROUP BY 1, 2),
ci AS (SELECT country, SUM(idx) idx_all, COUNT(*) fp_stores_country FROM si GROUP BY 1),
ex AS (SELECT t.country, t.generic_article, SUM(t.rate_wk) rate_carry, SUM(i.idx) idx_carry, COUNT(*) carry_stores
       FROM {S}.plc_article_store t JOIN si i ON i.country = t.country AND i.store_id = t.store_id WHERE t.tier IN (1, 2) AND (t.stock > 0 OR t.sold_4wk > 0) GROUP BY 1, 2),
rep AS (SELECT country, parent_article generic_article, SUM(recommended_qty) eng_dc_qty FROM {S}.replen_recommendations_history WHERE run_id = '{run}' GROUP BY 1, 2),
ibt AS (SELECT country, parent_article generic_article, SUM(recommended_qty) eng_move_qty FROM {S}.recommendations_history WHERE run_id = '{run}' GROUP BY 1, 2),
apo AS (SELECT country, generic_article, SUM(apo_qty) eng_pullout_qty FROM {S}.apo_recommendations_history WHERE run_id = '{run}' GROUP BY 1, 2),
-- Margin test (A-21). A unit either sells in a full-price store or ends at the outlet; an action is worth taking only when
-- the extra full-price margin it brings is more than the action costs.
ac AS (SELECT a.*, CASE WHEN a.division = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE a.division END mdiv FROM {S}.plc_article_country a),
mk AS (SELECT country, mdiv, SUM(net_sales_life_aed) / SUM(sold * unit_cost_aed) markup FROM ac
       WHERE sold >= {OUTLET_MIN_UNITS} AND unit_cost_aed > 0 AND net_sales_life_aed > 0 GROUP BY 1, 2),
px AS (SELECT a.country, a.generic_article, ov.list_price_u,
         COALESCE(CASE WHEN a.sold >= {OUTLET_MIN_UNITS} AND a.net_sales_life_aed > 0 THEN a.net_sales_life_aed / a.sold END, ov.fp_price_u,
                  ov.list_price_u * COALESCE(rc.fp_to_list, ra.fp_to_list), a.unit_cost_aed * mk.markup) price_u,
         CASE WHEN a.sold >= {OUTLET_MIN_UNITS} AND a.net_sales_life_aed > 0 THEN 'This life' WHEN ov.fp_price_u IS NOT NULL THEN 'Last 12 months'
              WHEN ov.list_price_u * COALESCE(rc.fp_to_list, ra.fp_to_list) IS NOT NULL THEN 'List price and division share'
              WHEN a.unit_cost_aed * mk.markup IS NOT NULL THEN 'Cost and division mark-up' END price_basis,
         ov.outlet_price_u own_outlet_price_u, ov.list_price_u * COALESCE(rc.outlet_to_list, ra.outlet_to_list) list_outlet_price_u,
         CASE WHEN ov.outlet_price_u IS NOT NULL THEN 'Own outlet sales' WHEN ov.list_price_u * rc.outlet_to_list IS NOT NULL THEN 'List price and outlet share, this country'
              WHEN ov.list_price_u * ra.outlet_to_list IS NOT NULL THEN 'List price and outlet share, all countries' ELSE 'Default share of full price' END outlet_basis
       FROM ac a LEFT JOIN {S}.plc_outlet_value ov ON ov.country = a.country AND ov.generic_article = a.generic_article
       LEFT JOIN mk ON mk.country = a.country AND mk.mdiv = a.mdiv
       LEFT JOIN {S}.plc_outlet_ratio rc ON rc.country = a.country AND rc.division = a.mdiv
       LEFT JOIN {S}.plc_outlet_ratio ra ON ra.country = 'ALL' AND ra.division = a.mdiv),
mg AS (SELECT country, generic_article, list_price_u, price_u, price_basis, outlet_basis,
              COALESCE(own_outlet_price_u, list_outlet_price_u, price_u * {OUTLET_DEFAULT_RATIO}) outlet_price_u FROM px),
b AS (SELECT a.*, COALESCE(s.surplus_units, 0) surplus_units, COALESCE(s.short_units, 0) short_units, COALESCE(s.surplus_t1, 0) surplus_t1, COALESCE(s.short_t2, 0) short_t2,
        COALESCE(s.idle_stores, 0) idle_stores, COALESCE(s.short_stores, 0) short_stores, COALESCE(s.fp_stores, 0) fp_stores,
        COALESCE(r.eng_dc_qty, 0) eng_dc_qty, COALESCE(i.eng_move_qty, 0) eng_move_qty, COALESCE(p.eng_pullout_qty, 0) eng_pullout_qty,
        GREATEST(a.target * a.delivered - a.sold - LEAST(a.proj_units, a.available), 0) gap_units,
        ci.fp_stores_country, COALESCE(ex.carry_stores, 0) carry_stores,
        mg.list_price_u, mg.price_u, mg.price_basis, mg.outlet_price_u, mg.outlet_basis,
        mg.price_u - a.unit_cost_aed fp_margin_u, mg.outlet_price_u - a.unit_cost_aed - {OUTLET_LEGS} * {MOVE_COST} outlet_margin_u,
        mg.price_u - mg.outlet_price_u + {OUTLET_LEGS} * {MOVE_COST} uplift_u,       -- a full-price sale against the same unit ending at the outlet
        GREATEST(a.available - LEAST(a.proj_units, a.available), 0) leftover_units,     -- what the BU is expected to still hold when the life ends
        -- weeks a newly opened store still has to sell this article (A-22); 0 = too late to widen placement, or too early (before the first read)
        CASE WHEN a.weeks_live < {READ_WEEK} THEN 0
             WHEN CASE WHEN a.next_season_intro IS NOT NULL THEN {OPEN_WEEKS} ELSE COALESCE(a.weeks_left, 0) END - {EXPAND_LEAD} < {EXPAND_MIN_SELL} THEN 0
             ELSE LEAST(CASE WHEN a.next_season_intro IS NOT NULL THEN {OPEN_WEEKS} ELSE a.weeks_left END - {EXPAND_LEAD}, {OPEN_WEEKS}) END expand_weeks,
        CASE WHEN CASE WHEN a.next_season_intro IS NOT NULL THEN {OPEN_WEEKS} ELSE COALESCE(a.weeks_left, 0) END - {MOVE_LEAD} < {MOVE_MIN_SELL} THEN 0 ELSE 1 END move_open,
        COALESCE({EXPAND_HAIRCUT} * ex.rate_carry / NULLIF(ex.idx_carry, 0) * GREATEST(ci.idx_all - ex.idx_carry, 0), 0) expand_per_week
      FROM (SELECT * EXCEPT (mdiv) FROM ac) a LEFT JOIN s ON s.country = a.country AND s.generic_article = a.generic_article
      LEFT JOIN ci ON ci.country = a.country LEFT JOIN ex ON ex.country = a.country AND ex.generic_article = a.generic_article
      LEFT JOIN rep r ON r.country = a.country AND r.generic_article = a.generic_article
      LEFT JOIN ibt i ON i.country = a.country AND i.generic_article = a.generic_article
      LEFT JOIN apo p ON p.country = a.country AND p.generic_article = a.generic_article
      LEFT JOIN mg ON mg.country = a.country AND mg.generic_article = a.generic_article),
c0 AS (SELECT *, LEAST(short_units, dc_stock) raw_dc_units, LEAST(GREATEST(short_units - dc_stock, 0), surplus_units) raw_store_units FROM b),
c1 AS (SELECT *, expand_per_week * expand_weeks expand_potential,
         FLOOR(LEAST(expand_per_week * expand_weeks, GREATEST(surplus_units + dc_stock - raw_dc_units - raw_store_units, 0))) raw_expand_units,
         uplift_u - {MOVE_COST} net_move_u,                          -- one movement per unit: DC to store, or store to store
         uplift_u - {MOVE_COST} / {EXPAND_HAIRCUT} net_expand_u      -- a new store is sent what it would sell at full pace and is expected to sell half
       FROM c0),
-- the test: an action keeps its units only when its net gain per unit is above zero (no price on record -> not tested)
c AS (SELECT *, CASE WHEN COALESCE(net_move_u > 0, TRUE) THEN raw_dc_units ELSE 0 END from_dc_units,
        CASE WHEN COALESCE(net_move_u > 0, TRUE) THEN raw_store_units ELSE 0 END from_store_units,
        CASE WHEN COALESCE(net_expand_u > 0, TRUE) THEN raw_expand_units ELSE 0 END expand_units FROM c1),
d0 AS (SELECT *, LEAST(gap_units, from_dc_units + from_store_units + expand_units) fixable_units,
         from_dc_units * net_move_u gain_dc_aed, from_store_units * net_move_u gain_store_aed, expand_units * net_expand_u gain_expand_aed,
         LEAST(leftover_units, from_dc_units + from_store_units + expand_units) recover_units FROM c),
d AS (SELECT *, leftover_units * uplift_u margin_at_stake_aed,
        (gain_dc_aed + gain_store_aed + gain_expand_aed) * recover_units / NULLIF(from_dc_units + from_store_units + expand_units, 0) margin_recoverable_aed,
        -- markdown: a marked-down sale in a full-price store still beats the outlet down to this price
        GREATEST(outlet_price_u - {OUTLET_LEGS} * {MOVE_COST}, 0) md_floor_price_u,
        CASE WHEN price_u > 0 THEN ROUND(GREATEST(1 - GREATEST(outlet_price_u - {OUTLET_LEGS} * {MOVE_COST}, 0) / price_u, 0), 3) END md_max_discount,
        GREATEST(leftover_units - recover_units, 0) md_units,
        -- decision points (A-22)
        st_now / NULLIF(target_to_date, 0) pace_index,                                                     -- sold against expected by now
        CASE WHEN proj_units > 0 THEN GREATEST(target * delivered - sold, 0) / proj_units END pace_needed,   -- times today's pace it must sell at to reach the target
        date_add(launch_date, CAST(life_weeks * 7 AS INT)) life_end_date,
        CASE WHEN stage NOT IN ('Launch', 'Early life', 'Mid life', 'Late life') THEN NULL
             WHEN move_open = 1 THEN 'Open' ELSE 'Closed: under {MOVE_LEAD + MOVE_MIN_SELL} weeks of life left' END lever_move,
        CASE WHEN stage NOT IN ('Launch', 'Early life', 'Mid life', 'Late life') THEN NULL
             WHEN weeks_live < {READ_WEEK} THEN 'Opens at week {READ_WEEK}, after the first read'
             WHEN expand_weeks > 0 THEN 'Open' ELSE 'Closed: under {EXPAND_LEAD + EXPAND_MIN_SELL} weeks of life left' END lever_expand,
        CASE WHEN stage NOT IN ('Launch', 'Early life', 'Mid life', 'Late life') THEN NULL
             WHEN weeks_live < {MARKDOWN_FROM_WEEK} THEN 'Opens at week {MARKDOWN_FROM_WEEK}' ELSE 'Open' END lever_markdown
      FROM d0),
dp AS (SELECT *,
        CASE WHEN stage NOT IN ('Launch', 'Early life', 'Mid life', 'Late life') OR launch_date IS NULL THEN NULL
             WHEN weeks_live < {READ_WEEK} THEN 'First read'
             WHEN weeks_live < {MARKDOWN_FROM_WEEK} THEN 'Markdown can be flagged'
             WHEN next_season_intro IS NOT NULL THEN 'Next season starts'
             WHEN weeks_left >= {EXPAND_LEAD + EXPAND_MIN_SELL} THEN 'Last day to widen placement'
             WHEN weeks_left >= {MOVE_LEAD + MOVE_MIN_SELL} THEN 'Last day to move stock'
             ELSE 'Life ends' END next_point,
        CASE WHEN stage NOT IN ('Launch', 'Early life', 'Mid life', 'Late life') OR launch_date IS NULL THEN NULL
             WHEN weeks_live < {READ_WEEK} THEN date_add(launch_date, {READ_WEEK * 7})
             WHEN weeks_live < {MARKDOWN_FROM_WEEK} THEN date_add(launch_date, {MARKDOWN_FROM_WEEK * 7})
             WHEN next_season_intro IS NOT NULL THEN next_season_intro
             WHEN weeks_left >= {EXPAND_LEAD + EXPAND_MIN_SELL} THEN date_sub(life_end_date, {(EXPAND_LEAD + EXPAND_MIN_SELL) * 7})
             WHEN weeks_left >= {MOVE_LEAD + MOVE_MIN_SELL} THEN date_sub(life_end_date, {(MOVE_LEAD + MOVE_MIN_SELL) * 7})
             ELSE life_end_date END next_point_date
      FROM d),
-- Recommended markdown depth (A-24). For an article that is behind, each depth is tried: the units it would sell in the rest
-- of its life at today's price (n0) become n0 x the measured lift, at the lower price; what is left still goes to the
-- outlet. gain = that margin less the margin without a markdown. The depth with the largest gain is recommended when
-- the gain is worth having; otherwise no markdown pays.
mdn AS (SELECT CASE m.Local_Currency WHEN 'AED' THEN 'AE' WHEN 'SAR' THEN 'SA' WHEN 'QAR' THEN 'QA' END country, m.Article_Code generic_article,
               SUM(CASE WHEN m.final_md_perc BETWEEN 0 AND {PR_MD_CAP} THEN m.final_md_perc * m.Net_Sold_Qty END)
                 / NULLIF(SUM(CASE WHEN m.final_md_perc BETWEEN 0 AND {PR_MD_CAP} THEN m.Net_Sold_Qty END), 0) md_now      -- markdown it sells at today
        FROM {MDT} m JOIN {S}.cfg_store_tier t ON t.store_code = m.Site_Code AND CAST(t.tier AS INT) IN (1, 2)
        WHERE m.BU = 'NIKE' AND m.Channel = 'RTL' AND m.Local_Currency IN ({PR_CURRENCIES}) AND m.Net_Sold_Qty > 0
          AND m.Sale_Date > date_sub(DATE'{AS_OF}', 14) AND m.Sale_Date <= DATE'{AS_OF}' GROUP BY 1, 2),
opt AS (SELECT * FROM VALUES (15, '10-20'), (25, '20-30'), (35, '30-40'), (45, '40+') AS t(step, depth)),
mx AS (SELECT dp.country, dp.generic_article, o.step, COALESCE(mn.md_now, 0) md_now,
              1 + (COALESCE(rc.lift, ra.lift) - 1) * COALESCE(pc.factor, 1) lift_d,
              CASE WHEN rc.lift IS NOT NULL THEN 'Measured in this country' WHEN ra.lift IS NOT NULL THEN 'Measured in UAE, KSA and Qatar together' END basis,
              (100 - COALESCE(mn.md_now, 0) - o.step) / (100 - COALESCE(mn.md_now, 0)) r,
              LEAST(dp.proj_units, dp.available) n0, dp.available, dp.price_u, dp.md_floor_price_u
       FROM dp CROSS JOIN opt o
       LEFT JOIN mdn mn ON mn.country = dp.country AND mn.generic_article = dp.generic_article
       LEFT JOIN {S}.plc_price_response rc ON rc.country = dp.country AND rc.depth = o.depth AND rc.division = CASE WHEN dp.division = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE dp.division END
       LEFT JOIN {S}.plc_price_response ra ON ra.country = 'ALL' AND ra.depth = o.depth AND ra.division = CASE WHEN dp.division = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE dp.division END
       LEFT JOIN {S}.plc_price_category pc ON pc.business_category = dp.business_category AND pc.division = CASE WHEN dp.division = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE dp.division END
       WHERE dp.stage IN ('Early life', 'Mid life', 'Late life') AND dp.weeks_live >= {MARKDOWN_FROM_WEEK} AND dp.status IN ('Behind', 'Slightly behind')
         AND dp.price_u > 0 AND dp.md_floor_price_u IS NOT NULL AND COALESCE(mn.md_now, 0) + o.step <= {MD_MAX_TOTAL}),
my AS (SELECT *, LEAST(n0 * lift_d, available) n1,
              LEAST(n0 * lift_d, available) * (price_u * r - md_floor_price_u) - n0 * (price_u - md_floor_price_u) gain
       FROM mx WHERE lift_d IS NOT NULL AND n0 > 0),
mb AS (SELECT country, generic_article, MAX_BY(step, gain) step, MAX(gain) gain, MAX_BY(lift_d, gain) lift_d, MAX_BY(r, gain) r, MAX_BY(n1, gain) n1,
              MAX(n0) n0, MAX(md_now) md_now, MAX(basis) basis FROM my GROUP BY 1, 2)
SELECT dp.*,
  CASE WHEN status = 'Core or long life' THEN 'Replenish as a core line'
       WHEN status = 'Not launched' THEN CASE WHEN dc_stock > 0 THEN 'Allocate to stores' ELSE 'Nothing to steer' END
       WHEN status = 'No reading' THEN 'No sell-through reading'
       WHEN stage = 'Life over' AND next_season_intro IS NOT NULL THEN 'Hold: carries over to the next season'   -- listed again: rolls into a new life, not to factory stores
       WHEN stage = 'Life over' THEN CASE WHEN store_stock > 0 THEN 'Send remaining to factory stores' WHEN dc_stock > 0 THEN 'Send DC stock to factory stores' ELSE 'Life over, nothing left in full-price stores' END
       WHEN stage = 'Launch' THEN CASE WHEN from_dc_units > 0 THEN 'Keep replenishing from the DC' ELSE 'Hold: first 3 weeks' END
       WHEN status IN ('Target met', 'On pace') THEN CASE WHEN from_dc_units > 0 THEN 'Keep replenishing from the DC' WHEN from_store_units > 0 THEN 'Top up selling stores from slow stores' ELSE 'On track, no action' END
       WHEN uplift_u <= 0 THEN 'Send to factory stores now: full price no longer beats the outlet'
       WHEN move_open = 0 AND status IN ('Behind', 'Slightly behind') THEN CASE WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN 'Mark down now: too late for moving stock to help'
            ELSE 'Too late to move stock and no markdown pays: plan the exit to factory stores' END
       WHEN gap_units > 0 AND fixable_units >= 0.5 * gap_units THEN CASE WHEN COALESCE(gain_expand_aed, expand_units) > COALESCE(gain_dc_aed + gain_store_aed, from_dc_units + from_store_units) THEN 'Widen distribution to more stores' WHEN COALESCE(gain_dc_aed, from_dc_units) >= COALESCE(gain_store_aed, from_store_units) THEN 'Push DC stock to selling stores' ELSE 'Move from slow stores to selling stores' END
       WHEN fixable_units > 0 THEN CASE WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN 'Move what sells, and mark down' ELSE 'Move what sells: no markdown pays for the rest' END
       WHEN weeks_live < {MARKDOWN_FROM_WEEK} THEN 'Wait for the week {MARKDOWN_FROM_WEEK} read before a price decision'
       WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN 'Mark down: moving stock will not close the gap'
       WHEN mb.generic_article IS NULL THEN 'No sales to judge a markdown on: review where it is placed'
       ELSE 'No lever closes the gap: plan the exit to factory stores' END decision,
  CASE WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN 1 ELSE 0 END markdown_flag,      -- a markdown is recommended (A-24)
  '{run}' engine_run_id,
  ROUND(mb.md_now, 1) md_now, mb.basis md_basis,
  CASE WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN mb.step END md_step,                                 -- the further cut, in % of the original price
  CASE WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN CAST(ROUND(mb.md_now + mb.step) AS INT) END md_total_pct,   -- the markdown to set: total % off the original price
  CASE WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN ROUND(dp.price_u * mb.r, 2) END md_new_price_u,
  CASE WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN ROUND(mb.lift_d, 3) END md_lift,
  CASE WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN ROUND(mb.n1 - mb.n0) END md_extra_units,
  CASE WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN ROUND(mb.gain) END md_gain_aed,
  CASE WHEN mb.gain >= {MD_MIN_GAIN_AED} AND dp.delivered > 0 THEN ROUND((dp.sold + mb.n1) / dp.delivered, 4) END md_projected_st,
  ROUND(mb.gain) md_best_gain_aed,          -- the best any depth does, also when it is a loss
  CASE WHEN dp.stage NOT IN ('Launch', 'Early life', 'Mid life', 'Late life') THEN NULL
       WHEN dp.status IN ('On pace', 'Target met') THEN 'Not needed'
       WHEN dp.status NOT IN ('Behind', 'Slightly behind') THEN NULL
       WHEN dp.stage = 'Launch' OR dp.weeks_live < {MARKDOWN_FROM_WEEK} THEN 'Too early'
       WHEN mb.gain >= {MD_MIN_GAIN_AED} THEN CONCAT('Mark down to ', CAST(CAST(ROUND(mb.md_now + mb.step) AS INT) AS STRING), '% off')
       WHEN mb.generic_article IS NOT NULL THEN 'No markdown pays'
       ELSE 'Cannot be judged' END md_reco
FROM dp LEFT JOIN mb ON mb.country = dp.country AND mb.generic_article = dp.generic_article""")


if __name__ == "__main__":
    steps = sys.argv[1:] or ["country"]
    if steps == ["all"]: steps = ["life", "curve", "outlet", "price", "country", "store", "decision", "weekly"]
    if "life" in steps: build_life_st(); print("plc_life_sell_through built")       # first: the country build reads it
    if "curve" in steps: build_curve(); print("plc_reference_curve built")
    if "outlet" in steps: build_outlet(); print("plc_outlet_value, plc_outlet_ratio built")
    if "price" in steps: print("price response rebuilt:", build_price_response())      # before the decisions, which read it
    if "country" in steps: build_country(); print("plc_article_country built, as of", AS_OF)
    if "store" in steps: build_store(); print("plc_article_store built")
    if "decision" in steps: build_decision(); print("plc_article_decision built")
    if "weekly" in steps: build_weekly(); print("plc_article_weekly built")
