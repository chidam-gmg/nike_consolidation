"""Week-2 checks (business rules of 8 Dec in the engine): run right after a dev run with BUSINESS_RULES_ON = Y,
because capacity_recv_block / warehouse_stock / replen_demand are the latest run's working tables.

Usage: python check_week2.py <run_id_rules_on> [<run_id_rules_off>]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from sq import sql  # noqa: E402

ON = sys.argv[1]
OFF = sys.argv[2] if len(sys.argv) > 2 else None
D = "sports_analytics_test.nike_consolidation_dev"
IBT = f"(SELECT * FROM {D}.recommendations_history WHERE run_id = '{ON}')"
DC = f"(SELECT * FROM {D}.replen_recommendations_history WHERE run_id = '{ON}' AND recommended_qty >= 1)"
DCS = 50


def one(q):
    c, r = sql(q)
    return r[0][0] if r else None


Q = {
    "R-18 IBT lines into a capacity-blocked store x style (must be 0)":
        f"""SELECT COUNT(*) FROM {IBT} r JOIN {D}.capacity_recv_block b
            ON b.store_id = r.receiver_store AND b.generic_article = r.parent_article""",
    "R-18 DC lines into a capacity-blocked store x style (must be 0)":
        f"""SELECT COUNT(*) FROM {DC} r JOIN {D}.capacity_recv_block b
            ON b.store_id = r.receiver_store AND b.generic_article = r.parent_article
            WHERE NOT (r.reason = 'REPLEN_FULL_SIZE' AND b.capacity_band = 'OVER_SOFT')""",
    "R-18 store x style pairs blocked by capacity (hard / soft)":
        f"""SELECT CONCAT(SUM(CASE WHEN capacity_band = 'OVER_HARD' THEN 1 ELSE 0 END), ' / ',
                          SUM(CASE WHEN capacity_band = 'OVER_SOFT' THEN 1 ELSE 0 END)) FROM {D}.capacity_recv_block""",
    f"R-20 IBT lines for a size the DC holds > {DCS} of (must be 0)":
        f"""SELECT COUNT(*) FROM {IBT} r JOIN {D}.warehouse_stock w ON w.country = r.country AND w.article_code = r.article
            WHERE w.wh_atp > {DCS}""",
    f"R-20 IBT lines for a size the DC holds 1-{DCS} of (now allowed)":
        f"""SELECT COUNT(*) FROM {IBT} r JOIN {D}.warehouse_stock w ON w.country = r.country AND w.article_code = r.article
            WHERE w.wh_atp BETWEEN 1 AND {DCS}""",
    "R-20 store x size getting both IBT and DC where DC <= 50 (DC trimmed, should be small)":
        f"""SELECT COUNT(*) FROM (SELECT receiver_store, article, SUM(recommended_qty) q FROM {IBT} GROUP BY 1, 2) i
            JOIN {DC} d ON d.receiver_store = i.receiver_store AND d.article = i.article
            WHERE d.source_available <= {DCS}""",
    "R-21 DC lines using the tier size MIN as floor (presentation_floor = 2)":
        f"SELECT COUNT(*) FROM {DC} WHERE presentation_floor = 2",
    "R-17 IBT lines without a receiver tier (must be 0)":
        f"SELECT COUNT(*) FROM {IBT} WHERE receiver_tier IS NULL",
    "R-17 DC lines without a store tier (must be 0)":
        f"SELECT COUNT(*) FROM {DC} WHERE store_tier IS NULL",
    "R-21 IBT auto-approve Y / N":
        f"""SELECT CONCAT(SUM(CASE WHEN auto_approve = 'Y' THEN 1 ELSE 0 END), ' / ',
                          SUM(CASE WHEN auto_approve = 'N' THEN 1 ELSE 0 END)) FROM {IBT}""",
    "R-21 DC auto-approve Y / N":
        f"""SELECT CONCAT(SUM(CASE WHEN auto_approve = 'Y' THEN 1 ELSE 0 END), ' / ',
                          SUM(CASE WHEN auto_approve = 'N' THEN 1 ELSE 0 END)) FROM {DC}""",
    "R-21 auto-approved DC lines above the size MAX (must be 0)":
        f"SELECT COUNT(*) FROM {DC} WHERE auto_approve = 'Y' AND store_atp_after + store_intransit > size_max",
    "R-25 Egypt IBT / DC lines":
        f"""SELECT CONCAT((SELECT COUNT(*) FROM {IBT} WHERE country = 'EG'), ' / ', (SELECT COUNT(*) FROM {DC} WHERE country = 'EG'))""",
    "Egypt DC lines sourced outside Egypt (must be 0)":
        f"SELECT COUNT(*) FROM {DC} WHERE country = 'EG' AND source NOT LIKE '%EGY%'",
}
w = max(len(k) for k in Q)
for k, q in Q.items():
    try:
        v = one(q)
    except Exception as e:  # report, keep going
        v = f"ERR {str(e)[:120]}"
    print(f"{k:<{w}}  {v}")

if OFF:
    print("\nRules OFF vs ON (same day, same data)")
    for name, t, extra in [("IBT", "recommendations_history", ""), ("DC", "replen_recommendations_history", "AND recommended_qty >= 1")]:
        c, r = sql(f"""SELECT run_id, country, COUNT(*) lines, SUM(recommended_qty) qty FROM {D}.{t}
                       WHERE run_id IN ('{OFF}', '{ON}') {extra} GROUP BY 1, 2""")
        df = {}
        for run, ctry, ln, q in r:
            df.setdefault(ctry, {})[run] = (int(ln), int(float(q)))
        tot = {OFF: [0, 0], ON: [0, 0]}
        print(f"  {name:<4}{'country':<8}{'off lines/qty':>16}{'on lines/qty':>16}")
        for ctry in sorted(df):
            o = df[ctry].get(OFF, (0, 0)); n = df[ctry].get(ON, (0, 0))
            for k, v in ((OFF, o), (ON, n)):
                tot[k][0] += v[0]; tot[k][1] += v[1]
            print(f"  {'':<4}{ctry:<8}{f'{o[0]}/{o[1]}':>16}{f'{n[0]}/{n[1]}':>16}")
        print(f"  {'':<4}{'TOTAL':<8}{f'{tot[OFF][0]}/{tot[OFF][1]}':>16}{f'{tot[ON][0]}/{tot[ON][1]}':>16}")
