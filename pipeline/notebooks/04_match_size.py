# Databricks notebook source
# MAGIC %md
# MAGIC # 04 · Deterministic Match & Size — Nike Consolidation POC
# MAGIC
# MAGIC Matches donors to receivers per SKU and sizes the move (Steps 6–7; C7/C8) via a **cumulative-interval
# MAGIC waterfall** (set-based, deterministic):
# MAGIC - Receiver rank: `ros DESC, cover_days ASC, store_id ASC`. Donor rank (2026-11-25): slowest seller first —
# MAGIC   `donor_ros ASC, style ROS ASC`, then `donor_can_give DESC, cover_days DESC, store_id ASC`. A donor faster than
# MAGIC   its receiver only gives stock above `FAST_DONOR_KEEP_DAYS` (28) of its own sales. Each donor/receiver occupies a cumulative interval per **`(country, article, BU)`**;
# MAGIC   overlap = allocation → strongest receiver drains from deadest donor. `recommended_qty = FLOOR(overlap)`.
# MAGIC - **Intra-country (C7)** is enforced by including `country` in the partition keys AND the join, so a
# MAGIC   multi-country run never matches across borders.
# MAGIC - **BU eligibility (C8)** via `cfg_bu_eligibility` (default NIKE→NIKE). Fail-fast if the matrix has
# MAGIC   donor_bu fan-out (waterfall assumes a clean partition). Capacity cap (C6) parked. Reads `run_config`.

# COMMAND ----------
CATALOG = "sports_analytics_test"; SCHEMA = "nike_consolidation_dev"; FQ = f"{CATALOG}.{SCHEMA}"
cfg = {r["param_name"]: r["param_value"] for r in spark.table(f"{FQ}.run_config").collect()}
# FAST-DONOR KEEP (validation point 2): when the donor sells a SKU FASTER than the receiver, it may only give
# stock above FAST_DONOR_KEEP_DAYS of its own sales (overstock balancing stays possible; normal stock does not).
KEEP = int(cfg.get("FAST_DONOR_KEEP_DAYS") or 28)
print(f"COUNTRY={cfg['COUNTRY']} AS_OF={cfg['AS_OF_DATE']} FAST_DONOR_KEEP_DAYS={KEEP}")
# grade rank (active store list): BEACON/JORDAN (above A+) = 0, A+ = 1, A = 2, B = 3, C = 4, NVS = 5, else 6.
# Lower = preferred. "A+ class" = rank<=1 (incl BEACON/JORDAN); size-curve BASE threshold (no -1) = rank<=2.
def GRK(c):
    return (f"(CASE {c} WHEN 'BEACON' THEN 0 WHEN 'JORDAN' THEN 0 WHEN 'A+' THEN 1 "
            f"WHEN 'A' THEN 2 WHEN 'B' THEN 3 WHEN 'C' THEN 4 WHEN 'NVS' THEN 5 ELSE 6 END)")

# COMMAND ----------
fanout = spark.sql(f"""
  SELECT donor_bu FROM {FQ}.cfg_bu_eligibility WHERE allowed = true
  GROUP BY donor_bu HAVING COUNT(DISTINCT receiver_bu) > 1
""").collect()
if fanout:
    raise ValueError(f"cfg_bu_eligibility donor_bu fan-out {[r['donor_bu'] for r in fanout]} — "
                     "POC waterfall assumes a clean partition; revisit allocation before enabling fan-out.")
print("BU matrix partition check passed.")

# COMMAND ----------
# match_sized column order (05 UNIONs match_sized m.* with its consolidation lines — keep this order).
MCOLS = """country, generic_article, article_code, product_size,
  donor_store, donor_store_name, donor_bu, donor_grade, donor_class, donor_cover_days, donor_ros,
  donor_effective_stock, donor_can_give, unit_cost_aed,
  receiver_store, receiver_store_name, receiver_bu, receiver_grade, receiver_ros, receiver_cover_days,
  receiver_effective_stock, receiver_can_take, receiver_net_sales_per_unit, demand_type, receiver_in_warehouse"""
spark.sql(f"""
CREATE OR REPLACE TABLE {FQ}.match_sized AS
WITH elig AS (SELECT donor_bu, receiver_bu FROM {FQ}.cfg_bu_eligibility WHERE allowed = true),
d AS (
  SELECT dp.country, dp.generic_article, dp.article_code, dp.product_size,
         dp.store_id, dp.store_name, dp.bu, dp.store_grade, dp.classification, dp.cover_days,
         dp.effective_stock, dp.unit_cost_aed, dp.ros AS donor_ros, dp.donor_can_give, dp.parent_ros AS donor_parent_ros,
         e.receiver_bu AS serve_bu,
         CASE WHEN dp.classification = 'DEAD' THEN 0 ELSE 1 END AS dead_rank
  FROM {FQ}.donor_pool dp JOIN elig e ON dp.bu = e.donor_bu
  LEFT ANTI JOIN {FQ}.dual_role_block rb                     -- one role per store × style: a receiver of it doesn't give it
    ON rb.store_id = dp.store_id AND rb.generic_article = dp.generic_article
  WHERE dp.donor_can_give > 0
),
rc_curve AS (   -- receiver's current key-size count per parent (for the completion boost)
  SELECT e.store_id, e.generic_article,
         -- full-size threshold: SAME for every grade (validation point 4 — the grade-1 relaxation is removed)
         CASE WHEN MAX(ak.group_defined) = 1 THEN MAX(ak.threshold) ELSE NULL END AS threshold,
         MAX(ak.group_defined) AS group_defined,
         COUNT(DISTINCT CASE WHEN ak.is_key_size = 1 AND e.effective_stock > 0 THEN e.article_code END) AS key_before
  FROM {FQ}.effective_stock e
  JOIN {FQ}.art_size_key ak ON ak.article_code = e.article_code
  GROUP BY e.store_id, e.generic_article
),
r AS (
  SELECT rp.country, rp.generic_article, rp.article_code, rp.store_id, rp.store_name, rp.bu, rp.store_grade,
         rp.ros, rp.cover_days, rp.receiver_cover_incl_intransit, rp.effective_stock, rp.net_sales_per_unit, rp.receiver_can_take,
         rp.demand_type, rp.demand_priority, rp.receiver_in_warehouse,
         -- completes_run: this key size goes to a receiver still below its full-size threshold for the parent
         CASE WHEN ak.is_key_size = 1 AND rcc.group_defined = 1 AND rcc.key_before <= rcc.threshold
              THEN 1 ELSE 0 END AS completes_run
  FROM {FQ}.receiver_pool rp
  JOIN {FQ}.art_size_key ak ON ak.article_code = rp.article_code
  LEFT JOIN rc_curve rcc ON rcc.store_id = rp.store_id AND rcc.generic_article = rp.generic_article
  WHERE rp.receiver_can_take > 0
),
di AS (
  -- Donor rank (validation points 6/8): SLOWEST seller gives first — size ROS, then style (parent) ROS so a
  -- store that sells the style well gives last even when this size is dead there. Grade plays no part.
  -- Then largest giveable (fewer split shipments), higher cover, store_id.
  SELECT *, SUM(donor_can_give) OVER (
             PARTITION BY country, article_code, serve_bu
             ORDER BY donor_ros ASC, donor_parent_ros ASC, donor_can_give DESC, cover_days DESC, store_id ASC
             ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS d_end
  FROM d
),
di2 AS (SELECT *, d_end - donor_can_give AS d_start FROM di),
ri AS (   -- receiver rank: demand_priority (OOS lost-sales 0 → in-stock 1 → A+ 2) first, then completion boost,
          -- then demand (ROS), then cover (intransit-aware), then store_id (deterministic total order)
  SELECT *, SUM(receiver_can_take) OVER (
             PARTITION BY country, article_code, bu
             -- business 2026-09-22: ROS beats full-size completion — a receiver that SELLS more wins the stock
             -- before one that would merely complete its size display (ros DESC now precedes completes_run DESC).
             ORDER BY demand_priority ASC, ros DESC, completes_run DESC, receiver_cover_incl_intransit ASC,
                      {GRK('store_grade')} ASC, store_id ASC   -- tie-break: prefer BEACON/JORDAN, then A+, ...
             ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS r_end
  FROM r
),
ri2 AS (SELECT *, r_end - receiver_can_take AS r_start FROM ri),
raw AS (
SELECT
  ri2.r_start AS recv_order,
  di2.country, di2.generic_article, di2.article_code, di2.product_size,
  di2.store_id AS donor_store, di2.store_name AS donor_store_name, di2.bu AS donor_bu, di2.store_grade AS donor_grade,
  di2.classification AS donor_class, di2.cover_days AS donor_cover_days, di2.donor_ros,
  di2.effective_stock AS donor_effective_stock, di2.donor_can_give, di2.unit_cost_aed,
  ri2.store_id AS receiver_store, ri2.store_name AS receiver_store_name, ri2.bu AS receiver_bu, ri2.store_grade AS receiver_grade,
  ri2.ros AS receiver_ros, ri2.cover_days AS receiver_cover_days,
  ri2.effective_stock AS receiver_effective_stock, ri2.receiver_can_take,
  ri2.net_sales_per_unit AS receiver_net_sales_per_unit,
  ri2.demand_type, ri2.receiver_in_warehouse,
  FLOOR(LEAST(di2.d_end, ri2.r_end) - GREATEST(di2.d_start, ri2.r_start) + 1e-4) AS recommended_qty,
  DATE'{cfg['AS_OF_DATE']}' AS as_of_date
FROM di2
JOIN ri2
  ON di2.country     = ri2.country
 AND di2.article_code = ri2.article_code
 AND di2.serve_bu     = ri2.bu
 AND LEAST(di2.d_end, ri2.r_end) > GREATEST(di2.d_start, ri2.r_start)
WHERE FLOOR(LEAST(di2.d_end, ri2.r_end) - GREATEST(di2.d_start, ri2.r_start) + 1e-4) > 0
),
t AS (   -- fast-donor keep: lines to a SLOWER receiver share only the donor's stock above KEEP days of its own sales,
         -- after what it already gives to equal/faster receivers; trimmed in receiver order.
  SELECT *,
    CASE WHEN COALESCE(donor_ros, 0) > COALESCE(receiver_ros, 0) THEN 1 ELSE 0 END AS to_slower,
    SUM(CASE WHEN COALESCE(donor_ros, 0) > COALESCE(receiver_ros, 0) THEN 0 ELSE recommended_qty END)
      OVER (PARTITION BY country, donor_store, article_code) AS ok_qty,
    COALESCE(SUM(CASE WHEN COALESCE(donor_ros, 0) > COALESCE(receiver_ros, 0) THEN recommended_qty ELSE 0 END)
      OVER (PARTITION BY country, donor_store, article_code ORDER BY recv_order, receiver_store
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS slow_before
  FROM raw
),
t2 AS (
  SELECT * EXCEPT (recommended_qty),
    CAST(CASE WHEN to_slower = 0 THEN recommended_qty
              ELSE LEAST(recommended_qty,
                         GREATEST(0, FLOOR(donor_effective_stock - donor_ros * {KEEP} - ok_qty + 1e-4) - slow_before))
         END AS BIGINT) AS recommended_qty
  FROM t
),
p1 AS (SELECT {MCOLS}, recommended_qty, as_of_date FROM t2 WHERE recommended_qty > 0),
-- PASS 2 (review 2026-11-26): the trim above can leave a receiver unserved while a later donor still has free stock.
-- Offer each receiver's unmet need to every donor's FREE tranche — stock above KEEP days of its own sales, less what
-- it already gives in pass 1 — which any receiver may take, so pass 2 needs no trim. Same ranking as pass 1.
g1 AS (SELECT donor_store, article_code, SUM(recommended_qty) AS q FROM p1 GROUP BY donor_store, article_code),
h1 AS (SELECT receiver_store, article_code, SUM(recommended_qty) AS q FROM p1 GROUP BY receiver_store, article_code),
d2 AS (
  SELECT d.*, GREATEST(0, LEAST(FLOOR(d.donor_can_give + 1e-4), FLOOR(d.effective_stock - d.donor_ros * {KEEP} + 1e-4))
                          - COALESCE(g1.q, 0)) AS supply2
  FROM d LEFT JOIN g1 ON g1.donor_store = d.store_id AND g1.article_code = d.article_code
),
r2 AS (
  SELECT r.*, r.receiver_can_take - COALESCE(h1.q, 0) AS need2
  FROM r LEFT JOIN h1 ON h1.receiver_store = r.store_id AND h1.article_code = r.article_code
),
di_b AS (
  SELECT *, SUM(supply2) OVER (PARTITION BY country, article_code, serve_bu
             ORDER BY donor_ros ASC, donor_parent_ros ASC, donor_can_give DESC, cover_days DESC, store_id ASC
             ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS d_end
  FROM d2 WHERE supply2 > 0
),
ri_b AS (
  SELECT *, SUM(need2) OVER (PARTITION BY country, article_code, bu
             ORDER BY demand_priority ASC, ros DESC, completes_run DESC, receiver_cover_incl_intransit ASC,
                      {GRK('store_grade')} ASC, store_id ASC
             ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS r_end
  FROM r2 WHERE need2 > 0
),
p2 AS (
  SELECT
    a.country, a.generic_article, a.article_code, a.product_size,
    a.store_id AS donor_store, a.store_name AS donor_store_name, a.bu AS donor_bu, a.store_grade AS donor_grade,
    a.classification AS donor_class, a.cover_days AS donor_cover_days, a.donor_ros,
    a.effective_stock AS donor_effective_stock, a.donor_can_give, a.unit_cost_aed,
    b.store_id AS receiver_store, b.store_name AS receiver_store_name, b.bu AS receiver_bu, b.store_grade AS receiver_grade,
    b.ros AS receiver_ros, b.cover_days AS receiver_cover_days,
    b.effective_stock AS receiver_effective_stock, b.receiver_can_take,
    b.net_sales_per_unit AS receiver_net_sales_per_unit,
    b.demand_type, b.receiver_in_warehouse,
    CAST(FLOOR(LEAST(a.d_end, b.r_end) - GREATEST(a.d_end - a.supply2, b.r_end - b.need2) + 1e-4) AS BIGINT) AS recommended_qty,
    DATE'{cfg['AS_OF_DATE']}' AS as_of_date
  FROM di_b a JOIN ri_b b
    ON a.country = b.country AND a.article_code = b.article_code AND a.serve_bu = b.bu
   AND LEAST(a.d_end, b.r_end) > GREATEST(a.d_end - a.supply2, b.r_end - b.need2)
)
SELECT {MCOLS}, CAST(SUM(recommended_qty) AS BIGINT) AS recommended_qty, as_of_date
FROM (SELECT * FROM p1 UNION ALL SELECT * FROM p2 WHERE recommended_qty > 0)
GROUP BY {MCOLS}, as_of_date
HAVING SUM(recommended_qty) > 0
""")

# COMMAND ----------
display(spark.sql(f"""
  SELECT country, COUNT(*) match_lines, COUNT(DISTINCT donor_store) donors,
         COUNT(DISTINCT receiver_store) receivers, SUM(recommended_qty) units
  FROM {FQ}.match_sized GROUP BY country ORDER BY units DESC
"""))
