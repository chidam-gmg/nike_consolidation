"""Post-run checks on a dev engine run: invariants + the 2026-12-06 fixes (business validation of 30 Nov).

Usage: python check_run.py <run_id> [schema]      (schema defaults to nike_consolidation_dev)
"""
import os
import sys

os.environ["PATH"] = os.path.expanduser("~/.local/bin") + ":" + os.environ["PATH"]
from databricks.sdk import WorkspaceClient

R = sys.argv[1]
D = f"sports_analytics_test.{sys.argv[2] if len(sys.argv) > 2 else 'nike_consolidation_dev'}"
w = WorkspaceClient(profile="gmg-sso")


def one(q):
    r = w.statement_execution.execute_statement(warehouse_id="1c9706d9594f1f2f", statement=q, wait_timeout="50s")
    while r.status.state.value in ("PENDING", "RUNNING"):
        r = w.statement_execution.get_statement(r.statement_id)
    if r.status.state.value != "SUCCEEDED":
        return f"ERR {r.status.error.message[:200] if r.status.error else r.status.state}"
    rows = r.result.data_array if r.result and r.result.data_array else []
    return rows[0][0] if rows else None


IBT = f"(SELECT * FROM {D}.recommendations_history WHERE run_id = '{R}')"
DC = f"(SELECT * FROM {D}.replen_recommendations_history WHERE run_id = '{R}' AND recommended_qty >= 1)"
SOLD = f"(SELECT store_id, generic_article FROM {D}.sales_demand GROUP BY 1, 2 HAVING SUM(units_sold) > 0)"
Q = {
    "run totals IBT lines / qty": f"SELECT CONCAT(COUNT(*), ' / ', SUM(recommended_qty)) FROM {IBT}",
    "run totals DC lines / qty": f"SELECT CONCAT(COUNT(*), ' / ', SUM(recommended_qty)) FROM {DC}",
    "partition reconciles": f"SELECT CAST(partition_reconciles AS STRING) FROM {D}.run_stats_history WHERE run_id = '{R}'",
    "donor over-give (must be 0)": f"""SELECT COUNT(*) FROM (SELECT donor_store, article, SUM(recommended_qty) q FROM {IBT} GROUP BY 1, 2) o
        JOIN {D}.effective_stock e ON e.store_id = o.donor_store AND e.article_code = o.article WHERE o.q > e.effective_stock""",
    "FIX1 A+ lines to a store not selling the style (must be 0)": f"""SELECT COUNT(*) FROM {IBT} r
        LEFT JOIN {SOLD} s ON s.store_id = r.receiver_store AND s.generic_article = r.parent_article
        WHERE r.demand_type = 'APLUS_CURVE' AND s.store_id IS NULL""",
    "FIX1 A+ lines left (sold the style)": f"SELECT COUNT(*) FROM {IBT} WHERE demand_type = 'APLUS_CURVE'",
    "FIX1 IBT lines to a store not selling the style": f"""SELECT COUNT(*) FROM {IBT} r
        LEFT JOIN {SOLD} s ON s.store_id = r.receiver_store AND s.generic_article = r.parent_article WHERE s.store_id IS NULL""",
    "FIX2 size sells but style ros 0 (must be 0)": f"""SELECT COUNT(*) FROM {IBT}
        WHERE receiver_ros > 0 AND COALESCE(receiver_parent_ros, 0) = 0""",
    "FIX2 receiver style ros < size ros (must be 0)": f"""SELECT COUNT(*) FROM {IBT}
        WHERE receiver_parent_ros + 1e-3 < receiver_ros""",
    "FIX3 store x style both giving and receiving IBT (must be 0)": f"""SELECT COUNT(*) FROM
        (SELECT DISTINCT donor_store s, parent_article p FROM {IBT}) d JOIN (SELECT DISTINCT receiver_store s, parent_article p FROM {IBT}) v USING (s, p)""",
    "FIX3 DC lines to a store giving the style (must be 0)": f"""SELECT COUNT(*) FROM {DC} c
        JOIN (SELECT DISTINCT donor_store, parent_article FROM {IBT}) g ON g.donor_store = c.receiver_store AND g.parent_article = c.parent_article""",
    "FIX3 not-moved 'needs other sizes' lines / units": f"""SELECT CONCAT(COUNT(*), ' / ', SUM(effective_stock)) FROM {D}.not_moved
        WHERE not_moved_reason = 'Not moved - store needs other sizes of this style'""",
    "FIX3 DC not replenished STORE_GIVES_STYLE": f"SELECT COUNT(*) FROM {D}.replen_not_replenished WHERE not_replenished_reason = 'STORE_GIVES_STYLE'",
    "giver style faster than receiver (lines)": f"""SELECT COUNT(*) FROM {IBT}
        WHERE COALESCE(donor_parent_ros, 0) > COALESCE(receiver_parent_ros, 0)""",
    "TD-12 consolidation over cap (must be 0)": f"""WITH c AS (SELECT receiver_store, article, MAX(receiver_ros) ros, SUM(recommended_qty) q FROM {IBT}
        GROUP BY 1, 2 HAVING MAX(CASE WHEN reshape_action IN ('DONOR_ALREADY_CUT', 'RESHAPED_FULL_RUN') THEN 1 ELSE 0 END) = 1)
        SELECT COUNT(*) FROM c LEFT JOIN {D}.effective_stock e ON e.store_id = c.receiver_store AND e.article_code = c.article
        LEFT JOIN {D}.store_intransit it ON it.store_id = c.receiver_store AND it.article_code = c.article
        WHERE COALESCE(e.effective_stock, 0) + COALESCE(it.intransit_qty, 0) + c.q > GREATEST(CEIL(COALESCE(c.ros, 0) * 14 - 1e-3), 1)
          AND COALESCE(e.effective_stock, 0) + COALESCE(it.intransit_qty, 0) < GREATEST(CEIL(COALESCE(c.ros, 0) * 14 - 1e-3), 1)""",
    "return_to_dc lines / units": f"SELECT CONCAT(COUNT(*), ' / ', SUM(return_qty)) FROM {D}.return_to_dc_history WHERE run_id = '{R}'",
}
for k, q in Q.items():
    print(f"{k:62s}{one(q)}")
