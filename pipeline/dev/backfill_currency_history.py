"""One-off: correct the AED sales values archived before the currency fix (02_ros_cover_classify, 2026-11-26).

Before the fix 02 converted with `txn_net_amount * exchange_rate`; `exchange_rate` is LOCAL per AED (KWD 0.081,
BHD 0.103, OMR 0.105, SAR 1.023, QAR 0.991), so the stored value was local x fx instead of local / fx, i.e. off by fx^2.
GCC currencies are pegged, so dividing the stored value by fx^2 recovers AED.

Touched (only columns derived from 02 net sales; cost and DC-replen values were already AED):
  recommendations_history: receiver_net_sales_per_unit, expected_sales_uplift, net_benefit (= uplift - movement_cost)
  run_stats_history:       total_expected_uplift, total_net_benefit (re-summed from the corrected lines)
Rows: country <> 'AE', START <= run_ts < CUTOFF, in runs that are actually wrong. The bug entered between 3 Aug 2026
(last correct dev run 20260803T131149Z, KW/BH/OM price/cost ~3) and 10 Aug (first wrong, ~0.02); runs before it are
right and must not be touched. Per-run guard: a run whose KW/BH/OM median price/cost >= 0.5 is already AED -> skipped.
Idempotent via currency_backfill_log.

Usage: python backfill_currency_history.py <schema> <start> <cutoff> [--apply]   (timestamps 'YYYY-MM-DD HH:MM:SS' UTC)
  dev : nike_consolidation_dev '2026-08-04 00:00:00' '2026-11-26 10:17:00' --apply   (done 2026-11-26)
  prod: nike_consolidation '2026-08-04 00:00:00' '<prod deploy time of the fixed 02>' — NOT run; dry-run first, needs
        sign-off with the prod deploy.
Without --apply it only prints the before/after totals.
"""
import os
import sys

os.environ["PATH"] = os.path.expanduser("~/.local/bin") + ":" + os.environ["PATH"]
from databricks.sdk import WorkspaceClient

WH = "1c9706d9594f1f2f"
schema, start, cutoff = sys.argv[1], sys.argv[2], sys.argv[3]
apply = "--apply" in sys.argv
FQ = f"sports_analytics_test.{schema}"
w = WorkspaceClient(profile="gmg-sso")


def sql(q):
    r = w.statement_execution.execute_statement(warehouse_id=WH, statement=q, wait_timeout="50s")
    while r.status.state.value in ("PENDING", "RUNNING"):
        r = w.statement_execution.get_statement(r.statement_id)
    if r.status.state.value != "SUCCEEDED":
        raise RuntimeError(f"{q[:90]}: {r.status.error.message if r.status.error else r.status.state}")
    return r.result.data_array if r.result and r.result.data_array else []


sql(f"CREATE TABLE IF NOT EXISTS {FQ}.currency_backfill_log (tbl STRING, cutoff STRING, rows_fixed BIGINT, done_at TIMESTAMP)")
if sql(f"SELECT 1 FROM {FQ}.currency_backfill_log WHERE tbl = 'recommendations_history'"):
    sys.exit("already backfilled (see currency_backfill_log) — nothing to do")

# fx per country = average exchange rate on the stores' own sales (pegged, so effectively constant)
FX = f"""(SELECT e.country, AVG(s.exchange_rate) AS fx
          FROM sap_gmg_datalake.silver.fct_sap_sales_detail_v s
          JOIN (SELECT DISTINCT store_id, country FROM {FQ}.effective_stock) e ON e.store_id = s.site_code
          WHERE s.txn_date > date_sub(current_date(), 90) AND s.exchange_rate > 0
          GROUP BY e.country HAVING e.country <> 'AE')"""
print("fx (local per AED):", sql(FX.strip()[1:-1]))
BAD = f"""(SELECT run_id FROM {FQ}.recommendations_history
           WHERE run_ts >= TIMESTAMP'{start}' AND run_ts < TIMESTAMP'{cutoff}' GROUP BY run_id
           HAVING COALESCE(PERCENTILE(CASE WHEN country IN ('KW', 'BH', 'OM') AND receiver_net_sales_per_unit > 0
                    THEN receiver_net_sales_per_unit / NULLIF(unit_cost_aed, 0) END, 0.5), 0) < 0.5)"""
SRC = f"(SELECT f.country, f.fx, b.run_id FROM {FX} f CROSS JOIN {BAD} b)"   # MERGE needs the run list in the source
SCOPE = "t.country = fx.country AND t.run_id = fx.run_id"
before = sql(f"""SELECT t.country, COUNT(*), ROUND(SUM(t.expected_sales_uplift)), ROUND(SUM(t.expected_sales_uplift / (fx.fx * fx.fx)))
                 FROM {FQ}.recommendations_history t JOIN {SRC} fx ON {SCOPE} GROUP BY 1 ORDER BY 1""")
print("country, rows, uplift stored, uplift corrected:")
for r in before:
    print("  ", r)
if not apply:
    sys.exit("dry run — pass --apply to write")

n = sum(int(r[1]) for r in before)
sql(f"""MERGE INTO {FQ}.recommendations_history t USING {SRC} fx ON {SCOPE}
        WHEN MATCHED THEN UPDATE SET
          t.receiver_net_sales_per_unit = t.receiver_net_sales_per_unit / (fx.fx * fx.fx),
          t.expected_sales_uplift = ROUND(t.expected_sales_uplift / (fx.fx * fx.fx), 2),
          t.net_benefit = ROUND(t.expected_sales_uplift / (fx.fx * fx.fx) - COALESCE(t.movement_cost, 0), 2)""")
sql(f"""MERGE INTO {FQ}.run_stats_history t
        USING (SELECT run_id, ROUND(SUM(expected_sales_uplift), 2) AS up, ROUND(SUM(net_benefit), 2) AS nb
               FROM {FQ}.recommendations_history WHERE run_id IN {BAD} GROUP BY run_id) r
        ON t.run_id = r.run_id
        WHEN MATCHED THEN UPDATE SET t.total_expected_uplift = r.up, t.total_net_benefit = r.nb""")
sql(f"""INSERT INTO {FQ}.currency_backfill_log VALUES
        ('recommendations_history', '{start} .. {cutoff}', {n}, current_timestamp()),
        ('run_stats_history', '{start} .. {cutoff}', NULL, current_timestamp())""")
print(f"done: {n:,} recommendation rows corrected; run totals re-summed")
