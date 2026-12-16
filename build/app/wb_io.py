"""Data access for the Stock Movement workbench (role pages: Allocator, Line manager, Executive).

Three movement types, always in this order:
  FIRST_ALLOCATION  DC -> store, first trip of a new article (opening pack; nl_pack_country / nl_opening_pack)
  DC_TRANSFER       DC -> store replenishment (replen_recommendations)
  IBT               store -> store (recommendations)
A transfer is one article x size from one site to another; "transfers" is the count, "qty" the units.
Decisions live in wb_decisions (one row per run x movement type x line key, latest wins); the transfers the
allocator hands to SAP live in wb_sap_sends. Reads/writes go through databricks_io.run_sql (runs as the viewer).
"""
from __future__ import annotations

import uuid
import pandas as pd

import databricks_io as dbio
from databricks_io import FQ, run_sql, REVIEW_MIN_QTY, REVIEW_MIN_AED

DEC_FQ = f"{FQ}.wb_decisions"
SEND_FQ = f"{FQ}.wb_sap_sends"
TOLERANCE_QTY = 1          # allocator changes within +-1 qty go straight to SAP (proposed; confirm with the business)
CUTOFF = "13:30"           # SAP cut-off for next-day DC pick (proposed)
MANAGER_BY = "13:00"

TYPES = ["FIRST_ALLOCATION", "DC_TRANSFER", "IBT"]
TYPE_LABEL = {"FIRST_ALLOCATION": "First allocation", "DC_TRANSFER": "DC transfer", "IBT": "IBT"}

# opening-pack settings (pipeline/newlaunch/nl_pack.py)
PACK_SETTINGS = [
    ("Pack covers the first", "3", "weeks", "Until the first DC transfer lands (COVER_WEEKS)"),
    ("Chance the pack covers demand", "80", "%", "Per store and size (PACK_SERVICE)"),
    ("Kept at the DC, at least", "40", "% of buy", "Feeds DC transfers once the article sells (RESERVE_SHARE)"),
    ("Store gets the article if it sells", "1", "% +", "Of the country's division x gender units (MIN_STORE_SHARE)"),
]


def _lit(x) -> str:
    if x is None or (isinstance(x, float) and x != x) or str(x) in ("nan", "None", "<NA>"):
        return "NULL"
    return "'" + str(x).replace("'", "''") + "'"


def _num(x) -> str:
    try:
        return "NULL" if x is None or pd.isna(x) else str(int(round(float(x))))
    except Exception:
        return "NULL"


def _nums(df: pd.DataFrame, cols) -> pd.DataFrame:
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def _ibt_src(run_id: str) -> str:
    return dbio._src("recommendations", run_id)


def _dc_src(run_id: str) -> str:
    return dbio._src("replen_recommendations", run_id)


# Auto-approval rule. SIZE_MAX (since 14 Dec) = the business rule as given in "8.12 Comments", Auto-approval rules: "Size only.
# T1 min 2 and max 5, above 5 the app should ask approval. T2 min 1 and max 3." A line is auto-approved unless it takes the
# store above its tier's size max (NFS uses Tier 2 for now). ALL = also the engine team's own triggers below (high value,
# large qty, style-speed checks, A+ display, full-size top-up), which business did not ask for.
REVIEW_RULE = "SIZE_MAX"
_SIZE_ONLY = lambda why: [x for x in why if REVIEW_RULE == "ALL" or x[1] == "Above tier size max"]
# IBT review triggers (business validation 2026-11-30: allocators found "N" lines that needed a look): high value / qty,
# receiver does not sell the style, giver sells the style faster than the receiver, A+ display-curve line (no sales asked).
_IBT_WHY = [(f"COALESCE(inventory_cost_aed, 0) >= {float(REVIEW_MIN_AED)}", "High value"),
            (f"recommended_qty >= {int(REVIEW_MIN_QTY)}", "Large qty"),
            ("COALESCE(receiver_parent_ros, 0) = 0", "Receiver does not sell the style"),
            ("COALESCE(donor_parent_ros, 0) > COALESCE(receiver_parent_ros, 0)", "Giver sells the style faster"),
            ("demand_type = 'APLUS_CURVE'", "A+ display size"),
            # R-21 (business 8 Dec, engine 12 Dec): the receiver ends above its tier's size MAX (Tier 1: 5, Tier 2 / NFS: 3)
            ("COALESCE(auto_approve, 'Y') = 'N'", "Above tier size max")]
_IBT_WHY = _SIZE_ONLY(_IBT_WHY)
_IBT_REVIEW = "(" + " OR ".join(c for c, _ in _IBT_WHY) + ")"
_IBT_REVIEW_WHY = ("concat_ws(' · ', " + ", ".join(f"IF({c}, '{t}', NULL)" for c, t in _IBT_WHY) + ")")
# DC review triggers. A full-size top-up of TOPUP_ROUTINE_QTY or less is routine unless another trigger fires (dev trial,
# 14 Dec: 1,013 of the 1,663 DC review lines were 1-unit top-ups worth AED 73 on average). 0 = every top-up needs a person.
# "Above tier size max" (R-21) is worked out from the stock itself: the engine's auto_approve flag is also 'N' on every
# top-up line, which labelled all of them as above the max.
TOPUP_ROUTINE_QTY = 1
_DC_ABOVE_MAX = ("(size_max IS NOT NULL AND COALESCE(store_atp, 0) + COALESCE(store_intransit, 0) + recommended_qty "
                 "> size_max)")
_DC_WHY = [(f"(decision IS NOT NULL AND recommended_qty > {int(TOPUP_ROUTINE_QTY)})", "Full-size top-up"),
           (f"COALESCE(recommended_qty * unit_price_aed, 0) >= {float(REVIEW_MIN_AED)}", "High value"),   # no price must not leave the line in limbo
           (f"recommended_qty >= {int(REVIEW_MIN_QTY)}", "Large qty"),
           (_DC_ABOVE_MAX, "Above tier size max")]
_DC_WHY = _SIZE_ONLY(_DC_WHY)
_DC_REVIEW = "(" + " OR ".join(c for c, _ in _DC_WHY) + ")"
_DC_REVIEW_WHY = ("concat_ws(' · ', " + ", ".join(f"IF({c}, '{t}', NULL)" for c, t in _DC_WHY) + ")")


# ---------- article hierarchy: business category (cfg_category_converter, the business team's converter), division, AH2,
# sport (SAP "Category Description"), gender, season ----------
DIMS = ["category", "division", "ah2", "sport", "gender"]          # allocator filters, in this order
DIM_LABEL = {"division": "Division", "category": "Category", "ah2": "AH2", "sport": "Sport", "gender": "Gender",
             "season": "Season & year"}


def _hier(keys_sql: str, key: str = "MATERIAL") -> str:
    """Query: one row per article (key MATERIAL) or style (key RT_CONFMAT) in keys_sql, with its hierarchy as `k` + DIMS
    + season (current SAP season, raw code, e.g. 'HOCF 2026') + orig_season (launch season, e.g. 'SPRG 2025'). category = the business category from the converter, keyed on brand + SAP category
    description + gender + division (the engine's join); 'NOT MAPPED' when the converter has no row for the key."""
    return f"""SELECT h.k, h.division, COALESCE(cc.business_category, 'NOT MAPPED') AS category, h.ah2, h.sport, h.gender, h.season,
                      h.orig_season
               FROM (SELECT {key} AS k, COALESCE(MAX(TRIM(`/BIC/ZRWGH2_T`)), 'NOT SET') AS division,
                            COALESCE(MAX(TRIM(CM_CDT3_TXTMD)), 'NOT SET') AS ah2,
                            COALESCE(MAX(TRIM(`/BIC/ZRWGH3_T`)), 'NOT SET') AS sport, COALESCE(MAX(TRIM(`/BIC/ZCHWGH5`)), 'NOT SET') AS gender,
                            -- SEASON RULE (2026-12-07): always the CURRENT season + year = RF_SEASON + RT_SEAYR, shown as the raw
                            -- SAP code (e.g. 'HOCF 2026'; matches atp_detail.season / season_year on every Nike SKU). The
                            -- ORIGINAL (launch) season = /BIC/ZCHSEASON + /BIC/ZCHSEASYR, shown separately; never mix the two.
                            COALESCE(NULLIF(CONCAT_WS(' ', MAX(UPPER(TRIM(RF_SEASON))), MAX(TRIM(RT_SEAYR))), ''), 'NOT SET') AS season,
                            COALESCE(NULLIF(CONCAT_WS(' ', MAX(UPPER(TRIM(`/BIC/ZCHSEASON`))), MAX(TRIM(`/BIC/ZCHSEASYR`))), ''),
                                     'NOT SET') AS orig_season,
                            MAX(UPPER(CONCAT(COALESCE(RF_BNDID, ''), COALESCE(`/BIC/ZRWGH3_T`, ''), COALESCE(`/BIC/ZCHWGH5`, ''),
                                             COALESCE(`/BIC/ZRWGH2_T`, '')))) AS ck
                     FROM prod_mena.gold.mena_sports_product_master_view
                     WHERE MATL_CAT = '02' AND {key} IN ({keys_sql}) GROUP BY {key}) h
               LEFT JOIN (SELECT UPPER(converter_key) AS ck, MAX(business_category) AS business_category
                          FROM {FQ}.cfg_category_converter GROUP BY 1) cc ON cc.ck = h.ck"""


# ---------- run + scope ----------
def latest_run() -> dict:
    """Latest full-scope run (all countries and categories) from run_stats_history."""
    df = run_sql(f"""SELECT run_id, run_ts, as_of_date, triggered_by FROM {FQ}.run_stats_history
                     WHERE COALESCE(country_scope, 'ALL') = 'ALL' AND COALESCE(category_scope, 'ALL') = 'ALL'
                     ORDER BY run_ts DESC LIMIT 1""")
    return df.iloc[0].to_dict() if not df.empty else {}


def store_scope() -> dict:
    """Stores the engine runs on (cfg_store_grade, the authority) vs the 71-store baseline."""
    df = run_sql(f"""
        SELECT b.country, b.store_code, b.store_name, b.grade, c.store_code IS NOT NULL AS in_run
        FROM {FQ}.cfg_store_grade_baseline b LEFT JOIN {FQ}.cfg_store_grade c USING (store_code)
        UNION ALL
        SELECT c.country, c.store_code, c.store_name, c.grade, TRUE
        FROM {FQ}.cfg_store_grade c LEFT ANTI JOIN {FQ}.cfg_store_grade_baseline b USING (store_code)""")
    df["in_run"] = df["in_run"].astype(str).str.lower().eq("true")
    by = df.groupby("country").agg(baseline=("store_code", "size"), in_run=("in_run", "sum")).reset_index()
    return {"stores": df, "by_country": by, "in_run": int(df["in_run"].sum()), "baseline": len(df),
            "countries": sorted(df.loc[df["in_run"], "country"].unique().tolist())}


def store_names() -> dict:
    df = run_sql(f"SELECT store_code, store_name FROM {FQ}.cfg_store_grade_baseline")
    return dict(zip(df["store_code"].astype(str), df["store_name"].astype(str)))


# ---------- today: totals per movement type ----------
def type_totals(run_id: str) -> pd.DataFrame:
    """Per movement type x country (country NULL = all countries) x hierarchy: SKUs (child articles) and qty, total and
    needing a person. An article has one hierarchy, so SKU counts add up across hierarchy rows (not across countries)."""
    df = run_sql(f"""
        WITH u AS (
          SELECT 'IBT' AS movement_type, country, article, recommended_qty AS qty, {_IBT_REVIEW} AS rv FROM {_ibt_src(run_id)}
          UNION ALL
          SELECT 'DC_TRANSFER', country, article, recommended_qty, {_DC_REVIEW} FROM {_dc_src(run_id)} WHERE recommended_qty >= 1),
        h AS ({_hier("SELECT article FROM u")})
        SELECT movement_type, country, h.division, h.category, h.ah2, h.sport, h.gender,
               COUNT(*) AS transfers, COUNT(DISTINCT article) AS skus, SUM(qty) AS qty,
               COUNT_IF(rv) AS review_transfers, COUNT(DISTINCT IF(rv, article, NULL)) AS review_skus,
               SUM(IF(rv, qty, 0)) AS review_qty
        FROM u LEFT JOIN h ON h.k = u.article
        GROUP BY GROUPING SETS ((movement_type, country, h.division, h.category, h.ah2, h.sport, h.gender),
                               (movement_type, h.division, h.category, h.ah2, h.sport, h.gender))""")
    return _nums(df, ["transfers", "skus", "qty", "review_transfers", "review_skus", "review_qty"])


TOP_N, EXP_DAYS = 300, 21      # top sellers = a store's top 300 styles by net sales (6 weeks); value horizon = 3 weeks


def _lines_sql(run_id: str) -> str:
    """Every proposed line (IBT + DC transfer) with its 3-week value: exp_aed = min(qty, receiver daily sales x 21) x price.
    The same basis everywhere: manager impact, proposal value, executive KPIs and drill-downs."""
    return f"""
        SELECT u.*, LEAST(u.qty, COALESCE(u.ros, 0) * {EXP_DAYS}) * COALESCE(u.price, 0) AS exp_aed FROM (
          SELECT 'IBT' AS movement_type, country, CONCAT(donor_store, '|', receiver_store, '|', article) AS line_key,
                 CAST(donor_store AS STRING) AS from_site, CAST(receiver_store AS STRING) AS to_site, parent_article, article,
                 UPPER(TRIM(division)) AS division, recommended_qty AS qty, receiver_ros AS ros,
                 COALESCE(receiver_net_sales_per_unit, expected_sales_uplift / NULLIF(recommended_qty, 0)) AS price,
                 COALESCE(donor_ros, 0) = 0 AS zero_seller, inventory_cost_aed AS cost_aed, reason, {_IBT_REVIEW} AS review
          FROM {_ibt_src(run_id)}
          UNION ALL
          SELECT 'DC_TRANSFER', country, CONCAT(source, '|', receiver_store, '|', article), CAST(source AS STRING),
                 CAST(receiver_store AS STRING), parent_article, article, UPPER(TRIM(division)), recommended_qty, demand_rate_day,
                 unit_price_aed, FALSE, 0, reason, {_DC_REVIEW}
          FROM {_dc_src(run_id)} WHERE recommended_qty >= 1) u"""


def proposal_value(run_id: str) -> pd.DataFrame:
    """Every proposed line with what it is worth over the next 3 weeks (the Beacon top-seller method):
    exp_aed = min(qty, receiver daily sales x 21) x price — the sales at risk if the line is not actioned.
    top_rank = the style's rank by net sales at the receiving store (last 6 weeks, top 300 only);
    zero_seller = the giving store sold none of it (IBT), cost_aed = that stock at cost."""
    df = run_sql(f"""
        WITH s AS (SELECT site_code AS store, variant_article_code AS a,
                          SUM(txn_net_amount / NULLIF(exchange_rate, 0)) AS ns   -- AED (exchange_rate = local per AED)
                   FROM sap_gmg_datalake.silver.fct_sap_sales_detail_v
                   WHERE txn_date >= date_sub(current_date(), 42) AND distr_channel = '10'
                     AND site_code IN (SELECT CAST(store_code AS STRING) FROM {FQ}.cfg_store_grade) GROUP BY 1, 2),
        m AS (SELECT MATERIAL AS a, MAX(RT_CONFMAT) AS parent FROM prod_mena.gold.mena_sports_product_master_view
              WHERE MATL_CAT = '02' AND MATERIAL IN (SELECT a FROM s) GROUP BY 1),
        top AS (SELECT * FROM (SELECT store, parent, ROW_NUMBER() OVER (PARTITION BY store ORDER BY SUM(ns) DESC) AS rk
                               FROM s JOIN m USING (a) GROUP BY store, parent) WHERE rk <= {TOP_N}),
        u AS ({_lines_sql(run_id)})
        SELECT u.*, top.rk AS top_rank FROM u LEFT JOIN top ON top.store = u.to_site AND top.parent = u.parent_article""")
    df = _nums(df, ["qty", "ros", "price", "cost_aed", "exp_aed", "top_rank"])
    for c in ("zero_seller", "review"):
        df[c] = df[c].astype(str).str.lower() == "true"
    return df


SEASON_IDX = {"SPRG": 0, "SUMR": 1, "FALL": 2, "HOLI": 3, "SPCF": 0, "SUCF": 1, "FACF": 2, "HOCF": 3}


def store_freshness() -> pd.DataFrame:
    """Store stock (qty, cost) per store x division x article season, for the freshness view (in season, season -1 ...)."""
    df = run_sql(f"""
        WITH e AS (SELECT CAST(store_id AS STRING) AS store, article_code AS a, effective_stock AS q,
                          effective_stock * unit_cost_aed AS cost
                   FROM {FQ}.effective_stock WHERE effective_stock > 0),
        m AS (SELECT MATERIAL AS a, MAX(TRIM(`/BIC/ZRWGH2_T`)) AS division, MAX(RT_SEAYR) AS yr, MAX(UPPER(TRIM(RF_SEASON))) AS seas
              FROM prod_mena.gold.mena_sports_product_master_view WHERE MATL_CAT = '02' AND MATERIAL IN (SELECT a FROM e) GROUP BY 1)
        SELECT e.store, COALESCE(m.division, 'NOT SET') AS division, m.yr, m.seas, SUM(e.q) AS qty, SUM(e.cost) AS cost_aed
        FROM e LEFT JOIN m USING (a) GROUP BY ALL""")
    return _nums(df, ["qty", "cost_aed"])


def flow_totals(run_id: str) -> pd.DataFrame:
    """Proposed lines and qty per movement type x route (country, from, to), and how much of it needs a person (review).
    Everything else is pushed by the engine without review."""
    df = run_sql(f"""
        SELECT 'IBT' AS movement_type, country, CAST(donor_store AS STRING) AS from_site, CAST(receiver_store AS STRING) AS to_site,
               UPPER(TRIM(division)) AS division,
               COUNT(*) AS lines, SUM(recommended_qty) AS qty, COUNT_IF({_IBT_REVIEW}) AS review_lines,
               SUM(IF({_IBT_REVIEW}, recommended_qty, 0)) AS review_qty
        FROM {_ibt_src(run_id)} GROUP BY ALL
        UNION ALL
        SELECT 'DC_TRANSFER', country, CAST(source AS STRING), CAST(receiver_store AS STRING), UPPER(TRIM(division)),
               COUNT(*), SUM(recommended_qty),
               COUNT_IF({_DC_REVIEW}), SUM(IF({_DC_REVIEW}, recommended_qty, 0))
        FROM {_dc_src(run_id)} WHERE recommended_qty >= 1 GROUP BY ALL""")
    return _nums(df, ["lines", "qty", "review_lines", "review_qty"])


def decision_counts(run_id: str) -> pd.DataFrame:
    df = run_sql(f"""
        SELECT movement_type, status, mgr_decision, COUNT(*) AS n, SUM(qty) AS qty, SUM(proposed_qty) AS proposed
        FROM {DEC_FQ} WHERE run_id = {_lit(run_id)} AND movement_type <> 'RETURN_TO_DC' GROUP BY ALL""")
    return _nums(df, ["n", "qty", "proposed"])


# ---------- review queue (transfers that need the allocator) ----------
def review_queue(run_id: str, movement_type: str) -> pd.DataFrame:
    rid = _lit(run_id)
    if movement_type == "IBT":
        body = f"""
          SELECT 'IBT' AS movement_type, country, CONCAT(donor_store, '|', receiver_store, '|', article) AS line_key,
                 parent_article, COALESCE(generic_article_name, article_name) AS name, article, size,
                 donor_store AS from_site, receiver_store AS to_site, CAST(recommended_qty AS INT) AS proposed_qty,
                 ROUND(inventory_cost_aed, 0) AS value_aed,
                 {_IBT_REVIEW_WHY} AS review_reason,
                 CONCAT_WS(' · ', movement_note,
                           CONCAT('giver cover ', ROUND(donor_cover_days, 0), 'd → receiver cover ', ROUND(receiver_cover_days, 0), 'd'),
                           CONCAT('receiver run ', receiver_run_before, ' → ', receiver_run_after, ' sizes'),
                           receiver_size_status_post_move) AS why
          FROM {_ibt_src(run_id)} WHERE {_IBT_REVIEW}"""
    else:
        body = f"""
          SELECT 'DC_TRANSFER' AS movement_type, country, CONCAT(source, '|', receiver_store, '|', article) AS line_key,
                 parent_article, generic_article_name AS name, article, size, source AS from_site,
                 receiver_store AS to_site, CAST(recommended_qty AS INT) AS proposed_qty,
                 ROUND(recommended_qty * unit_price_aed, 0) AS value_aed,
                 {_DC_REVIEW_WHY} AS review_reason,
                 CONCAT_WS(' · ', reason, CONCAT('store has ', CAST(store_atp AS INT), ', needs ', CAST(store_need AS INT)),
                           CONCAT('DC has ', CAST(source_available AS INT)),
                           CONCAT(ROUND(demand_rate_day, 2), ' a day')) AS why
          FROM {_dc_src(run_id)} WHERE recommended_qty >= 1 AND {_DC_REVIEW}"""
    df = run_sql(f"""
        WITH u AS ({body}), h AS ({_hier("SELECT article FROM u")})
        SELECT u.*, d.status, d.qty AS decided_qty, d.reason, d.decided_by, d.mgr_decision, d.mgr_note, img.url AS img,
               h.division, h.category, h.ah2, h.sport, h.gender
        FROM u LEFT JOIN {DEC_FQ} d ON d.run_id = {rid} AND d.movement_type = u.movement_type AND d.line_key = u.line_key
        LEFT JOIN h ON h.k = u.article
        LEFT JOIN (SELECT parent, MAX(url) AS url FROM {FQ}.dim_product_image WHERE url IS NOT NULL GROUP BY parent) img
          ON img.parent = u.parent_article
        ORDER BY CASE WHEN d.status IS NULL OR d.mgr_decision = 'SENT_BACK' THEN 0 ELSE 1 END, value_aed DESC""")
    return _nums(df, ["proposed_qty", "value_aed", "decided_qty"])


def decisions(run_id: str) -> pd.DataFrame:
    """This run's allocator / manager decisions, one row per line. The only read that repeats after a write: the queue
    itself (article, route, value, hierarchy) does not change during the day and is cached per run."""
    df = run_sql(f"""SELECT movement_type, line_key, status, qty AS decided_qty, reason, decided_by, mgr_decision, mgr_note
                     FROM {DEC_FQ} WHERE run_id = {_lit(run_id)}
                     QUALIFY ROW_NUMBER() OVER (PARTITION BY movement_type, line_key ORDER BY decided_at DESC) = 1""")
    return _nums(df, ["decided_qty"])


def save_decisions(run_id: str, rows: pd.DataFrame, status: str, reason: str | None, user: str) -> int:
    """Allocator decisions for queue rows. status APPROVED | CHANGED | REJECTED; a CHANGED row within the
    tolerance becomes APPROVED (goes straight to SAP). A new allocator decision clears any manager decision."""
    if rows is None or rows.empty:
        return 0
    cols = ("run_id, movement_type, line_key, parent_article, article, size, from_site, to_site, proposed_qty, qty, "
            "value_aed, review_reason, status, reason, decided_by")
    n = 0
    for i in range(0, len(rows), 300):
        vals = []
        for _, r in rows.iloc[i:i + 300].iterrows():
            qty = r.get("new_qty", r.get("proposed_qty"))
            st = status
            if status == "REJECTED":
                qty = 0
            elif status == "CHANGED" and abs(float(qty) - float(r["proposed_qty"])) <= TOLERANCE_QTY:
                st = "APPROVED"
            elif status == "APPROVED":
                qty = r["proposed_qty"]          # an edited qty only goes through "Change" (tolerance / manager)
            vals.append(f"({_lit(run_id)}, {_lit(r['movement_type'])}, {_lit(r['line_key'])}, {_lit(r.get('parent_article'))}, "
                        f"{_lit(r.get('article'))}, {_lit(r.get('size'))}, {_lit(r.get('from_site'))}, {_lit(r.get('to_site'))}, "
                        f"{_num(r['proposed_qty'])}, {_num(qty)}, {_num(r.get('value_aed'))}, {_lit(r.get('review_reason'))}, "
                        f"{_lit(st)}, {_lit(reason)}, {_lit(user)})")
        run_sql(f"""
            MERGE INTO {DEC_FQ} t
            USING (SELECT * FROM VALUES {', '.join(vals)} AS v({cols})) s
            ON t.run_id = s.run_id AND t.movement_type = s.movement_type AND t.line_key = s.line_key
            WHEN MATCHED THEN UPDATE SET qty = CAST(s.qty AS INT), status = s.status, reason = s.reason,
                 decided_by = s.decided_by, decided_at = current_timestamp(),
                 mgr_decision = NULL, mgr_note = NULL, mgr_by = NULL, mgr_at = NULL
            WHEN NOT MATCHED THEN INSERT ({cols}, decided_at)
              VALUES (s.run_id, s.movement_type, s.line_key, s.parent_article, s.article, s.size, s.from_site, s.to_site,
                      CAST(s.proposed_qty AS INT), CAST(s.qty AS INT), CAST(s.value_aed AS DOUBLE), s.review_reason,
                      s.status, s.reason, s.decided_by, current_timestamp())""")
        n += min(300, len(rows) - i)
    return n


def undo_decisions(run_id: str, rows: pd.DataFrame) -> None:
    if rows is None or rows.empty:
        return
    keys = ", ".join(_lit(f"{r['movement_type']}#{r['line_key']}") for _, r in rows.iterrows())
    run_sql(f"DELETE FROM {DEC_FQ} WHERE run_id = {_lit(run_id)} AND CONCAT(movement_type, '#', line_key) IN ({keys}) "
            f"AND mgr_decision IS NULL")


def add_transfer(run_id: str, mt: str, from_site: str, to_site: str, article: str, size: str, qty: int, reason: str,
                 user: str) -> None:
    key = f"{from_site}|{to_site}|{article}|ADDED"
    # adding the same transfer again replaces the earlier one (two rows with one key broke the Approvals page)
    run_sql(f"DELETE FROM {DEC_FQ} WHERE run_id = {_lit(run_id)} AND movement_type = {_lit(mt)} AND line_key = {_lit(key)} "
            f"AND status = 'ADDED'")
    run_sql(f"""INSERT INTO {DEC_FQ} (run_id, movement_type, line_key, article, size, from_site, to_site, proposed_qty, qty,
                review_reason, status, reason, decided_by, decided_at)
                VALUES ({_lit(run_id)}, {_lit(mt)}, {_lit(key)}, {_lit(article)}, {_lit(size)}, {_lit(from_site)},
                        {_lit(to_site)}, 0, {_num(qty)}, 'Added by allocator', 'ADDED', {_lit(reason)}, {_lit(user)},
                        current_timestamp())""")


# ---------- manager ----------
def manager_queue(run_id: str) -> pd.DataFrame:
    """Allocator changes, rejections and additions for the manager, with the engine's side of each line: article name,
    price per unit, the receiver's stock and daily sales, the engine reason. impact_aed = expected sales over 3 weeks
    gained (+) or given up (-) if the allocator's call stands (same basis as proposal_value)."""
    df = run_sql(f"""
        WITH e AS (
          SELECT 'IBT' AS mt, CONCAT(donor_store, '|', receiver_store, '|', article) AS lk,
                 COALESCE(generic_article_name, article_name) AS name,
                 COALESCE(receiver_net_sales_per_unit, expected_sales_uplift / NULLIF(recommended_qty, 0)) AS per_unit,
                 receiver_stock AS to_stock, receiver_ros AS to_ros, reason AS engine_reason
          FROM {_ibt_src(run_id)}
          UNION ALL
          SELECT 'DC_TRANSFER', CONCAT(source, '|', receiver_store, '|', article), generic_article_name, unit_price_aed,
                 store_atp, demand_rate_day, reason
          FROM {_dc_src(run_id)} WHERE recommended_qty >= 1)
        SELECT d.movement_type, d.line_key, d.parent_article, d.article, d.size, d.from_site, d.to_site, d.proposed_qty, d.qty,
               d.value_aed, d.review_reason, d.status, d.reason, d.decided_by, d.decided_at, d.mgr_decision, d.mgr_note, d.mgr_by,
               e.name, e.per_unit, e.to_stock, e.to_ros, e.engine_reason
        FROM {DEC_FQ} d LEFT JOIN e ON e.mt = d.movement_type AND e.lk = d.line_key
        WHERE d.run_id = {_lit(run_id)} AND d.status IN ('CHANGED', 'REJECTED', 'ADDED')
          AND d.movement_type <> 'RETURN_TO_DC'""")   # a rejected return just stays in store
    df = _nums(df, ["proposed_qty", "qty", "value_aed", "per_unit", "to_stock", "to_ros"])
    # impact = expected 3-week sales of the allocator's qty minus those of the proposal (both capped at what the store sells)
    cap = df["to_ros"] * EXP_DAYS
    sold = lambda qty: qty.clip(upper=cap).where(cap.notna(), qty)
    per = df["per_unit"].fillna(df["value_aed"] / df["qty"].where(df["qty"] > 0))      # added lines: their own value
    df["impact_aed"] = ((sold(df["qty"]) - sold(df["proposed_qty"].fillna(0))) * per).fillna(0)
    return df.sort_values(["mgr_decision", "impact_aed"], key=lambda c: c.isna() if c.name == "mgr_decision" else c.abs(),
                          ascending=[False, False]).reset_index(drop=True)


def save_manager(run_id: str, rows: pd.DataFrame, decision: str, note: str | None, user: str) -> int:
    """decision APPROVED (the allocator's change/rejection/addition stands) | KEPT (send the proposal) | SENT_BACK."""
    if rows is None or rows.empty:
        return 0
    keys = ", ".join(_lit(f"{r['movement_type']}#{r['line_key']}") for _, r in rows.iterrows())
    run_sql(f"""UPDATE {DEC_FQ} SET mgr_decision = {_lit(decision)}, mgr_note = {_lit(note)}, mgr_by = {_lit(user)},
                mgr_at = current_timestamp()
                WHERE run_id = {_lit(run_id)} AND CONCAT(movement_type, '#', line_key) IN ({keys})""")
    return len(rows)


def team_progress(run_id: str) -> pd.DataFrame:
    df = run_sql(f"""
        SELECT decided_by, COUNT(*) AS decided, COUNT_IF(status IN ('CHANGED', 'REJECTED', 'ADDED')) AS to_manager,
               MAX(decided_at) AS last_at
        FROM {DEC_FQ} WHERE run_id = {_lit(run_id)} AND movement_type NOT IN ('FIRST_ALLOCATION', 'RETURN_TO_DC')
        GROUP BY decided_by""")
    return _nums(df, ["decided", "to_manager"])


# ---------- send to SAP ----------
def _ready_sql(run_id: str, country: str | None = None) -> str:
    rid = _lit(run_id)
    cf = f"AND country = {_lit(country)}" if country else ""
    return f"""
        WITH u AS (
          SELECT 'IBT' AS mt, CONCAT(donor_store, '|', receiver_store, '|', article) AS line_key, parent_article, article,
                 size, donor_store AS from_site, receiver_store AS to_site, CAST(recommended_qty AS INT) AS qty,
                 {_IBT_REVIEW} AS needs_review
          FROM {_ibt_src(run_id)} WHERE 1 = 1 {cf}
          UNION ALL
          SELECT 'DC_TRANSFER', CONCAT(source, '|', receiver_store, '|', article), parent_article, article, size, source,
                 receiver_store, CAST(recommended_qty AS INT), {_DC_REVIEW}
          FROM {_dc_src(run_id)} WHERE recommended_qty >= 1 {cf}
          UNION ALL
          SELECT movement_type, line_key, parent_article, article, size, from_site, to_site, qty, TRUE
          FROM {DEC_FQ} WHERE run_id = {rid} AND status = 'ADDED'),
        d AS (SELECT * FROM {DEC_FQ} WHERE run_id = {rid}),
        r AS (
          SELECT u.mt, u.line_key, u.parent_article, u.article, u.size, u.from_site, u.to_site,
                 CASE WHEN NOT u.needs_review THEN u.qty
                      WHEN d.status = 'APPROVED' THEN d.qty
                      WHEN d.status IN ('CHANGED', 'ADDED') AND d.mgr_decision = 'APPROVED' THEN d.qty
                      WHEN d.status IN ('CHANGED', 'REJECTED') AND d.mgr_decision = 'KEPT' THEN d.proposed_qty END AS qty,
                 CASE WHEN NOT u.needs_review THEN 'Routine'
                      WHEN d.status = 'APPROVED' AND d.qty <> d.proposed_qty THEN 'Changed within tolerance'
                      WHEN d.status = 'APPROVED' THEN 'Approved'
                      WHEN d.status = 'ADDED' THEN 'Added, manager approved'
                      WHEN d.mgr_decision = 'APPROVED' THEN 'Change approved by manager'
                      ELSE 'Proposal kept by manager' END AS decision,
                 CASE WHEN NOT u.needs_review THEN 'guardrails' ELSE COALESCE(d.mgr_by, d.decided_by) END AS approved_by
          FROM u LEFT JOIN d ON d.movement_type = u.mt AND d.line_key = u.line_key)
        SELECT r.* FROM r
        WHERE r.qty > 0 AND NOT EXISTS (SELECT 1 FROM {SEND_FQ} s WHERE s.run_id = {rid} AND s.movement_type = r.mt
                                         AND s.line_key = r.line_key)"""


def ready_to_send(run_id: str, country: str | None = None) -> dict:
    df = run_sql(f"""SELECT COALESCE(mt, 'ALL') AS mt, COUNT(*) AS n, COUNT(DISTINCT article) AS skus, SUM(qty) AS qty
                     FROM ({_ready_sql(run_id, country)}) GROUP BY GROUPING SETS ((mt), ())""")
    df = _nums(df, ["n", "skus", "qty"])
    tot = df[df["mt"] == "ALL"]
    g = lambda c: int(tot[c].iloc[0]) if len(tot) and not pd.isna(tot[c].iloc[0]) else 0
    return {"transfers": g("n"), "skus": g("skus"), "qty": g("qty"), "by_type": df[df["mt"] != "ALL"]}


def send_to_sap(run_id: str, user: str, country: str | None = None) -> dict:
    send_id = f"SEND-{run_id[:8]}-{uuid.uuid4().hex[:6]}"
    run_sql(f"""INSERT INTO {SEND_FQ}
                SELECT {_lit(send_id)}, {_lit(run_id)}, mt, line_key, parent_article, article, size, from_site, to_site,
                       qty, decision, approved_by, {_lit(user)}, current_timestamp()
                FROM ({_ready_sql(run_id, country)})""")
    df = _nums(run_sql(f"SELECT COUNT(*) AS n, SUM(qty) AS qty FROM {SEND_FQ} WHERE send_id = {_lit(send_id)}"), ["n", "qty"])
    _i = lambda v: 0 if pd.isna(v) else int(v)   # nothing left to send (someone else just sent): SUM is NULL
    return {"send_id": send_id, "transfers": _i(df["n"].iloc[0]), "qty": _i(df["qty"].iloc[0])}


# ---------- return to DC (validation point 5) ----------
RET_MT = "RETURN_TO_DC"
_RET_DC = (f"(SELECT country, MIN(dc_site) AS dc_site, MIN(dc_name) AS dc_name FROM {FQ}.cfg_replen_dc "
           f"WHERE tier = 1 GROUP BY country)")   # return to the country's own tier-1 DC (UAE hub 1D00, KSA 2D22, BAH 3D31)


def return_lines(run_id: str) -> pd.DataFrame:
    """The engine's return-to-DC review list for a run (a donor of that run left with a cut run of a style it no longer
    sells — what no store took), with the allocator's decision and the DC it returns to. Empty for runs from before
    the list existed."""
    try:
        df = run_sql(f"""
            WITH r AS (SELECT * FROM {dbio._src('return_to_dc', run_id)}),
            pn AS (SELECT RT_CONFMAT AS g, MAX(TRIM(regexp_replace(TXTMD, ',[^,]*$', ''))) AS n
                   FROM prod_mena.gold.mena_sports_product_master_view
                   WHERE MATL_CAT = '02' AND RT_CONFMAT IN (SELECT generic_article FROM r) GROUP BY RT_CONFMAT),
            d AS (SELECT * FROM {DEC_FQ} WHERE run_id = {_lit(run_id)} AND movement_type = '{RET_MT}')
            SELECT '{RET_MT}' AS movement_type, CONCAT(r.store_id, '|', r.article_code) AS line_key, r.country,
                   CAST(r.store_id AS STRING) AS from_site, r.store_name, r.store_grade, dc.dc_site AS to_site, dc.dc_name,
                   r.generic_article AS parent_article, pn.n AS style_name, r.article_code AS article, r.product_size AS size,
                   r.return_qty AS proposed_qty, r.stock_value_at_cost_aed AS value_aed, r.key_sizes_left, r.threshold,
                   'Cut run, style not selling, no store took it' AS review_reason,
                   d.status, d.qty AS decided_qty, d.reason, d.decided_by, d.decided_at
            FROM r LEFT JOIN pn ON pn.g = r.generic_article
            LEFT JOIN {_RET_DC} dc ON dc.country = r.country
            LEFT JOIN d ON d.line_key = CONCAT(r.store_id, '|', r.article_code)
            ORDER BY r.store_id, r.generic_article, r.article_code""")
    except Exception:
        return pd.DataFrame()
    return _nums(df, ["proposed_qty", "value_aed", "key_sizes_left", "threshold", "decided_qty"])


def apo_file(run_id: str) -> pd.DataFrame:
    """Approved return-to-DC lines as an APO upload list: one row per store × article, grouped by store for SAP."""
    df = run_sql(f"""
        SELECT d.from_site AS store, d.to_site AS return_to_dc, d.article, d.size, d.parent_article AS style,
               d.qty, d.decided_by AS approved_by, CAST(d.decided_at AS STRING) AS approved_at, d.run_id
        FROM {DEC_FQ} d
        WHERE d.run_id = {_lit(run_id)} AND d.movement_type = '{RET_MT}' AND d.status = 'APPROVED' AND d.qty >= 1
        ORDER BY d.from_site, d.parent_article, d.article""")
    return _nums(df, ["qty"])


def sent_runs(limit: int = 20) -> pd.DataFrame:
    return run_sql(f"""SELECT run_id, MIN(sent_at) AS first_sent, COUNT(DISTINCT send_id) AS sends, COUNT(*) AS transfers,
                              SUM(qty) AS qty FROM {SEND_FQ} GROUP BY run_id ORDER BY first_sent DESC LIMIT {int(limit)}""")


def sap_file(send_id: str) -> pd.DataFrame:
    """One send as the SAP upload file: one row per transfer line (type, from, to, article, size, qty, approval)."""
    df = run_sql(f"""SELECT movement_type, from_site, to_site, article, parent_article, size, qty, decision, approved_by,
                            sent_by, sent_at, run_id, send_id
                     FROM {SEND_FQ} WHERE send_id = {_lit(send_id)} ORDER BY movement_type, from_site, to_site, article""")
    df = _nums(df, ["qty"])
    df["movement_type"] = df["movement_type"].map(TYPE_LABEL).fillna(df["movement_type"])
    return df


# ---------- SAP order upload file (business template: business_inputs_11_dec/SAP_order_upload_format.xlsx) ----------
SAP_COLS = ["Article No", "Quantity", "Delivery Date", "Supplying Site", "Issuing Sloc", "External PO number", "Batch",
            "Comments", "Receiving Site", "IBD reference", "Receiving Sloc", "G/L Account", "Cost Center",
            "Delivery Priority", "Our Reference"]
SAP_SLOC = "SL01"
SAP_COMMENT = {"DC_TRANSFER": "NIKE-DC REPLENISHMENT", "IBT": "NIKE-STORE TRANSFER"}   # to confirm with the business
SAP_DELIVERY_DAYS = 1          # delivery date = send date + 1 day (to confirm)
HUB_SITES = ["1D00", "1D01"]   # UAE hub: 1D00 first, 1D01 takes what 1D00 cannot cover


def _site(x):
    x = str(x).strip()
    return int(x) if x.isdigit() else x


def sap_upload(send_id: str | None = None, run_id: str | None = None) -> pd.DataFrame:
    """Sent transfers in the business SAP order upload layout: one row per article x supplying site x receiving site.
    A DC line is split into the DC sites that supply it: the country's own DC for the primary part, the UAE hub
    (1D00, then 1D01, by the stock each holds) for the hub part. External PO number = the send id (traceable to the run)."""
    where = f"send_id = {_lit(send_id)}" if send_id else f"run_id = {_lit(run_id)}"
    df = run_sql(f"""
        WITH s AS (SELECT * FROM {SEND_FQ} WHERE {where}),
        st AS (SELECT store_id, MAX(country) AS country FROM {FQ}.effective_stock GROUP BY store_id),
        pdc AS (SELECT country, MAX(CASE WHEN tier = 1 AND pool_id <> 'HUB' THEN dc_site END) AS primary_site
                FROM {FQ}.cfg_replen_dc GROUP BY country),
        al AS (SELECT store_id, article_code, SUM(alloc_primary) AS ap, SUM(alloc_hub) AS ah FROM (
                 SELECT store_id, article_code, alloc_primary, alloc_hub FROM {FQ}.replen_final WHERE final_qty >= 1
                 UNION ALL SELECT store_id, article_code, alloc_primary, alloc_hub FROM {FQ}.fullsize_topup) GROUP BY 1, 2)
        SELECT s.send_id, s.movement_type, s.from_site, s.to_site, s.article, s.qty, CAST(s.sent_at AS STRING) AS sent_at,
               pdc.primary_site, al.ap, al.ah
        FROM s LEFT JOIN st ON st.store_id = s.to_site LEFT JOIN pdc ON pdc.country = st.country
        LEFT JOIN al ON al.store_id = s.to_site AND al.article_code = s.article AND s.movement_type = 'DC_TRANSFER'
        ORDER BY s.movement_type, s.to_site, s.article""")
    if df.empty:
        return pd.DataFrame(columns=SAP_COLS)
    df = _nums(df, ["qty", "ap", "ah"])
    hub_left: dict = {}
    dc_arts = df.loc[df["movement_type"] == "DC_TRANSFER", "article"].unique().tolist()
    if dc_arts:
        try:
            arts = ", ".join(_lit(a) for a in dc_arts)
            sites = ", ".join(_lit(x) for x in HUB_SITES)
            h = run_sql(f"""SELECT article_code, site_code, SUM(atp_qty) AS atp FROM sap_gmg_datalake.bronze.atp_detail
                            WHERE storage_location = '{SAP_SLOC}' AND site_code IN ({sites}) AND article_code IN ({arts})
                              AND c_file_date = (SELECT MAX(c_file_date) FROM sap_gmg_datalake.bronze.atp_detail)
                            GROUP BY 1, 2""")
            hub_left = {(r.article_code, r.site_code): int(float(r.atp or 0)) for r in h.itertuples()}
        except Exception:
            hub_left = {}
    out = []
    for r in df.itertuples():
        q = int(r.qty or 0)
        if q <= 0:
            continue
        if r.movement_type != "DC_TRANSFER":
            parts = [(r.from_site, q)]
        else:
            ap, ah = (0 if pd.isna(r.ap) else int(r.ap)), (0 if pd.isna(r.ah) else int(r.ah))
            prim = None if pd.isna(r.primary_site) else r.primary_site
            if not prim:
                p_q = 0                                             # hub is this country's DC
            elif ap + ah > 0:
                p_q = q if ah == 0 else min(q, ap)                  # engine split; a changed qty fills the own DC first
            else:
                p_q = 0 if "hub" in str(r.from_site).lower() else q  # added by an allocator / older run: by its label
            parts, rem = ([(prim, p_q)] if p_q else []), q - p_q
            for site in HUB_SITES:
                take = min(rem, max(hub_left.get((r.article, site), 0), 0))
                if take > 0:
                    parts.append((site, take)); hub_left[(r.article, site)] -= take; rem -= take
            if rem > 0:                                             # stock moved since the run: leave it on the first hub site
                parts = [(s_, n + rem) if s_ == HUB_SITES[0] else (s_, n) for s_, n in parts] \
                    if any(s_ == HUB_SITES[0] for s_, _ in parts) else parts + [(HUB_SITES[0], rem)]
        when = pd.to_datetime(r.sent_at, utc=True, errors="coerce")
        deliv = "" if pd.isna(when) else (when.tz_convert("Asia/Dubai") + pd.Timedelta(days=SAP_DELIVERY_DAYS)).strftime("%d.%m.%Y")
        for site, n in parts:
            out.append({"Article No": r.article, "Quantity": int(n), "Delivery Date": deliv, "Supplying Site": _site(site),
                        "Issuing Sloc": SAP_SLOC, "External PO number": r.send_id, "Batch": None,
                        "Comments": SAP_COMMENT.get(r.movement_type, "NIKE"), "Receiving Site": _site(r.to_site)})
    return pd.DataFrame(out).reindex(columns=SAP_COLS)


def sap_upload_xlsx(df: pd.DataFrame) -> bytes:
    """The upload file as .xlsx: one sheet 'Sheet1', the template's 15 headers in row 1, values below."""
    import io
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Sheet1")
    ws.append(SAP_COLS)
    for row in df.itertuples(index=False):
        ws.append([None if (v is None or (isinstance(v, float) and pd.isna(v))) else v for v in row])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def sends(run_id: str) -> pd.DataFrame:
    df = run_sql(f"""SELECT send_id, run_id, movement_type, line_key, parent_article, article, size, from_site, to_site, qty,
                            decision, approved_by, sent_by, sent_at
                     FROM {SEND_FQ} WHERE run_id = {_lit(run_id)} ORDER BY sent_at, movement_type, from_site, to_site""")
    return _nums(df, ["qty"])


def not_sent(run_id: str) -> pd.DataFrame:
    df = run_sql(f"""SELECT movement_type, article, size, from_site, to_site, proposed_qty, status, reason, mgr_decision, mgr_note
                     FROM {DEC_FQ}
                     WHERE run_id = {_lit(run_id)} AND movement_type NOT IN ('FIRST_ALLOCATION', 'RETURN_TO_DC')
                       AND ((status = 'REJECTED' AND COALESCE(mgr_decision, '') <> 'KEPT')
                            OR mgr_decision = 'SENT_BACK'
                            OR (status IN ('CHANGED', 'ADDED') AND mgr_decision IS NULL))""")
    return _nums(df, ["proposed_qty"])


# ---------- first allocation (opening packs) ----------
_CC = {"UAE": "AE", "KSA": "SA", "KWT": "KW", "QTR": "QA", "BAH": "BH", "OMN": "OM", "EGY": "EG"}


CC_NAME = {"AE": "UAE", "SA": "KSA", "KW": "Kuwait", "QA": "Qatar", "BH": "Bahrain", "OM": "Oman", "EG": "Egypt"}


def country_codes(countries: list) -> list:
    """Store-list country names (UAE, KSA, …) -> the 2-letter codes used by the engine outputs."""
    return [_CC.get(c, c) for c in countries] or ["AE"]


def fa_country(countries: list) -> str:
    return "AE" if "AE" in country_codes(countries) else country_codes(countries)[0]


def fa_summary(country) -> dict:
    """Opening packs at child (SKU) level. country: one code or a list. Needs you = flagged packs not yet approved."""
    cl = country if isinstance(country, (list, tuple)) else [country]
    cin = ", ".join(_lit(c) for c in cl)
    df = run_sql(f"""
        WITH p AS (SELECT country, parent, review, run_id, buy_source, reserve_units, pack_units FROM {FQ}.nl_pack_country
                   WHERE country IN ({cin})),
        d AS (SELECT line_key FROM {DEC_FQ} WHERE movement_type = 'FIRST_ALLOCATION' AND status = 'APPROVED'
              AND run_id IN (SELECT DISTINCT run_id FROM p)),
        o AS (SELECT o.art, o.pack_qty FROM {FQ}.nl_opening_pack o JOIN p ON p.country = o.country AND p.parent = o.parent
              WHERE o.pack_qty > 0),
        np AS (SELECT p.* FROM p LEFT JOIN d ON d.line_key = CONCAT(p.country, '|', p.parent)
               WHERE p.review <> '' AND d.line_key IS NULL),
        nk AS (SELECT DISTINCT MATERIAL AS art FROM prod_mena.gold.mena_sports_product_master_view
               WHERE MATL_CAT = '02' AND RT_CONFMAT IN (SELECT parent FROM np))
        SELECT (SELECT COUNT(DISTINCT art) FROM o) AS skus,
               (SELECT COUNT(*) FROM (SELECT art FROM o UNION SELECT art FROM nk)) AS all_skus,
               (SELECT SUM(pack_qty) FROM o) AS pack,
               (SELECT COUNT(*) FROM nk) AS need_skus,
               (SELECT SUM(pack_units) FROM np) AS need_qty,
               (SELECT SUM(reserve_units) FROM p) AS reserve,
               (SELECT COUNT(*) FROM p) AS articles, (SELECT COUNT_IF(review <> '') FROM p) AS review,
               (SELECT COUNT_IF(pack_units = 0) FROM p) AS held,
               (SELECT MAX(run_id) FROM p) AS run_id, (SELECT MAX(buy_source) FROM p) AS buy_source""")
    d = df.iloc[0].to_dict() if not df.empty else {}
    for k in ["skus", "all_skus", "pack", "need_skus", "need_qty", "reserve", "articles", "review", "held"]:
        d[k] = int(float(d.get(k) or 0))
    return d


def fa_hier_totals(countries: list) -> pd.DataFrame:
    """Opening packs per country (NULL = all given countries) x hierarchy, SKU (child) level: skus packed, all_skus
    (packed or in a pack that needs you), need_skus, pack qty. Same definitions as fa_summary, sliceable by hierarchy."""
    cin = ", ".join(_lit(c) for c in countries)
    df = run_sql(f"""
        WITH p AS (SELECT country, parent, review, run_id FROM {FQ}.nl_pack_country WHERE country IN ({cin})),
        d AS (SELECT line_key FROM {DEC_FQ} WHERE movement_type = 'FIRST_ALLOCATION' AND status = 'APPROVED'
              AND run_id IN (SELECT DISTINCT run_id FROM p)),
        np AS (SELECT p.country, p.parent FROM p LEFT JOIN d ON d.line_key = CONCAT(p.country, '|', p.parent)
               WHERE p.review <> '' AND d.line_key IS NULL),
        o AS (SELECT o.country, o.art, SUM(o.pack_qty) AS q FROM {FQ}.nl_opening_pack o
              JOIN p ON p.country = o.country AND p.parent = o.parent WHERE o.pack_qty > 0 GROUP BY o.country, o.art),
        nk AS (SELECT DISTINCT np.country, m.MATERIAL AS art FROM np
               JOIN prod_mena.gold.mena_sports_product_master_view m ON m.RT_CONFMAT = np.parent AND m.MATL_CAT = '02'),
        g AS (SELECT COALESCE(o.country, nk.country) AS country, COALESCE(o.art, nk.art) AS art, COALESCE(o.q, 0) AS q,
                     nk.art IS NOT NULL AS need
              FROM o FULL OUTER JOIN nk ON nk.country = o.country AND nk.art = o.art),
        h AS ({_hier("SELECT art FROM g")})
        SELECT country, h.division, h.category, h.ah2, h.sport, h.gender,
               COUNT(DISTINCT IF(q > 0, art, NULL)) AS skus, COUNT(DISTINCT art) AS all_skus,
               COUNT(DISTINCT IF(need, art, NULL)) AS need_skus, SUM(q) AS pack
        FROM g LEFT JOIN h ON h.k = g.art
        GROUP BY GROUPING SETS ((country, h.division, h.category, h.ah2, h.sport, h.gender),
                               (h.division, h.category, h.ah2, h.sport, h.gender))""")
    return _nums(df, ["skus", "all_skus", "need_skus", "pack"])


# SAP season codes -> position in the year; carry-forward (xxCF) belongs to the same season. CORE / YEAR = all-year.


def _dc_sites(country: str) -> str:
    return f"SELECT dc_site FROM {FQ}.cfg_replen_dc WHERE country = {_lit(country)} AND tier = 1"


def dc_name(country: str) -> str:
    df = run_sql(f"SELECT CONCAT_WS(' + ', SORT_ARRAY(COLLECT_LIST(dc_site))) AS s FROM {FQ}.cfg_replen_dc "
                 f"WHERE country = {_lit(country)} AND tier = 1")
    return str(df["s"].iloc[0]) if len(df) else ""


def fa_articles(country: str, which: str, search: str = "", limit: int = 10000) -> pd.DataFrame:
    """Opening packs for one country, with season/year and hierarchy (article master) and stock already at the country's DC."""
    where = [f"p.country = {_lit(country)}"]
    if which == "need":
        where.append("p.review <> '' AND d.status IS NULL")
    elif which == "ready":
        where.append("(p.review = '' OR d.status IS NOT NULL)")
    if search:
        s = search.upper().replace("'", "''")
        where.append(f"(UPPER(p.parent) LIKE '%{s}%' OR UPPER(p.name) LIKE '%{s}%')")
    df = run_sql(f"""
        WITH hp AS ({_hier(f"SELECT parent FROM {FQ}.nl_pack_country WHERE country = {_lit(country)}", "RT_CONFMAT")}),
        p0 AS (
          SELECT p.parent, p.name, p.buy_qty, p.buy_source, p.units_13w, p.units_p80, p.demand_3w, p.pack_units,
                 p.reserve_units, p.stores_ranged,
                 p.stores_eligible, p.status, p.review, p.confidence, p.run_id, d.status AS decision, d.decided_by,
                 hp.division, hp.category, hp.ah2, hp.sport, hp.gender
          FROM {FQ}.nl_pack_country p
          LEFT JOIN {DEC_FQ} d ON d.movement_type = 'FIRST_ALLOCATION' AND d.line_key = CONCAT(p.country, '|', p.parent)
                               AND d.run_id = p.run_id
          LEFT JOIN hp ON hp.k = p.parent
          WHERE {' AND '.join(where)}
          ORDER BY CASE WHEN p.review <> '' AND d.status IS NULL THEN 0 ELSE 1 END, p.buy_qty DESC
          LIMIT {int(limit)}),
        ch AS (SELECT MATERIAL AS art, RT_CONFMAT AS parent, RT_SEAYR AS yr, UPPER(TRIM(RF_SEASON)) AS seas
               FROM prod_mena.gold.mena_sports_product_master_view
               WHERE MATL_CAT = '02' AND RT_CONFMAT IN (SELECT parent FROM p0)),
        sea AS (SELECT parent, MAX(yr) AS yr, MAX(seas) AS seas, COUNT(DISTINCT art) AS skus FROM ch GROUP BY parent),
        snap AS (SELECT MAX(c_file_date) AS d FROM sap_gmg_datalake.bronze.atp_detail),
        dcs AS (SELECT ch.parent, SUM(a.atp_qty) AS dc_now
                FROM sap_gmg_datalake.bronze.atp_detail a JOIN ch ON ch.art = a.article_code
                WHERE a.c_file_date = (SELECT d FROM snap) AND a.storage_location = 'SL01'
                  AND a.site_code IN ({_dc_sites(country)}) GROUP BY ch.parent)
        SELECT p0.*, sea.yr, sea.seas, sea.skus, COALESCE(dcs.dc_now, 0) AS dc_now,
               COALESCE(ls.image_data_uri, ti.img) AS img, ls.intro_date, ls.rrp_aed
        FROM p0 LEFT JOIN sea USING (parent) LEFT JOIN dcs USING (parent)
        LEFT JOIN {FQ}.nl_line_sheet ls USING (parent)
        LEFT JOIN (SELECT parent, MAX(image_data_uri) AS img FROM {FQ}.nl_target_images GROUP BY parent) ti USING (parent)
        ORDER BY CASE WHEN p0.review <> '' AND p0.decision IS NULL THEN 0 ELSE 1 END, p0.buy_qty DESC""")
    df = _nums(df, ["buy_qty", "units_13w", "units_p80", "demand_3w", "pack_units", "reserve_units", "stores_ranged",
                    "stores_eligible", "skus", "dc_now"])
    df["season"] = [f"{x or ''} {y or ''}".strip() for x, y in zip(df["seas"], df["yr"])]   # raw SAP code, e.g. SPRG 2027
    return df


def fa_detail(parent: str) -> dict:
    """Forecast, image and look-alikes (with images) for one new article."""
    f = run_sql(f"""SELECT f.*, COALESCE(ls.image_data_uri, ti.img, f.url, i.url) AS img,
                           CASE WHEN ls.image_data_uri IS NOT NULL THEN 'Nike SP27 catalogue'
                                WHEN ti.img IS NOT NULL THEN 'SP27 Beacon assortment deck'
                                WHEN COALESCE(f.url, i.url) IS NOT NULL THEN 'Product image library' END AS img_source,
                           ls.intro_date, ls.exit_date, ls.rrp_aed, ls.franchise, ls.family, ls.benefit, ls.colors,
                           m.url AS model_img, m.parent AS model_img_parent
                    FROM {FQ}.nl_forecast f
                    LEFT JOIN {FQ}.nl_line_sheet ls ON ls.parent = f.parent
                    LEFT JOIN (SELECT parent, MAX(image_data_uri) AS img FROM {FQ}.nl_target_images GROUP BY parent) ti
                      ON ti.parent = f.parent
                    LEFT JOIN (SELECT parent, MAX(url) AS url FROM {FQ}.dim_product_image WHERE url IS NOT NULL GROUP BY parent) i
                      ON i.parent = f.parent
                    LEFT JOIN (SELECT SPLIT(parent, '-')[0] AS model, MAX(parent) AS parent, MAX(url) AS url
                               FROM {FQ}.dim_product_image WHERE url IS NOT NULL GROUP BY 1) m
                      ON m.model = SPLIT(f.parent, '-')[0]
                    WHERE f.parent = {_lit(parent)}""")
    a = run_sql(f"""WITH a AS (SELECT * FROM {FQ}.nl_analogues WHERE parent = {_lit(parent)} ORDER BY rank LIMIT 5),
                    pm AS (SELECT RT_CONFMAT AS analogue, MAX(TRIM(CM_CDT3_TXTMD)) AS ah2
                           FROM prod_mena.gold.mena_sports_product_master_view
                           WHERE MATL_CAT = '02' AND RT_CONFMAT IN (SELECT analogue FROM a) GROUP BY RT_CONFMAT)
                    SELECT a.rank, a.analogue, a.analogue_name, a.analogue_units_13w, a.analogue_first_sale, a.matched, i.url, pm.ah2
                    FROM a
                    LEFT JOIN (SELECT parent, MAX(url) AS url FROM {FQ}.dim_product_image WHERE url IS NOT NULL GROUP BY parent) i
                      ON i.parent = a.analogue
                    LEFT JOIN pm ON pm.analogue = a.analogue
                    ORDER BY a.rank""")
    a = _nums(a, ["rank", "analogue_units_13w"])
    return {"f": f.iloc[0].to_dict() if len(f) else {}, "analogues": a}


def approve_packs(country: str, rows: pd.DataFrame, user: str) -> int:
    if rows is None or rows.empty:
        return 0
    q = pd.DataFrame({
        "movement_type": "FIRST_ALLOCATION", "line_key": country + "|" + rows["parent"].astype(str),
        "parent_article": rows["parent"], "article": rows["parent"], "size": "all", "from_site": "DC",
        "to_site": rows["stores_ranged"].fillna(0).astype(int).astype(str) + " stores",
        "proposed_qty": rows["pack_units"], "new_qty": rows["pack_units"], "value_aed": None,
        "review_reason": rows["review"]})
    return save_decisions(str(rows["run_id"].iloc[0]), q, "APPROVED", None, user)


def fa_pack_grid(country: str, parent: str) -> pd.DataFrame:
    """Opening pack at store x size, for the store -> size-curve drill-down."""
    df = run_sql(f"""SELECT store, store_name, grade, size, key_size, pack_qty AS qty FROM {FQ}.nl_opening_pack
                     WHERE country = {_lit(country)} AND parent = {_lit(parent)} AND pack_qty > 0""")
    return _nums(df, ["qty", "key_size"])


def fa_pack(country: str, parent: str) -> tuple:
    base = f"FROM {FQ}.nl_opening_pack WHERE country = {_lit(country)} AND parent = {_lit(parent)}"
    by_store = _nums(run_sql(f"SELECT store, MAX(store_name) AS store_name, MAX(grade) AS grade, SUM(pack_qty) AS qty {base} "
                             f"GROUP BY store HAVING SUM(pack_qty) > 0 ORDER BY qty DESC"), ["qty"])
    by_size = _nums(run_sql(f"SELECT size, MAX(key_size) AS key_size, SUM(pack_qty) AS qty {base} GROUP BY size"),
                    ["qty", "key_size"])
    if len(by_size):
        by_size["_o"] = pd.to_numeric(by_size["size"].str.extract(r"([\d.]+)")[0], errors="coerce")
        by_size = by_size.sort_values(["_o", "size"]).drop(columns="_o")
    return by_store, by_size


# ---------- impact ----------
def daily_series(days: int = 30) -> pd.DataFrame:
    """One point per full-scope daily run: SKUs and qty for IBT and DC transfer, plus IBT expected uplift."""
    df = run_sql(f"""
        WITH s AS (SELECT run_id, run_ts, total_expected_uplift
                   FROM {FQ}.run_stats_history WHERE (triggered_by = 'app' OR triggered_by LIKE 'dev-%')
                     AND COALESCE(category_scope, 'ALL') = 'ALL' AND run_ts >= current_date() - INTERVAL {int(days)} DAYS),
             i AS (SELECT run_id, COUNT(DISTINCT article) AS ibt_skus, SUM(recommended_qty) AS ibt_qty
                   FROM {FQ}.recommendations_history WHERE run_id IN (SELECT run_id FROM s) GROUP BY run_id),
             r AS (SELECT run_id, COUNT(DISTINCT article) AS dc_skus, SUM(recommended_qty) AS dc_qty
                   FROM {FQ}.replen_recommendations_history
                   WHERE recommended_qty >= 1 AND run_id IN (SELECT run_id FROM s) GROUP BY run_id)
        SELECT TO_DATE(s.run_ts) AS day, s.run_id, i.ibt_skus, i.ibt_qty, s.total_expected_uplift AS ibt_uplift,
               r.dc_skus, r.dc_qty
        FROM s LEFT JOIN i USING (run_id) LEFT JOIN r USING (run_id) ORDER BY s.run_ts""")
    df = _nums(df, ["ibt_skus", "ibt_qty", "ibt_uplift", "dc_skus", "dc_qty"])
    if len(df):
        df["day"] = pd.to_datetime(df["day"])
        df = df.sort_values("day").drop_duplicates("day", keep="last")
    return df


# ---------- rules ----------
def run_settings() -> pd.DataFrame:
    return run_sql(f"""
        SELECT s.param_name, COALESCE(c.param_value, s.param_value) AS value, s.notes
        FROM {FQ}.cfg_scalar_params s LEFT JOIN {FQ}.run_config c USING (param_name)
        WHERE s.param_name NOT IN ('COUNTRY')
        UNION ALL SELECT param_name, param_value, notes FROM {FQ}.cfg_replen_params""")


def size_rules() -> pd.DataFrame:
    df = run_sql(f"""
        SELECT division, ah2_description AS category, gender, COUNT(*) AS key_sizes,
               MAX(threshold) AS full_size_when_more_than, CONCAT_WS(', ', SORT_ARRAY(COLLECT_LIST(size))) AS sizes
        FROM {FQ}.cfg_size_curve GROUP BY ALL ORDER BY division, category, gender""")
    df = _nums(df, ["key_sizes", "full_size_when_more_than"])
    df["check"] = ""
    df.loc[(df["key_sizes"] >= 20) & (df["full_size_when_more_than"] <= 5), "check"] = "Many sizes, low threshold"
    return df


def change_log(limit_per_table: int = 6) -> pd.DataFrame:
    def one(t):
        try:
            h = run_sql(f"""SELECT timestamp, operation, userName, operationMetrics['numOutputRows'] AS rows_written
                            FROM (DESCRIBE HISTORY {FQ}.{t}) WHERE operation IN ('WRITE', 'CREATE OR REPLACE TABLE AS SELECT',
                            'MERGE', 'UPDATE', 'DELETE') ORDER BY version DESC LIMIT {int(limit_per_table)}""")
            h["table"] = t
            return h
        except Exception:
            return None
    out = [h for h in dbio.par(*[(one, t) for t in ["cfg_store_grade", "cfg_size_curve", "cfg_scalar_params",
                                                     "cfg_replen_params", "cfg_guardrails"]]) if h is not None]
    if not out:
        return pd.DataFrame()
    df = pd.concat(out, ignore_index=True)
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    return df.sort_values("timestamp", ascending=False)


# ---------- coverage: which articles the engine evaluates ----------
_PM = """SELECT MATERIAL AS a, MAX(RF_BNDID) AS brand, MAX(TRIM(`/BIC/ZCHWGH5`)) AS gender,
                MAX(TRIM(`/BIC/ZRWGH2_T`)) AS division,
                MAX(UPPER(CONCAT(COALESCE(RF_BNDID, ''), COALESCE(`/BIC/ZRWGH3_T`, ''), COALESCE(`/BIC/ZCHWGH5`, ''),
                                 COALESCE(`/BIC/ZRWGH2_T`, '')))) AS ck
         FROM prod_mena.gold.mena_sports_product_master_view WHERE MATL_CAT = '02' GROUP BY MATERIAL"""


def coverage(run_id: str) -> pd.DataFrame:
    """One row per category x brand x gender x division: child articles with stock in the run's stores or DC pools
    (Nike-family brands per cfg_brand_mapping), how many the engine evaluated, and how many got an IBT / DC transfer."""
    df = run_sql(f"""
        WITH pm AS ({_PM}),
        cat AS (SELECT UPPER(converter_key) AS ck, MAX(business_category) AS category FROM {FQ}.cfg_category_converter GROUP BY 1),
        stk AS (SELECT DISTINCT article_code AS a FROM {FQ}.effective_stock WHERE effective_stock > 0),
        brands AS (SELECT brand_id AS brand FROM {FQ}.cfg_brand_mapping WHERE is_nike),
        dcs AS (SELECT DISTINCT d.article_code AS a FROM {FQ}.dc_pool_stock d JOIN pm ON pm.a = d.article_code
                WHERE d.pool_atp > 0 AND pm.brand IN (SELECT brand FROM brands)),
        dem AS (SELECT DISTINCT article_code AS a FROM {FQ}.replen_demand),
        ibt AS (SELECT DISTINCT article AS a FROM {_ibt_src(run_id)}),
        dct AS (SELECT DISTINCT article AS a FROM {_dc_src(run_id)} WHERE recommended_qty >= 1),
        u AS (SELECT a FROM stk UNION SELECT a FROM dcs)
        SELECT COALESCE(cat.category, 'Not mapped') AS category, COALESCE(pm.brand, 'Not in article master') AS brand,
               COALESCE(pm.gender, '—') AS gender, COALESCE(pm.division, '—') AS division,
               COUNT(*) AS with_stock, COUNT(stk.a) AS in_stores, COUNT(dcs.a) AS at_dc,
               COUNT_IF(stk.a IS NOT NULL OR dem.a IS NOT NULL) AS evaluated,
               COUNT(dem.a) AS dc_evaluated, COUNT(ibt.a) AS with_ibt, COUNT(dct.a) AS with_dc,
               COUNT_IF(ibt.a IS NOT NULL OR dct.a IS NOT NULL) AS with_transfer,
               COUNT_IF(stk.a IS NULL AND dem.a IS NULL) AS dc_only_not_evaluated
        FROM u LEFT JOIN pm ON pm.a = u.a LEFT JOIN cat ON cat.ck = pm.ck
        LEFT JOIN stk ON stk.a = u.a LEFT JOIN dcs ON dcs.a = u.a LEFT JOIN dem ON dem.a = u.a
        LEFT JOIN ibt ON ibt.a = u.a LEFT JOIN dct ON dct.a = u.a
        GROUP BY ALL""")
    return _nums(df, ["with_stock", "in_stores", "at_dc", "evaluated", "dc_evaluated", "with_ibt", "with_dc",
                      "with_transfer", "dc_only_not_evaluated"])


def master_funnel() -> dict:
    """Article master (child articles of the Nike-family brands) -> with stock anywhere in GMG today."""
    df = run_sql(f"""
        WITH pm AS ({_PM}),
        stk AS (SELECT DISTINCT article_code AS a FROM {FQ}.effective_stock WHERE effective_stock > 0),
        brands AS (SELECT brand_id AS brand FROM {FQ}.cfg_brand_mapping WHERE is_nike),
        snap AS (SELECT MAX(c_file_date) AS d FROM sap_gmg_datalake.bronze.atp_detail),
        anyst AS (SELECT DISTINCT article_code AS a FROM sap_gmg_datalake.bronze.atp_detail
                  WHERE c_file_date = (SELECT d FROM snap) AND atp_qty > 0)
        SELECT COUNT(*) AS master_articles, COUNT(anyst.a) AS stocked_anywhere
        FROM pm LEFT JOIN anyst ON anyst.a = pm.a WHERE pm.brand IN (SELECT brand FROM brands)""")
    return {k: int(float(v or 0)) for k, v in df.iloc[0].to_dict().items()} if not df.empty else {}


def coverage_gap() -> pd.DataFrame:
    """Why evaluated < with stock: Nike-family SKUs that sit only at the DC (no store stock, no store demand), by reason."""
    df = run_sql(f"""
        WITH pm AS (SELECT MATERIAL AS a, MAX(RF_BNDID) AS brand, MAX(RT_SEAYR) AS yr
                    FROM prod_mena.gold.mena_sports_product_master_view WHERE MATL_CAT = '02' GROUP BY MATERIAL),
        stk AS (SELECT DISTINCT article_code AS a FROM {FQ}.effective_stock WHERE effective_stock > 0),
        dem AS (SELECT DISTINCT article_code AS a FROM {FQ}.replen_demand),
        gap AS (SELECT d.article_code AS a, SUM(d.pool_atp) AS q FROM {FQ}.dc_pool_stock d JOIN pm ON pm.a = d.article_code
                WHERE d.pool_atp > 0 AND pm.brand IN (SELECT brand_id FROM {FQ}.cfg_brand_mapping WHERE is_nike)
                  AND d.article_code NOT IN (SELECT a FROM stk) AND d.article_code NOT IN (SELECT a FROM dem)
                GROUP BY d.article_code),
        sm AS (SELECT PLANT, MAX(`/BIC/ZBU`) AS bu FROM prod_mena.gold.mena_sports_store_master_view GROUP BY PLANT),
        sl AS (SELECT s.variant_article_code AS a, MAX(IF(sm.bu = 'NIKE', 1, 0)) AS nike_sold, MAX(IF(sm.bu <> 'NIKE', 1, 0)) AS other_sold
               FROM sap_gmg_datalake.silver.fct_sap_sales_detail_v s JOIN sm ON sm.PLANT = s.site_code
               WHERE s.txn_date > current_date() - INTERVAL 180 DAYS AND s.txn_qty > 0 AND s.variant_article_code IN (SELECT a FROM gap)
               GROUP BY s.variant_article_code),
        fa AS (SELECT DISTINCT art AS a FROM {FQ}.nl_opening_pack)
        SELECT CASE WHEN fa.a IS NOT NULL THEN 'Spring 2027: in the opening packs'
                    WHEN pm.yr >= '2026' AND COALESCE(sl.nike_sold, 0) = 1 THEN '2026: sold in Nike stores, now out of stock'
                    WHEN pm.yr >= '2026' AND COALESCE(sl.other_sold, 0) = 1 THEN '2026: sells only in SSS and other banners'
                    WHEN pm.yr >= '2026' THEN '2026: no sales anywhere in 180 days'
                    ELSE '2025 or older' END AS reason,
               COUNT(*) AS skus, SUM(gap.q) AS qty
        FROM gap LEFT JOIN pm ON pm.a = gap.a LEFT JOIN sl ON sl.a = gap.a LEFT JOIN fa ON fa.a = gap.a
        GROUP BY 1""")
    return _nums(df, ["skus", "qty"])


# ---------- one transfer: how the recommended qty was reached ----------
def transfer_detail(run_id: str, movement_type: str, line_key: str) -> dict:
    """Every engine figure behind one recommended transfer (IBT or DC transfer), plus the run's cover settings."""
    k = _lit(line_key)
    if movement_type == "IBT":
        df = run_sql(f"""SELECT * FROM {_ibt_src(run_id)} WHERE CONCAT(donor_store, '|', receiver_store, '|', article) = {k}""")
    else:
        df = run_sql(f"""SELECT * FROM {_dc_src(run_id)} WHERE CONCAT(source, '|', receiver_store, '|', article) = {k}""")
    d = df.iloc[0].to_dict() if len(df) else {}
    cfg = run_sql(f"SELECT param_name, param_value FROM {FQ}.run_config UNION ALL "
                  f"SELECT param_name, param_value FROM {FQ}.cfg_replen_params")
    d["_cfg"] = dict(zip(cfg["param_name"], cfg["param_value"]))
    return d


def _f(x, nd=1):
    try:
        return round(float(x), nd)
    except Exception:
        return None


def ai_assess(movement_type: str, d: dict, store_from: str, store_to: str) -> dict:
    """AI assist: Approve / Change / Reject in one sentence, from the transfer's own figures. Falls back to a rule
    when the model endpoint is not reachable from the app."""
    if movement_type == "IBT":
        facts = (f"Store-to-store transfer of {_f(d.get('recommended_qty'), 0)} units, {d.get('generic_article_name')} size {d.get('size')}. "
                 f"Giver {store_from}: {_f(d.get('donor_stock'), 0)} on hand, sells {_f(d.get('donor_ros'), 2)}/day "
                 f"({_f(d.get('donor_cover_days'), 0)} days cover). Receiver {store_to}: {_f(d.get('receiver_stock'), 0)} on hand, "
                 f"{_f(d.get('receiver_intransit'), 0)} in transit, sells {_f(d.get('receiver_ros'), 2)}/day, cover after the move "
                 f"{_f(d.get('receiver_cover_post_move'), 0)} days. Size run at receiver after: {d.get('receiver_size_status_post_move')}. "
                 f"Engine note: {d.get('movement_note')}.")
        cover_after = _f(d.get("receiver_cover_post_move"), 0)
    else:
        rate = float(d.get("demand_rate_day") or 0)
        after = float(d.get("store_atp_after") or 0)
        cover_after = round(after / rate, 0) if rate > 0 else None
        facts = (f"DC-to-store transfer of {_f(d.get('recommended_qty'), 0)} units, {d.get('generic_article_name')} size {d.get('size')} "
                 f"to {store_to}. Store has {_f(d.get('store_atp'), 0)} on hand and {_f(d.get('store_intransit'), 0)} in transit, "
                 f"sells {_f(rate, 2)}/day, target cover {_f(d.get('protection_window'), 0)} days, display floor "
                 f"{_f(d.get('presentation_floor'), 0)}. DC has {_f(d.get('source_available'), 0)}. Reason code {d.get('reason')}. "
                 f"Cover after the transfer: {cover_after} days.")
    prompt = ("You assist a retail stock allocator at GMG (Nike stores, Middle East). Using only these figures, recommend "
              "Approve, Change (give the qty) or Reject. Answer in at most 25 words, plain English, starting with the verdict "
              "and citing one or two of the numbers.\n\n" + facts)
    try:
        from databricks.sdk.service.serving import ChatMessage, ChatMessageRole
        r = dbio.get_client().serving_endpoints.query(
            name="databricks-gpt-5-4-mini", messages=[ChatMessage(role=ChatMessageRole.USER, content=prompt)], max_tokens=120)
        txt = r.choices[0].message.content
        txt = txt if isinstance(txt, str) else " ".join(x.get("text", "") for x in txt if isinstance(x, dict))
        return {"text": txt.strip(), "source": "AI · databricks-gpt-5-4-mini"}
    except Exception as e:
        if cover_after is not None and cover_after > 60:
            v = f"Change: cover after the transfer would be {cover_after:.0f} days, well above the target."
        elif cover_after is not None and cover_after < 3:
            v = f"Approve: the store would still have only {cover_after:.0f} days of cover."
        else:
            v = f"Approve: the transfer brings cover to about {cover_after if cover_after is not None else '—'} days."
        return {"text": v, "source": f"rule (AI endpoint unavailable: {str(e)[:60]})"}


# ---------- executive: money KPIs and opportunity ideas ----------
# Estimates are deliberately simple and shown with their assumptions. Retail price = cost x the division's actual
# markup this year (net sales / cost of the same units, from replen_demand).
OPP_ASSUMPTIONS = {     # all on the 3-week horizon; sell-through pro-rated from 40% in 4 wks, 60% in 6, 40% in 8, 50% in 8
    "MARKDOWN": dict(discount=0.30, sell_through=0.30, weeks=3),
    "LIQUIDATE": dict(discount=0.50, sell_through=0.30, weeks=3),
    "ALLOCATE": dict(discount=0.00, sell_through=0.15, weeks=3),
    "REPLENISH": dict(discount=0.00, sell_through=0.19, weeks=3),
}


def exec_kpis(run_id: str) -> dict:
    """Today's moves at 3-week expected sales (same basis as the manager page); slow stock freed at cost."""
    df = run_sql(f"""
        WITH u AS ({_lines_sql(run_id)})
        SELECT SUM(IF(movement_type = 'IBT', exp_aed, 0)) AS ibt_uplift, SUM(IF(movement_type = 'DC_TRANSFER', exp_aed, 0)) AS dc_value,
               SUM(IF(movement_type = 'IBT' AND reason IN ('DEAD', 'SLOW_MOVING'), cost_aed, 0)) AS ibt_unlocked_cost FROM u""")
    return {k: float(v or 0) for k, v in df.iloc[0].to_dict().items()} if len(df) else {}


def exec_moves(run_id: str) -> pd.DataFrame:
    """Today's moves by hierarchy, one row per lever x hierarchy: IBT and DC transfer at 3-week expected sales, slow stock
    freed at cost (IBT out of dead / slow stores). Adds up to exec_kpis."""
    df = run_sql(f"""
        WITH l AS ({_lines_sql(run_id)}),
        u AS (SELECT movement_type AS lever, article AS a, qty AS q, exp_aed AS v FROM l
              UNION ALL
              SELECT 'SLOW_FREED', article, qty, cost_aed FROM l WHERE movement_type = 'IBT' AND reason IN ('DEAD', 'SLOW_MOVING')),
        h AS ({_hier("SELECT a FROM u")})
        SELECT lever, h.division, h.category, h.ah2, h.sport, h.gender, h.season,
               COUNT(DISTINCT u.a) AS skus, SUM(q) AS qty, SUM(v) AS value_aed
        FROM u LEFT JOIN h ON h.k = u.a GROUP BY ALL""")
    return _nums(df, ["skus", "qty", "value_aed"])


def exec_opportunities() -> pd.DataFrame:
    """One row per idea x hierarchy: SKUs, qty, cost tied up, estimated revenue (and the assumptions behind it).
    Sum over the hierarchy for the idea totals (an article has one hierarchy, so SKUs add up)."""
    md, lq, al, rp = (OPP_ASSUMPTIONS[k] for k in ("MARKDOWN", "LIQUIDATE", "ALLOCATE", "REPLENISH"))
    df = run_sql(f"""
        WITH pmx AS (SELECT MATERIAL AS a, MAX(RT_CONFMAT) AS parent, MAX(RF_BNDID) AS brand, MAX(TRIM(`/BIC/ZRWGH2_T`)) AS division,
                            MAX(RT_SEAYR) AS yr
                     FROM prod_mena.gold.mena_sports_product_master_view WHERE MATL_CAT = '02' GROUP BY MATERIAL),
        mk AS (SELECT pmx.division, SUM(r.net_per_unit_aed * r.demand_units) / SUM(r.unit_cost_aed * r.demand_units) AS markup
               FROM {FQ}.replen_demand r JOIN pmx ON pmx.a = r.article_code
               WHERE r.demand_units > 0 AND r.unit_cost_aed > 0 AND r.net_per_unit_aed > 0 GROUP BY pmx.division),
        stores AS (SELECT DISTINCT store_id, country FROM {FQ}.effective_stock),
        snap AS (SELECT MAX(c_file_date) AS d FROM sap_gmg_datalake.bronze.atp_detail),
        cost AS (SELECT article_code AS a, MAX(unit_cost_aed) AS c FROM sap_gmg_datalake.bronze.atp_detail
                 WHERE c_file_date = (SELECT d FROM snap) AND unit_cost_aed > 0 GROUP BY article_code),
        -- 1. markdown: store stock of styles with no sale anywhere in that country in 90 days (not new to the store)
        sold AS (SELECT DISTINCT st.country, pmx.parent
                 FROM sap_gmg_datalake.silver.fct_sap_sales_detail_v s JOIN stores st ON st.store_id = s.site_code
                 JOIN pmx ON pmx.a = s.variant_article_code
                 WHERE s.txn_date > current_date() - INTERVAL 90 DAYS AND s.txn_qty > 0 AND s.distr_channel IN ('10', '20')),
        md AS (SELECT 'MARKDOWN' AS idea, e.article_code AS a, e.effective_stock AS q, e.effective_stock * e.unit_cost_aed AS cost,
                      e.effective_stock * e.unit_cost_aed * COALESCE(mk.markup, 2.5) AS retail
               FROM {FQ}.effective_stock e JOIN pmx ON pmx.a = e.article_code LEFT JOIN mk ON mk.division = pmx.division
               LEFT ANTI JOIN sold ON sold.country = e.country AND sold.parent = pmx.parent
               LEFT ANTI JOIN (SELECT store_id, article_code FROM {FQ}.stock_classified WHERE classification = 'NEW_TO_STORE') n
                 ON n.store_id = e.store_id AND n.article_code = e.article_code
               WHERE e.effective_stock > 0),
        -- 2-4. Nike-family DC stock that no Nike store holds or sells
        stk AS (SELECT DISTINCT article_code AS a FROM {FQ}.effective_stock WHERE effective_stock > 0),
        dem AS (SELECT DISTINCT article_code AS a FROM {FQ}.replen_demand),
        nike90 AS (SELECT DISTINCT s.variant_article_code AS a FROM sap_gmg_datalake.silver.fct_sap_sales_detail_v s
                   JOIN stores st ON st.store_id = s.site_code
                   WHERE s.txn_date > current_date() - INTERVAL 180 DAYS AND s.txn_qty > 0),
        any180 AS (SELECT DISTINCT variant_article_code AS a FROM sap_gmg_datalake.silver.fct_sap_sales_detail_v
                   WHERE txn_date > current_date() - INTERVAL 180 DAYS AND txn_qty > 0),
        gap AS (SELECT d.article_code AS a, SUM(d.pool_atp) AS q FROM {FQ}.dc_pool_stock d JOIN pmx ON pmx.a = d.article_code
                WHERE d.pool_atp > 0 AND pmx.brand IN (SELECT brand_id FROM {FQ}.cfg_brand_mapping WHERE is_nike)
                  AND d.article_code NOT IN (SELECT a FROM stk) AND d.article_code NOT IN (SELECT a FROM dem)
                GROUP BY d.article_code),
        dcgrn AS (SELECT Material AS a, MIN(First_GRN_Date) AS first_dc FROM prod_mena.gold.sports_store_and_warehouse_grn_dates
                  WHERE Location IN (SELECT DISTINCT dc_site FROM {FQ}.cfg_replen_dc) GROUP BY Material),
        -- allocate only fresh DC stock (received in the last 90 days); 90+ days at the DC with no sale anywhere is clearance
        g2 AS (SELECT CASE WHEN pmx.yr < '2026' THEN 'LIQUIDATE'
                           WHEN gap.a IN (SELECT a FROM nike90) THEN 'REPLENISH'
                           WHEN gap.a IN (SELECT a FROM any180) THEN NULL
                           WHEN g.first_dc IS NULL OR g.first_dc >= current_date() - INTERVAL 90 DAYS THEN 'ALLOCATE'
                           ELSE 'LIQUIDATE' END AS idea,
                      gap.a, gap.q, gap.q * COALESCE(cost.c, 0) AS cost, gap.q * COALESCE(cost.c, 0) * COALESCE(mk.markup, 2.5) AS retail
               FROM gap JOIN pmx ON pmx.a = gap.a LEFT JOIN cost ON cost.a = gap.a LEFT JOIN mk ON mk.division = pmx.division
               LEFT JOIN dcgrn g ON g.a = gap.a),
        allx AS (SELECT * FROM md UNION ALL SELECT * FROM g2 WHERE idea IS NOT NULL),
        h AS ({_hier("SELECT a FROM allx")})
        SELECT idea, h.division, h.category, h.ah2, h.sport, h.gender, h.season,
               COUNT(DISTINCT allx.a) AS skus, SUM(q) AS qty, SUM(cost) AS cost_aed, SUM(retail) AS retail_aed
        FROM allx LEFT JOIN h ON h.k = allx.a GROUP BY ALL""")
    df = _nums(df, ["skus", "qty", "cost_aed", "retail_aed"])
    est = {"MARKDOWN": (1 - md["discount"]) * md["sell_through"], "LIQUIDATE": (1 - lq["discount"]) * lq["sell_through"],
           "ALLOCATE": al["sell_through"], "REPLENISH": rp["sell_through"]}
    df["est_revenue_aed"] = df.apply(lambda r: r["retail_aed"] * est.get(r["idea"], 0), axis=1)
    return df


SEASON_START = {"SPRG": 1, "SUMR": 4, "FALL": 7, "HOLI": 10, "SPCF": 1, "SUCF": 4, "FACF": 7, "HOCF": 10}   # no hard launch dates yet: an article lands at its season start


def exec_allocation(countries: list) -> pd.DataFrame:
    """Opening packs the engine recommends (pack qty > 0), by launch month. Launch = the article's retail intro date in Nike's
    SP27 catalogue; articles not in it land at season start (Spring Jan, Summer Apr, Fall Jul, Holiday Oct). Value at AED
    retail: the catalogue price, else the forecast list price x the catalogue / list-price ratio of the same division."""
    cin = ", ".join(_lit(c) for c in countries)
    launch = " ".join(f"WHEN '{k}' THEN {v}" for k, v in SEASON_START.items())
    df = run_sql(f"""
        WITH o AS (SELECT country, store, parent, art, pack_qty FROM {FQ}.nl_opening_pack WHERE pack_qty > 0 AND country IN ({cin})),
        m AS (SELECT MATERIAL AS art, MAX(RT_SEAYR) AS yr, MAX(UPPER(TRIM(RF_SEASON))) AS seas
              FROM prod_mena.gold.mena_sports_product_master_view
              WHERE MATL_CAT = '02' AND MATERIAL IN (SELECT art FROM o) GROUP BY MATERIAL),
        fx AS (SELECT f.division, percentile(ls.rrp_aed / f.rrp, 0.5) AS r
               FROM {FQ}.nl_line_sheet ls JOIN {FQ}.nl_forecast f USING (parent)
               WHERE ls.rrp_aed > 0 AND f.rrp > 0 GROUP BY f.division),
        px AS (SELECT f.parent, COALESCE(ls.rrp_aed, f.rrp * fx.r) AS aed, ls.intro_date, ls.parent IS NOT NULL AS in_cat
               FROM {FQ}.nl_forecast f LEFT JOIN {FQ}.nl_line_sheet ls USING (parent) LEFT JOIN fx USING (division)),
        rv AS (SELECT DISTINCT country, parent FROM {FQ}.nl_pack_country WHERE review <> ''),
        x AS (SELECT o.*, COALESCE(px.intro_date, make_date(CAST(m.yr AS INT), CASE m.seas {launch} END, 1), DATE'2027-01-01') AS launch,
                     o.pack_qty * px.aed AS retail, rv.parent IS NOT NULL AS review, COALESCE(px.in_cat, FALSE) AS in_cat
              FROM o LEFT JOIN m USING (art) LEFT JOIN px USING (parent)
              LEFT JOIN rv ON rv.country = o.country AND rv.parent = o.parent)
        SELECT GREATEST(trunc(launch, 'MM'), trunc(current_date(), 'MM')) AS launch, COUNT(DISTINCT art) AS skus,
               COUNT(DISTINCT parent) AS articles, SUM(pack_qty) AS qty, SUM(retail) AS retail_aed, COUNT(DISTINCT store) AS stores,
               COUNT(DISTINCT IF(review, art, NULL)) AS review_skus, SUM(IF(review, pack_qty, 0)) AS review_qty,
               SUM(IF(in_cat, pack_qty, 0)) AS catalogue_qty
        FROM x GROUP BY 1 ORDER BY 1""")
    df = _nums(df, ["skus", "articles", "qty", "retail_aed", "stores", "review_skus", "review_qty", "catalogue_qty"])
    df["launch"] = pd.to_datetime(df["launch"], errors="coerce")
    return df


def rebuy_signal() -> dict:
    """Store x sizes that need stock now while the DC has none: units needed x the store's net price."""
    df = run_sql(f"""
        SELECT COUNT(*) AS lines, COUNT(DISTINCT n.article) AS skus, SUM(n.store_need) AS qty,
               SUM(n.store_need * d.net_per_unit_aed) AS value
        FROM {FQ}.replen_not_replenished n
        JOIN {FQ}.replen_demand d ON d.store_id = n.receiver_store AND d.article_code = n.article
        WHERE n.not_replenished_reason = 'NO_DC_STOCK' AND n.store_need > 0""")
    return {k: float(v or 0) for k, v in df.iloc[0].to_dict().items()} if len(df) else {}


def sp27_image_coverage() -> dict:
    df = run_sql(f"""SELECT COUNT(DISTINCT f.parent) AS articles,
                            COUNT(DISTINCT CASE WHEN ls.image_data_uri IS NOT NULL OR ti.parent IS NOT NULL THEN f.parent END) AS with_image,
                            COUNT(DISTINCT ls.parent) AS line_sheet
                     FROM {FQ}.nl_forecast f
                     LEFT JOIN {FQ}.nl_line_sheet ls ON ls.parent = f.parent
                     LEFT JOIN (SELECT DISTINCT parent FROM {FQ}.nl_target_images) ti ON ti.parent = f.parent""")
    return {k: int(float(v or 0)) for k, v in df.iloc[0].to_dict().items()} if len(df) else {}


# ---------- executive: the universe we operate in ----------
def exec_universe() -> dict:
    """Stock in Nike stores and Nike-family stock in the DC pools, by country / pool and season year; plus the store network."""
    stock_sql = f"""
        WITH pm AS (SELECT MATERIAL AS a, MAX(RF_BNDID) AS brand, MAX(RT_SEAYR) AS yr
                    FROM prod_mena.gold.mena_sports_product_master_view WHERE MATL_CAT = '02' GROUP BY MATERIAL),
        snap AS (SELECT MAX(c_file_date) AS d FROM sap_gmg_datalake.bronze.atp_detail),
        cost AS (SELECT article_code AS a, MAX(unit_cost_aed) AS c FROM sap_gmg_datalake.bronze.atp_detail
                 WHERE c_file_date = (SELECT d FROM snap) AND unit_cost_aed > 0 GROUP BY article_code),
        u AS (SELECT 'Stores' AS loc, e.country AS grp, e.article_code AS a, e.effective_stock AS q,
                     e.effective_stock * e.unit_cost_aed AS cost, e.store_id
              FROM {FQ}.effective_stock e WHERE e.effective_stock > 0
              UNION ALL
              SELECT 'DC', d.pool_id, d.article_code, d.pool_atp, d.pool_atp * COALESCE(cost.c, 0), NULL
              FROM {FQ}.dc_pool_stock d JOIN pm ON pm.a = d.article_code LEFT JOIN cost ON cost.a = d.article_code
              WHERE d.pool_atp > 0 AND pm.brand IN (SELECT brand_id FROM {FQ}.cfg_brand_mapping WHERE is_nike))
        SELECT u.loc, u.grp, CASE WHEN pm.yr >= '2027' THEN 'Spring 2027 · new' WHEN pm.yr = '2026' THEN '2026'
                                  WHEN pm.yr < '2026' THEN '2025 or older' ELSE 'No season' END AS season,
               COUNT(DISTINCT u.a) AS skus, SUM(u.q) AS qty, SUM(u.cost) AS cost_aed, COUNT(DISTINCT u.store_id) AS stores
        FROM u LEFT JOIN pm ON pm.a = u.a GROUP BY ALL"""
    net_sql = f"""
        SELECT g.country, g.grade, COUNT(*) AS stores, COUNT(e.store_id) AS with_stock
        FROM {FQ}.cfg_store_grade g LEFT JOIN (SELECT DISTINCT store_id FROM {FQ}.effective_stock) e ON e.store_id = g.store_code
        GROUP BY ALL"""
    dcs_sql = f"""SELECT pool_id, CONCAT_WS(' + ', SORT_ARRAY(COLLECT_SET(dc_site))) AS sites,
                             CONCAT_WS(', ', SORT_ARRAY(COLLECT_SET(IF(tier = 1, country, NULL)))) AS serves
                      FROM {FQ}.cfg_replen_dc GROUP BY pool_id"""
    stock, net, dcs = dbio.par((run_sql, stock_sql), (run_sql, net_sql), (run_sql, dcs_sql))
    stock = _nums(stock, ["skus", "qty", "cost_aed", "stores"])
    net = _nums(net, ["stores", "with_stock"])
    return {"stock": stock, "network": net, "dcs": dcs}
