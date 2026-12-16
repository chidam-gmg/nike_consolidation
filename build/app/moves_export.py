"""Moves list workbook (Summary, DC transfer, IBT, APO, Markdown candidates, Return to DC, Skipped, Notes) for one engine run.

Same layout as the files shared with business for validation; built in the app so users export it themselves.
Return to DC / in-process sheets read tables that exist only after the redesign deploy; empty sheets otherwise.
"""
from __future__ import annotations

import io
from datetime import datetime

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

import databricks_io as d
import wb_io as w

RET_COLS = ["country", "store", "store_name", "store_grade", "article", "style", "name", "size", "division", "category",
            "season", "orig_season", "qty", "unit_cost_aed", "value_aed", "key_left", "threshold"]
SKP_COLS = ["store", "store_name", "article", "style", "division", "category", "last_recommended", "source", "qty", "times"]
APO_COLS = ["country", "store", "store_name", "tier", "article", "style", "name", "size", "division", "category", "season",
            "orig_season", "age_months", "st_pct", "weeks_in_store", "trigger", "reason", "qty", "unit_cost_aed", "value_aed",
            "to_dc", "approver"]
MD_COLS = ["country", "store", "store_name", "tier", "style", "name", "division", "season", "age_months", "weeks_in_store",
           "units", "value_aed", "reason"]


def _q(sql: str) -> pd.DataFrame:
    return d.run_sql_full(sql)


def _opt(cols, sql: str) -> pd.DataFrame:
    """Sheets on tables a schema may not have yet (prod before the redesign deploy)."""
    try:
        return _q(sql)
    except Exception:
        return pd.DataFrame(columns=cols)


def file_name(run: dict) -> str:
    return f"Nike_moves_{str(run['as_of_date'])[:10]}_{str(run['run_id'])[-6:]}.xlsx"


FILTERS = {"country": "Country", "division": "Division", "category": "Category", "gender": "Gender"}
# season left out: product-master season values are not clean enough to offer as a filter (e.g. "000…1973 2026")


def load(rid: str) -> dict:
    """All rows of one run (queries side by side, ~3 s). Hidden `_x` columns carry filter fields a sheet doesn't show."""
    dca = "CAST(l.dc_available AS INT)" if d._has_col(w._ibt_src(rid), "dc_available") else "CAST(NULL AS INT)"
    hier = w._hier("SELECT article FROM l")

    dc_sql = (f"""
        WITH l AS (SELECT * FROM {w._dc_src(rid)} WHERE recommended_qty >= 1), h AS ({hier}),
        sn AS (SELECT CAST(store_code AS STRING) AS s, MAX(store_name) AS n, MAX(grade) AS g FROM {d.FQ}.cfg_store_grade GROUP BY 1)
        SELECT l.country, CAST(l.source AS STRING) AS from_site, CAST(l.receiver_store AS STRING) AS to_site, sn.n AS to_name, sn.g AS to_grade,
               l.article, l.parent_article, l.generic_article_name AS name, l.size, h.division, h.category, h.gender, h.season, h.orig_season,
               CAST(l.recommended_qty AS INT) AS qty, ROUND(l.unit_price_aed, 2) AS unit_price_aed,
               ROUND(LEAST(l.recommended_qty, COALESCE(l.demand_rate_day, 0) * 21) * COALESCE(l.unit_price_aed, 0), 2) AS sales_3w_aed,
               l.reason, CAST(l.store_atp AS INT) AS store_stock, ROUND(l.demand_rate_day, 3) AS store_sales_per_day,
               CAST(l.source_available AS INT) AS dc_available, {w._DC_REVIEW} AS needs_review
        FROM l LEFT JOIN h ON h.k = l.article LEFT JOIN sn ON sn.s = CAST(l.receiver_store AS STRING)
        ORDER BY l.country, l.receiver_store, l.article""")
    ibt_sql = (f"""
        WITH l AS (SELECT * FROM {w._ibt_src(rid)}), h AS ({hier})
        SELECT l.country, CAST(l.donor_store AS STRING) AS from_site, l.donor_store_name AS from_name,
               CAST(l.receiver_store AS STRING) AS to_site, l.receiver_store_name AS to_name, l.receiver_grade AS to_grade,
               l.article, l.parent_article, COALESCE(l.generic_article_name, l.article_name) AS name, l.size,
               h.division, h.category, h.gender, h.season, h.orig_season, CAST(l.recommended_qty AS INT) AS qty,
               ROUND(l.unit_cost_aed, 2) AS unit_cost_aed, ROUND(l.inventory_cost_aed, 2) AS stock_value_at_cost_aed,
               ROUND(LEAST(l.recommended_qty, COALESCE(l.receiver_ros, 0) * 21)
                     * COALESCE(l.receiver_net_sales_per_unit, l.expected_sales_uplift / NULLIF(l.recommended_qty, 0)), 2) AS sales_3w_aed,
               l.reason AS giver_status, COALESCE(l.donor_ros, 0) = 0 AS giver_sold_zero, l.movement_note AS note,
               {dca} AS dc_stock, {w._IBT_REVIEW} AS needs_review, {w._IBT_REVIEW_WHY} AS review_reason
        FROM l LEFT JOIN h ON h.k = l.article
        ORDER BY l.country, l.donor_store, l.receiver_store, l.article""")
    ret_sql = (f"""
        WITH l AS (SELECT *, article_code AS article FROM {d.FQ}.return_to_dc_history WHERE run_id = '{rid}'), h AS ({hier})
        SELECT l.country, CAST(l.store_id AS STRING) AS store, l.store_name, l.store_grade, l.article, l.generic_article AS style,
               pn.n AS name, l.product_size AS size, h.division, h.category, h.season, h.orig_season, CAST(l.return_qty AS INT) AS qty,
               ROUND(l.unit_cost_aed, 2) AS unit_cost_aed, ROUND(l.stock_value_at_cost_aed, 2) AS value_aed,
               CAST(l.key_sizes_left AS INT) AS key_left, CAST(l.threshold AS INT) AS threshold, h.gender AS _gender
        FROM l LEFT JOIN h ON h.k = l.article
        LEFT JOIN (SELECT RT_CONFMAT AS g, MAX(TRIM(regexp_replace(TXTMD, ',[^,]*$', ''))) AS n
                   FROM prod_mena.gold.mena_sports_product_master_view WHERE MATL_CAT = '02' GROUP BY RT_CONFMAT) pn ON pn.g = l.generic_article
        ORDER BY l.country, l.store_id, l.generic_article, l.article""")
    skp_sql = (f"""
        WITH l AS (SELECT *, article_code AS article FROM {d.FQ}.inprocess_block_history WHERE run_id = '{rid}'), h AS ({hier}),
        sn AS (SELECT CAST(store_code AS STRING) AS s, MAX(store_name) AS n FROM {d.FQ}.cfg_store_grade GROUP BY 1)
        SELECT CAST(l.store_id AS STRING) AS store, sn.n AS store_name, l.article, l.generic_article AS style, h.division, h.category,
               CAST(l.last_recommended AS STRING) AS last_recommended, l.last_source AS source, CAST(l.last_qty AS INT) AS qty,
               CAST(l.times_recommended AS INT) AS times, ct.country AS _country, h.gender AS _gender, h.season AS _season
        FROM l LEFT JOIN h ON h.k = l.article LEFT JOIN sn ON sn.s = CAST(l.store_id AS STRING)
        LEFT JOIN (SELECT store_id, MAX(country) AS country FROM {d.FQ}.effective_stock GROUP BY store_id) ct ON ct.store_id = l.store_id
        ORDER BY l.store_id, l.article""")
    pn_sql = ("SELECT RT_CONFMAT AS g, MAX(TRIM(regexp_replace(TXTMD, ',[^,]*$', ''))) AS n "
              "FROM prod_mena.gold.mena_sports_product_master_view WHERE MATL_CAT = '02' GROUP BY RT_CONFMAT")
    apo_sql = (f"""
        WITH l AS (SELECT *, article_code AS article FROM {d.FQ}.apo_recommendations_history WHERE run_id = '{rid}'), h AS ({hier})
        SELECT l.country, CAST(l.store_id AS STRING) AS store, l.store_name, CAST(l.tier AS INT) AS tier, l.article,
               l.generic_article AS style, pn.n AS name, l.product_size AS size, h.division, h.category, h.season, h.orig_season,
               CAST(l.age_months AS INT) AS age_months, ROUND(100 * l.st_store, 1) AS st_pct, CAST(l.weeks_in_store AS INT) AS weeks_in_store,
               l.apo_trigger AS trigger, l.apo_reason AS reason, CAST(l.apo_qty AS INT) AS qty, ROUND(l.unit_cost_aed, 2) AS unit_cost_aed,
               ROUND(l.value_at_cost_aed, 2) AS value_aed, CONCAT(l.to_dc, ' ', COALESCE(l.to_dc_name, '')) AS to_dc, l.approver,
               h.gender AS _gender
        FROM l LEFT JOIN h ON h.k = l.article LEFT JOIN ({pn_sql}) pn ON pn.g = l.generic_article
        ORDER BY l.country, l.store_id, l.apo_trigger, l.generic_article, l.article""")
    md_sql = (f"""
        WITH l AS (SELECT * FROM {d.FQ}.markdown_candidates_history WHERE run_id = '{rid}')
        SELECT l.country, CAST(l.store_id AS STRING) AS store, l.store_name, CAST(l.tier AS INT) AS tier, l.generic_article AS style,
               pn.n AS name, l.division, l.season_tag AS season, CAST(l.age_months AS INT) AS age_months,
               CAST(l.weeks_in_store AS INT) AS weeks_in_store, CAST(l.units AS INT) AS units, ROUND(l.value_at_cost_aed, 2) AS value_aed,
               l.reason
        FROM l LEFT JOIN ({pn_sql}) pn ON pn.g = l.generic_article
        ORDER BY l.country, l.store_id, l.value_at_cost_aed DESC""")
    ns_sql = f"SELECT COUNT(DISTINCT store_id) n, COUNT(DISTINCT country) c FROM {d.FQ}.effective_stock"
    dc, ibt, ret, skp, apo, md, ns = d.par((_q, dc_sql), (_q, ibt_sql), (_opt, RET_COLS + ["_gender"], ret_sql),
                                           (_opt, SKP_COLS + ["_country", "_gender", "_season"], skp_sql),
                                           (_opt, APO_COLS + ["_gender"], apo_sql), (_opt, MD_COLS, md_sql), (_q, ns_sql))
    for df in (ret, skp, apo, md):
        for c in ("qty", "unit_cost_aed", "value_aed", "key_left", "threshold", "times", "tier", "age_months", "st_pct",
                  "weeks_in_store", "units"):
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
    for df in (dc, ibt):
        for c in df.columns:
            if c in ("needs_review", "giver_sold_zero"):
                df[c] = df[c].astype(str).str.lower().map({"true": "Y", "false": "N"})
            elif c in ("qty", "unit_price_aed", "sales_3w_aed", "store_stock", "store_sales_per_day", "dc_available",
                       "unit_cost_aed", "stock_value_at_cost_aed", "dc_stock"):
                df[c] = pd.to_numeric(df[c], errors="coerce")
    return {"dc": dc, "ibt": ibt, "ret": ret, "skp": skp, "apo": apo, "md": md, "stores": int(ns.iloc[0]["n"]), "countries": int(ns.iloc[0]["c"])}


def _col(df: pd.DataFrame, f: str) -> pd.Series:
    c = f if f in df.columns else f"_{f}"
    return df[c].astype(str) if c in df.columns else pd.Series("", index=df.index)


def options(data: dict) -> dict:
    out = {}
    for f in FILTERS:
        vals = set()
        for k in ("dc", "ibt", "ret", "apo", "md"):
            if k in data:
                vals |= set(_col(data[k], f).replace({"None": "", "nan": ""}))
        out[f] = sorted(v for v in vals if v)
    return out


def apply(data: dict, filt: dict) -> dict:
    """Keep rows matching every chosen filter (empty choice = all)."""
    out = dict(data)
    for k in ("dc", "ibt", "ret", "skp", "apo", "md"):
        if k not in data:
            continue
        df = data[k]
        m = pd.Series(True, index=df.index)
        for f, vals in (filt or {}).items():
            if vals:
                m &= _col(df, f).isin([str(v) for v in vals])
        out[k] = df[m].reset_index(drop=True)
    return out


def describe(filt: dict) -> str:
    parts = [f"{FILTERS[f]}: {', '.join(map(str, v))}" for f, v in (filt or {}).items() if v]
    return " · ".join(parts) if parts else "None - all lines"


def file_name(run: dict, filt: dict | None = None) -> str:
    tag = "_".join("-".join(map(str, v)) for v in (filt or {}).values() if v)
    tag = "".join(ch if ch.isalnum() or ch in "-_" else "" for ch in tag.replace(" ", "-"))[:60]
    return f"Nike_moves_{str(run['as_of_date'])[:10]}{'_' + tag if tag else ''}_{str(run['run_id'])[-6:]}.xlsx"


def write(run: dict, data: dict, filt: dict | None = None) -> bytes:
    """The workbook for the filtered rows; no SQL here (safe to call from the download thread)."""
    rid = str(run["run_id"])
    v = apply(data, filt)
    _e = {"apo": APO_COLS, "md": MD_COLS}
    dc, ibt, ret, skp, apo, md = (v[k].drop(columns=[c for c in v[k].columns if c.startswith("_")]) if k in v
                                  else pd.DataFrame(columns=_e[k]) for k in ("dc", "ibt", "ret", "skp", "apo", "md"))

    F = "Arial"
    hdr_font, hdr_fill = Font(name=F, bold=True, color="FFFFFF", size=10), PatternFill("solid", fgColor="20274C")
    body = Font(name=F, size=10)
    thin = Side(style="thin", color="C9D2D2")
    wb = Workbook()


    def sheet(ws, df, heads, widths, money=(), dec=()):
        for j, (h, wd) in enumerate(zip(heads, widths), 1):
            c = ws.cell(1, j, h); c.font = hdr_font; c.fill = hdr_fill
            c.alignment = Alignment(wrap_text=True, vertical="center")
            ws.column_dimensions[get_column_letter(j)].width = wd
        ws.row_dimensions[1].height = 30
        for i, row in enumerate(df.itertuples(index=False), 2):
            ws.cell(i, 1, i - 1).font = body
            for j, v in enumerate(row, 2):
                c = ws.cell(i, j, None if (isinstance(v, float) and pd.isna(v)) else v)
                c.font = body
        for j, col in enumerate(["#"] + list(df.columns), 1):
            fmt = "#,##0.00" if col in money else "0.000" if col in dec else None
            if fmt:
                for i in range(2, len(df) + 2):
                    ws.cell(i, j).number_format = fmt
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(heads))}{len(df) + 1}"


    ws_dc = wb.active; ws_dc.title = "DC transfer"
    sheet(ws_dc, dc, ["#", "Country", "From (DC)", "To store", "To store name", "Grade", "Article (SKU)", "Style", "Style name", "Size",
                      "Division", "Category", "Gender", "Season", "Original season", "Qty", "Unit price AED", "3-wk sales AED",
                      "Engine reason", "Store stock", "Store sales / day", "DC available", "Needs review"],
          [5, 8, 10, 9, 26, 7, 16, 14, 28, 7, 13, 16, 9, 11, 11, 6, 11, 12, 16, 8, 9, 9, 8],
          money=("unit_price_aed", "sales_3w_aed"), dec=("store_sales_per_day",))
    ws_ibt = wb.create_sheet("IBT")
    sheet(ws_ibt, ibt, ["#", "Country", "From store", "From store name", "To store", "To store name", "Grade", "Article (SKU)", "Style",
                        "Style name", "Size", "Division", "Category", "Gender", "Season", "Original season", "Qty", "Unit cost AED",
                        "Stock value at cost AED", "3-wk sales AED", "Giver status", "Giver sold 0", "Engine note",
                        "DC stock (saleable)", "Needs review", "Review reason"],
          [5, 8, 9, 26, 9, 26, 7, 16, 14, 28, 7, 13, 16, 9, 11, 11, 6, 10, 12, 12, 12, 8, 40, 9, 8, 34],
          money=("unit_cost_aed", "stock_value_at_cost_aed", "sales_3w_aed"))

    ws_apo = wb.create_sheet("APO (pull-out to DC)")
    sheet(ws_apo, apo, ["#", "Country", "Store", "Store name", "Tier", "Article (SKU)", "Style", "Style name", "Size", "Division",
                        "Category", "Season", "Original season", "Age (months)", "Sell-through %", "Weeks in store", "Trigger",
                        "Reason", "Qty", "Unit cost AED", "Value at cost AED", "To DC", "Approver"],
          [5, 8, 8, 26, 5, 16, 14, 28, 7, 13, 16, 11, 11, 7, 8, 7, 10, 40, 6, 10, 12, 20, 14], money=("unit_cost_aed", "value_aed"))
    ws_md = wb.create_sheet("Markdown candidates")
    sheet(ws_md, md, ["#", "Country", "Store", "Store name", "Tier", "Style", "Style name", "Division", "Season", "Age (months)",
                      "Weeks in store", "Units", "Value at cost AED", "Reason"],
          [5, 8, 8, 26, 5, 14, 28, 13, 11, 7, 7, 7, 12, 44], money=("value_aed",))

    ws_ret = wb.create_sheet("Return to DC (review)")
    sheet(ws_ret, ret, ["#", "Country", "Store", "Store name", "Grade", "Article (SKU)", "Style", "Style name", "Size", "Division",
                        "Category", "Season", "Original season", "Qty", "Unit cost AED", "Stock value at cost AED",
                        "Key sizes left", "Full needs more than"],
          [5, 8, 8, 26, 7, 16, 14, 28, 7, 13, 16, 11, 11, 6, 10, 12, 9, 9], money=("unit_cost_aed", "value_aed"))
    ws_skp = wb.create_sheet("Skipped - in process")
    sheet(ws_skp, skp, ["#", "Store", "Store name", "Article (SKU)", "Style", "Division", "Category", "Last recommended",
                        "Movement", "Qty then", "Times recommended"],
          [5, 8, 26, 16, 14, 13, 16, 12, 10, 8, 10])

    # Summary: formulas over the two line sheets
    sm = wb.create_sheet("Summary", 0)
    sm["A1"] = "Nike recommended moves · execution list"; sm["A1"].font = Font(name=F, bold=True, size=14, color="20274C")
    meta = [("Engine run", rid), ("Run time (UTC)", str(pd.to_datetime(run["run_ts"]))[:16]),
            ("Stock as at close of", str(run["as_of_date"])), ("Scope", f"{data['stores']} Nike stores with stock · {data['countries']} countries"), ("Filters", describe(filt)),
            ("Exported", datetime.now().strftime("%Y-%m-%d %H:%M"))]
    for i, (a, b) in enumerate(meta, 3):
        sm.cell(i, 1, a).font = Font(name=F, bold=True, size=10); sm.cell(i, 2, b).font = body
    r0 = 10
    heads = ["Movement", "Country", "Lines", "Qty", "3-wk sales AED", "Lines needing review", "Qty needing review"]
    for j, h in enumerate(heads, 1):
        c = sm.cell(r0, j, h); c.font = hdr_font; c.fill = hdr_fill
    codes = sorted(set(dc["country"]) | set(ibt["country"]))
    row = r0 + 1
    first = row
    for mv, sh, n, qc, vc, rc in [("DC transfer", "'DC transfer'", len(dc), "P", "R", "W"), ("IBT", "IBT", len(ibt), "Q", "T", "Y")]:
        end = n + 1
        for cc in sorted(set((dc if mv == "DC transfer" else ibt)["country"])):
            sm.cell(row, 1, mv); sm.cell(row, 2, cc)
            sm.cell(row, 3, f'=COUNTIF({sh}!$B$2:$B${end},$B{row})')
            sm.cell(row, 4, f'=SUMIF({sh}!$B$2:$B${end},$B{row},{sh}!${qc}$2:${qc}${end})')
            sm.cell(row, 5, f'=SUMIF({sh}!$B$2:$B${end},$B{row},{sh}!${vc}$2:${vc}${end})')
            sm.cell(row, 6, f'=COUNTIFS({sh}!$B$2:$B${end},$B{row},{sh}!${rc}$2:${rc}${end},"Y")')
            sm.cell(row, 7, f'=SUMIFS({sh}!${qc}$2:${qc}${end},{sh}!$B$2:$B${end},$B{row},{sh}!${rc}$2:${rc}${end},"Y")')
            row += 1
    last = row - 1
    sm.cell(row, 1, "Total")
    for j in range(3, 8):
        col = get_column_letter(j)
        sm.cell(row, j, f"=SUM({col}{first}:{col}{last})")
    for i in range(r0 + 1, row + 1):
        for j in range(1, 8):
            c = sm.cell(i, j); c.font = Font(name=F, size=10, bold=(i == row)); c.border = Border(top=thin)
            if j in (3, 4, 6, 7): c.number_format = "#,##0"
            if j == 5: c.number_format = "#,##0"
    row += 2
    for lab, val in [("APO (pull-out to DC): review numbers, not for action", f"{len(apo):,} lines · {int(apo.qty.sum() if len(apo) else 0):,} units · "
                      f"AED {float(apo.value_aed.sum() if len(apo) else 0):,.0f} at cost · "
                      + (" · ".join(f"{k} {int(g):,}" for k, g in apo.groupby('trigger')['qty'].sum().items()) if len(apo) else "")),
                     ("Markdown candidates (list, not a move)", f"{len(md):,} store x styles · {int(md.units.sum() if len(md) else 0):,} units · "
                      f"AED {float(md.value_aed.sum() if len(md) else 0):,.0f} at cost"),
                     ("Return to DC (review, not a move)", f"{len(ret):,} lines · {int(ret.qty.sum() if len(ret) else 0):,} units · "
                      f"AED {float(ret.value_aed.sum() if len(ret) else 0):,.0f} at cost"),
                     ("Skipped - in process", f"{len(skp):,} store x SKU approved / sent in the app in the previous 2 days")]:
        sm.cell(row, 1, lab).font = Font(name=F, bold=True, size=10); sm.cell(row, 3, val).font = body; row += 1
    for j, wd in enumerate([14, 10, 9, 10, 15, 18, 17], 1):
        sm.column_dimensions[get_column_letter(j)].width = wd
    sm.column_dimensions["A"].width = 22

    nt = wb.create_sheet("Notes")
    notes = [
        ("How to read this list", True),
        ("One row per recommended move: an article (SKU, i.e. style x size) from one site to another, with the quantity.", False),
        ("DC transfer = DC to store replenishment. IBT = store to store consolidation.", False),
        ("Needs review = Y: the engine flags the line for a person (it takes the store above its tier size max: Tier 1 5, Tier 2 / NFS 3 a size). "
         "These are recommendations, not yet approved by an allocator or manager.", False),
        ("3-wk sales AED = expected sales in the next 3 weeks at the receiving store's selling rate, capped at the qty moved "
         "(min(qty, store sales per day x 21) x price). Price: DC transfer = unit retail price; IBT = receiving store's net price per unit.", False),
        ("Giver sold 0 = Y: the giving store sold none of this article in the sales window (zero seller).", False),
        ("Stock is as at the close of the date on the Summary sheet; quantities can differ if stock has moved since.", False),
        ("Category = business category from the NIKE Business Converter.", False),
        ("What changed after the Ajaya / Sonam validation", True),
        ("No DC replenishment of a style the store no longer holds or sells, and none to a store with an APO flag in the last 90 days.", False),
        ("A store that sells a size faster than the receiver keeps 28 days of its own sales; donors give slowest seller first.", False),
        ("A donor that still sells a style never gives away its last unit of a core size. Same full-size rule for every grade.", False),
        ("Size fill: a store holding a style but missing up to 2 core sizes the DC holds gets 1 unit of each (DC transfer, reason REPLEN_FULL_SIZE).", False),
        ("DC replenishment demand uses the last 28 days of sales (was 90).", False),
        ("Consolidation is capped at what the receiver sells in 14 days (minimum 1 unit for display), across all donors.", False),
        ("Return to DC (review): a store that gives stock in this list and is left with a cut size run of a style it no longer "
         "sells - what no other store took. Review only; raise the APO yourself if you agree.", False),
        ("Skipped - in process: store x SKU approved or sent to SAP from the app in the previous 2 days is not recommended "
         "again (an open STO is not visible until goods issue). Empty until lines are approved / sent through the app.", False),
        ("DC stock (saleable) on IBT lines: saleable DC stock for that country now. If it is above 0, check DC-first before moving.", False),
        ("APO and markdown (business decisions 12 Dec)", True),
        ("APO figures are review numbers for now (business 14 Dec): do not action them. Age in dev = months since the store "
         "last received the style (last GRN), for now; business to confirm the basis. "
         "APO (pull-out to DC) = stock no other store will sell, pulled back to the country's own DC after store-to-store moves. "
         "Triggers in order: AGE_18M = non-core older than 18 months (any store); AGE_TIER = Tier 1 older than 6 months or Tier 2 "
         "older than 9 months (to the DC, then NFS); CAPACITY = store division still above 120% of capacity, lowest sell-through "
         "styles first (a style that sells keeps 2 units). Core (CORE, YEAR), stock under 3 weeks in the store and styles the "
         "store receives in this list are never pulled. No weekly volume cap yet: quantities are the full backlog.", False),
        ("Age = months since the earlier of the season start and the style's first sale anywhere in GMG. Sell-through % = the "
         "store's sell-through of the style from the weekly sell-through email (sold / (opening stock + received)).", False),
        ("Markdown candidates = zero sellers (no sale after 3+ weeks in the store) that no other store took and APO does not "
         "pull. Business rule: other stores first, then markdown, then pull out. A list for review, not a move.", False),
        ("What changed after the 30 Nov validation", True),
        ("A+ display sizes go only to an A+ store that sold the style in the last 14 days (no more 'MOE sold 0' lines).", False),
        ("One role per store x style: a store that needs sizes of a style does not give away other sizes of it, and a store "
         "that gives a style away gets no DC lines for it.", False),
        ("Style sales speed now counts every size the store sold, including sizes it has since sold out of.", False),
        ("Season = the CURRENT SAP season code + year (article master RF_SEASON + RT_SEAYR, same as SAP ATP), e.g. HOCF 2026. "
         "SPRG/SUMR/FALL/HOLI = Spring/Summer/Fall/Holiday; xxCF = carried forward; CORE/YEAR = all-year. "
         "Original season = the launch season (ZCHSEASON + ZCHSEASYR), for reference only.", False),
        ("Needs review = Y also when the receiver does not sell the style, the giver sells the style faster, or it is an A+ "
         "display size. Review reason says which.", False),
    ]
    for i, (t, b) in enumerate(notes, 1):
        c = nt.cell(i, 1, t); c.font = Font(name=F, bold=b, size=12 if b else 10); c.alignment = Alignment(wrap_text=True)
    nt.column_dimensions["A"].width = 120

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build(run: dict, filt: dict | None = None) -> bytes:
    return write(run, load(str(run["run_id"])), filt)
