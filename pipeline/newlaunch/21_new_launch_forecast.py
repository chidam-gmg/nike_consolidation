# Databricks notebook source
# MAGIC %md # New-article (launch) forecast — target seasons

# COMMAND ----------
from __future__ import annotations

# COMMAND ----------
import os
dbutils.widgets.text("schema", "nike_consolidation_dev")
os.environ["NIKE_SCHEMA"] = dbutils.widgets.get("schema")

# COMMAND ----------
"""SQL for the new-article (launch) forecast. Shared by the Databricks notebook and local tests."""
import os
# dev until v2 is signed off (new_launch_v2_spec.md); the notebook's "schema" widget sets NIKE_SCHEMA
FQ = "sports_analytics_test." + os.environ.get("NIKE_SCHEMA", "nike_consolidation_dev")
PM = "prod_mena.gold.mena_sports_product_master_view"
SM = "prod_mena.gold.mena_sports_store_master_view"
SALES = "sap_gmg_datalake.silver.fct_sap_sales_detail_v"
TARGET_FROM_YEAR = 2027           # target = every season from this year on with styles in the master (nl_engine.target_seasons)

_ART = f"""art AS (SELECT MATERIAL art, MAX(RT_CONFMAT) parent FROM {PM} WHERE MATL_CAT = '02' AND MATERIAL LIKE 'NK%' GROUP BY MATERIAL),
nike AS (SELECT PLANT store, MAX(COUNTRY) country FROM {SM} WHERE PLANTCAT = 'A' AND `/BIC/ZBU` = 'NIKE' AND COUNTRY <> '' GROUP BY PLANT)"""

# Launch history: units per style x country x week since the style first sold anywhere (weeks 0-12), retail + ecom.
# Styles whose first sale is from 1 Jun 2024 (data starts Mar 2024, so earlier "first sales" may be old styles)
# up to 13 weeks before the last full week (so all 13 weeks are observed).
LAUNCH = f"""WITH {_ART},
s AS (SELECT a.parent, n.country, s.site_code store, s.txn_date d, GREATEST(s.txn_qty, 0) q FROM {SALES} s
      JOIN art a ON a.art = s.variant_article_code JOIN nike n ON n.store = s.site_code
      WHERE s.distr_channel IN ('10', '20') AND s.txn_date >= DATE'2024-03-01'),
f AS (SELECT parent, MIN(d) first_sale FROM s GROUP BY parent
      HAVING MIN(d) >= DATE'2024-06-01' AND MIN(d) <= date_sub(date_trunc('week', current_date()), 7 * 14))
SELECT s.parent, s.country, f.first_sale, CAST(floor(datediff(s.d, f.first_sale) / 7) AS INT) wk,
       SUM(s.q) units, COUNT(DISTINCT s.store) stores
FROM s JOIN f USING (parent) WHERE s.d < date_add(f.first_sale, 91)
GROUP BY s.parent, s.country, f.first_sale, CAST(floor(datediff(s.d, f.first_sale) / 7) AS INT)"""

# Weekly availability through each launch window: Nike stores holding any stock of the style on the Wednesday snapshot
# (ATP history starts 2025-01-20, so earlier launches have none). Used to gross up launch sales after a sell-out.
LAUNCH_AVAIL = f"""WITH {_ART},
s AS (SELECT a.parent, s.txn_date d FROM {SALES} s JOIN art a ON a.art = s.variant_article_code JOIN nike n ON n.store = s.site_code
      WHERE s.distr_channel IN ('10', '20') AND s.txn_date >= DATE'2024-03-01'),
f AS (SELECT parent, MIN(d) first_sale FROM s GROUP BY parent
      HAVING MIN(d) >= DATE'2025-01-20' AND MIN(d) <= date_sub(date_trunc('week', current_date()), 7 * 14))
SELECT f.parent, CAST(floor(datediff(x.c_file_date, f.first_sale) / 7) AS INT) wk, COUNT(DISTINCT x.site_code) stores_in_stock
FROM sap_gmg_datalake.bronze.atp_detail x JOIN art a ON a.art = x.article_code JOIN f ON f.parent = a.parent
JOIN nike n ON n.store = x.site_code
WHERE x.storage_location = 'SL01' AND dayofweek(x.c_file_date) = 4 AND x.atp_qty > 0
  AND x.c_file_date >= f.first_sale AND x.c_file_date < date_add(f.first_sale, 91)
GROUP BY 1, 2"""

# Every Nike style that ever sold in a Nike store (no first-sale window): decides carryover / partial / new
EVER_SOLD = f"""WITH {_ART}
SELECT a.parent, MIN(s.txn_date) first_sale, MAX(s.txn_date) last_sale, SUM(GREATEST(s.txn_qty, 0)) units
FROM {SALES} s JOIN art a ON a.art = s.variant_article_code JOIN nike n ON n.store = s.site_code
WHERE s.distr_channel IN ('10', '20') AND s.txn_date >= DATE'2024-03-01'
GROUP BY a.parent HAVING SUM(GREATEST(s.txn_qty, 0)) > 0"""

# Attributes for every Nike style (history and the target season)
ATTRS = f"""SELECT RT_CONFMAT parent, MAX(split(RT_CONFMAT, '-')[0]) model, MAX(get(split(RT_CONFMAT, '-'), 1)) colourway,
       MAX(TRIM(`/BIC/ZRWGH2_T`)) division, MAX(TRIM(CM_CDT3_TXTMD)) ah2, MAX(TRIM(`/BIC/ZCHWGH5`)) gender,
       MAX(TRIM(`/BIC/ZRWGH3_T`)) sport, MAX(TRIM(CM_CDT4_TXTMD)) silhouette, MAX(Global_price) rrp,
       MAX(TRIM(`/BIC/ZZPLC_TXTMD`)) plc, MAX(upper(trim(`/BIC/ZCHSEASON`))) season, MAX(`/BIC/ZCHSEASYR`) season_year,
       MAX(regexp_replace(TXTMD, ',[^,]*$', '')) name, MIN(CREATEDON) created
FROM {PM} WHERE MATL_CAT = '02' AND MATERIAL LIKE 'NK%' GROUP BY RT_CONFMAT"""

COLOUR = f"""SELECT parent, colour, url FROM {FQ}.dim_product_image"""

# Product attributes read from images (Databricks vision endpoint); styles without a row use the attribute fallback
IMAGE_TAGS_SQL = f"""SELECT parent, source, fit, pattern, graphic_size, text_graphic, logo_size, style, base_colour
FROM {FQ}.nl_image_tags"""

# Image fingerprints (CLIP) for visual similarity in the image + attribute look-alikes
EMBEDDINGS_SQL = f"""SELECT parent, embedding FROM {FQ}.nl_image_embeddings"""

# Nike catalogue per style (dev: SP27 export, pipeline/dev/load_sp27_catalogue.py): launch date and selling window
LINE_SHEET = f"SELECT parent, rrp_aed, intro_date, exit_date FROM {FQ}.nl_line_sheet"

# Buyer review of look-alikes (New launches tab): latest decision per style x analogue; rejected ones are left out
REVIEW = f"""SELECT parent, analogue FROM (
  SELECT parent, analogue, decision, ROW_NUMBER() OVER (PARTITION BY parent, analogue ORDER BY decided_at DESC) rn
  FROM {FQ}.nl_analogue_review) WHERE rn = 1 AND decision = 'reject'"""

# ---- Opening pack (22_new_launch_opening_pack): reads the saved launch forecast, so it reruns alone when the buy lands
PACK_FC = f"SELECT parent, name, division, ah2, gender, units_13w, units_p80, units_window_p80, confidence, launch_week FROM {FQ}.nl_forecast"
PACK_FC_COUNTRY = f"SELECT parent, country, units_13w FROM {FQ}.nl_forecast_country"
PACK_WEEKLY = f"SELECT parent, wk, units_p50, in_window FROM {FQ}.nl_forecast_weekly"
PACK_SIZES = f"""SELECT p.RT_CONFMAT parent, p.MATERIAL art, MAX(CASE WHEN TRIM(p.RT_SIZE) = '-' THEN '0.5' ELSE TRIM(p.RT_SIZE) END) size,
       MAX(COALESCE(ak.is_key_size, 0)) key_size
FROM {PM} p JOIN (SELECT DISTINCT parent FROM {FQ}.nl_forecast) f ON f.parent = p.RT_CONFMAT
LEFT JOIN {FQ}.art_size_key ak ON ak.article_code = p.MATERIAL
WHERE p.MATL_CAT = '02' GROUP BY p.RT_CONFMAT, p.MATERIAL"""
PACK_STORES = f"""SELECT sm.COUNTRY country, sm.PLANT store, MAX(sm.`/BIC/ZNAME1`) store_name,
       MAX(COALESCE(csg.grade, CASE WHEN TRIM(sm.`/BIC/ZCH_CL_GR`) IN ('', 'NA', 'N-A') OR sm.`/BIC/ZCH_CL_GR` IS NULL
                                    THEN 'UNGRADED' ELSE TRIM(sm.`/BIC/ZCH_CL_GR`) END)) grade
FROM {SM} sm LEFT JOIN {FQ}.cfg_store_grade csg ON csg.store_code = sm.PLANT
WHERE sm.PLANTCAT = 'A' AND sm.`/BIC/ZBU` = 'NIKE' AND sm.COUNTRY <> ''
GROUP BY sm.COUNTRY, sm.PLANT"""
# store x division x gender units, last 26 full weeks, every Nike article (in-season launches included, not only CORE)
PACK_STORE_UNITS = f"""WITH {_ART},
g AS (SELECT MATERIAL art, MAX(TRIM(`/BIC/ZRWGH2_T`)) division, MAX(TRIM(`/BIC/ZCHWGH5`)) gender FROM {PM}
      WHERE MATL_CAT = '02' AND MATERIAL LIKE 'NK%' GROUP BY MATERIAL),
bounds AS (SELECT date_sub(date_trunc('week', current_date()), 1) AS last_day)
SELECT n.country, s.site_code store, g.division, g.gender, SUM(GREATEST(s.txn_qty, 0)) units
FROM {SALES} s JOIN g ON g.art = s.variant_article_code JOIN nike n ON n.store = s.site_code
WHERE s.distr_channel IN ('10', '20')
  AND s.txn_date > date_sub((SELECT last_day FROM bounds), 7 * 26) AND s.txn_date <= (SELECT last_day FROM bounds)
GROUP BY 1, 2, 3, 4 HAVING SUM(GREATEST(s.txn_qty, 0)) > 0"""
PACK_CURVE = f"SELECT country, cluster, size, units_26w FROM {FQ}.fc_size_curve"
PACK_BANDS = f"SELECT band_order, nb_alpha FROM {FQ}.fc_error_bands"
# buyer's buy file, when loaded (parent, country, buy_qty); absent -> buy assumed = 13-week P80
PACK_BUY = f"SELECT parent, country, buy_qty FROM {FQ}.nl_buy"

# COMMAND ----------
"""New-article (launch) forecast — styles with no sales history.

A new style borrows from the closest styles that have launched before, strongest evidence first:
  A · same model     earlier colourways of the same Nike model (style code before the dash)
  B · look-alikes    the k past launches most like it in the same division x gender: AH2 category, sport,
                     silhouette, life cycle, colour family (decoded from the colourway code) and retail price
  C · cluster        the typical launch in its division x AH2 x gender (fallback)
The forecast is the first 13 weeks after launch, per country, with a weekly launch curve and a high case (P80)
from the back-test spread. Look-alike estimates are the average of the 20 closest without the highest and lowest (the
median forecasts ~30% low because a few launches carry much of the volume; the plain average of 10 ran +13-31% high);
A and B are blended 50/50. Back-test (nl_experiment, 2026-11-20), style-level error / within 2x / bias:
SP26 79% / 45% / +3%, FA25 97% / 36% / +13%, SU26 78% / 47% / +6% (v1: 84% / 44% / +13% on SP26).
"""

import numpy as np
import pandas as pd

WEEKS = 13
K = 20                            # look-alikes kept and averaged (v1: 10); harness v2 step 3, 2026-11-20
ESTIMATOR = "trim"                # average without the highest and lowest (v1: plain mean) — removes most of v1's bias
W_MODEL = 0.5
LOW_LOOK = 0.45                   # look-alikes below this visual similarity are not really alike (CLIP, apparel)
# per division: footwear uses SigLIP on ~95 px images (SP27 line sheet; history reduced to match). Below 0.714 (bottom
# quarter of 1,389 men's laced-shoe launches, FA25 / SP26 / SU26) the forecast missed by 139% and ran +56% high
LOW_LOOK_BY_DIVISION = {"FOOTWEAR": 0.714}
# Forecast scaled by how alike the look-alikes look (actual / forecast per quarter of look similarity, same 1,389
# launches). Leave-one-season-out: error -9 to -11 pts, bias from +20-30% to -7..+10%, within 2x +1.7 / +3.5 / -0.2 pt.
# Image tags as look-alike weights did not hold out of sample (learn_scope.py), so images adjust and flag, not match.
LOOK_SCALE = {("FOOTWEAR", "MENS", "LACED SHOES"): {"edges": [0.714, 0.763, 0.803], "factors": [0.641, 0.77, 0.884, 0.869]}}


def look_of(detail: list) -> float:
    """Average visual similarity of the look-alikes that have an image (at least 5), else NaN."""
    v = [x["look"] for x in detail if x.get("look") is not None]
    return float(np.mean(v)) if len(v) >= 5 else np.nan


def look_scale(fc: pd.DataFrame, meta: pd.DataFrame) -> pd.Series:
    """Factor per style from LOOK_SCALE (1.0 outside its scopes or without an image)."""
    look = fc["detail"].apply(look_of)
    key = list(zip(fc["parent"].map(meta["division"]), fc["parent"].map(meta["gender"]), fc["parent"].map(meta["ah2"])))
    out = []
    for k, lk in zip(key, look):
        cfg = LOOK_SCALE.get(k)
        out.append(cfg["factors"][int(np.searchsorted(cfg["edges"], lk, side="right"))] if cfg and pd.notna(lk) else 1.0)
    return pd.Series(out, index=fc.index)
TEE_TAGS = ["fit", "pattern", "graphic_size", "text_graphic", "logo_size", "style", "base_colour"]
SHOE_TAGS = ["cut", "upper", "midsole", "closure", "colour_blocking", "shoe_style"]      # + base_colour (v2, footwear)
IMAGE_TAGS = TEE_TAGS + SHOE_TAGS
MASTER_W = {"ah2": 3.0, "sport": 2.0, "silhouette": 1.5, "plc": 1.0, "colour_family": 1.0, "price": 2.0}
# Image + attribute weights, learned per scope where they have been validated (tees launched Mar-Oct 2025, checked on
# Spring 2026 tees). A style uses them only if it is in scope AND has an image read; otherwise MASTER_W (fallback).
IMAGE_WEIGHTS = {
    ("APPAREL", "MENS", "TEES AND T-SHIRTS"): {
        "weights": {"sport": 5.0, "silhouette": 5.0, "plc": 0.5, "family": 2.0, "price": 3.0, "colour_family": 0.0,
                    "fit": 0.5, "pattern": 1.0, "graphic_size": 0.0, "text_graphic": 1.0, "logo_size": 5.0,
                    "style": 0.0, "base_colour": 1.0, "look": 20.0},
        # look = visual similarity of the image fingerprints (CLIP cosine). It adds nothing to accuracy on its own
        # (learning set it to 0) but at 20 accuracy holds (80% vs 79% error, within 2x 48% vs 45%) and the look-alikes
        # actually look alike (similarity 0.69 vs 0.63); forecasts run higher on these styles (bias +19% vs +10%).
        "validation": {"styles": 301, "error": 0.80, "within_2x": 0.48, "rank": 0.48, "bias": 0.19,
                       "error_fallback": 0.86, "within_2x_fallback": 0.38, "rank_fallback": 0.42, "bias_fallback": 0.05},
    },
}


def family(name) -> str:
    """Product family from the name's first three words, e.g. 'AIR JORDAN 4', 'M NK DF'."""
    return " ".join("".join(ch if ch.isalnum() or ch == " " else " " for ch in str(name).upper()).split()[:3])


def colour_map(attrs: pd.DataFrame, colour: pd.DataFrame) -> dict:
    """First character of the colourway code -> most common colour family on styles that have one (learned)."""
    x = attrs.merge(colour, on="parent").dropna(subset=["colourway", "colour"])
    x["c0"] = x["colourway"].str[0]
    return x.groupby("c0")["colour"].agg(lambda s: s.value_counts().index[0]).to_dict()


def attributes(attrs: pd.DataFrame, colour: pd.DataFrame, cmap: dict, tags: pd.DataFrame | None = None) -> pd.DataFrame:
    a = attrs.merge(colour[["parent", "colour", "url"]], on="parent", how="left")
    a["family"] = a["name"].map(family)
    if tags is not None and len(tags):
        tg = tags.reindex(columns=["parent"] + IMAGE_TAGS + ["source"])          # older tag tables lack the footwear columns
        a = a.merge(tg.rename(columns={"source": "image_source"}), on="parent", how="left")
    else:
        for c in IMAGE_TAGS + ["image_source"]:
            a[c] = None
    a["rrp"] = pd.to_numeric(a["rrp"], errors="coerce")
    a["colour_family"] = a["colour"].fillna(a["colourway"].fillna("").str[:1].map(cmap))
    for c in ("division", "ah2", "gender", "sport", "silhouette", "plc", "colour_family"):
        a[c] = a[c].fillna("NA")
    a["price_band"] = np.ceil(a.groupby(["division", "ah2"])["rrp"].rank(pct=True) * 5)
    return a


MIN_POOL = 30


def cascade(t, g_dg: pd.DataFrame | None, g_div: pd.DataFrame | None, min_pool: int = MIN_POOL) -> tuple:
    """Candidates for target t, strictest first, until at least min_pool remain:
    1 same AH2 + price band · 2 same AH2 + neighbouring bands · 3 division x gender (v1) · 4 division, gender or UNISEX."""
    levels = []                       # (level, candidates)
    if g_dg is not None and len(g_dg):
        same = g_dg["ah2"] == t.ah2
        if pd.notna(t.price_band):
            levels += [(1, g_dg[same & (g_dg["price_band"] == t.price_band)]),
                       (2, g_dg[same & ((g_dg["price_band"] - t.price_band).abs() <= 1)])]
        levels.append((3, g_dg))
    if g_div is not None and len(g_div):
        levels.append((4, g_div if t.gender == "UNISEX" else g_div[g_div["gender"].isin([t.gender, "UNISEX"])]))
    for level, c in levels:
        if len(c) >= min_pool:
            return c, level
    return (levels[-1][1], levels[-1][0]) if levels else (None, None)


def history(launch: pd.DataFrame, attr: pd.DataFrame, avail: pd.DataFrame | None = None) -> tuple:
    """Per launched style: 13-week units (region total and per country), store breadth, weekly curve."""
    L = launch.copy()
    for c in ("units", "stores", "wk"):
        L[c] = pd.to_numeric(L[c], errors="coerce").fillna(0)
    L["first_sale"] = pd.to_datetime(L["first_sale"])
    L = L[L["wk"] < WEEKS]
    by_c = L.groupby(["parent", "country"]).agg(units=("units", "sum"), stores=("stores", "max")).reset_index()
    tot = by_c.groupby("parent").agg(units=("units", "sum"), stores=("stores", "sum")).reset_index()
    tot = tot.merge(L.groupby("parent")["first_sale"].first().reset_index(), on="parent").merge(attr, on="parent", how="left")
    share = by_c.assign(share=by_c["units"] / by_c.groupby("parent")["units"].transform("sum").replace(0, np.nan))
    curve = L.groupby(["parent", "wk"])["units"].sum().unstack(fill_value=0).reindex(columns=range(WEEKS), fill_value=0)
    tot["demand"] = tot["parent"].map(launch_demand(curve, avail)).fillna(tot["units"]) if avail is not None else tot["units"]
    return tot, share[["parent", "country", "share"]].fillna(0), curve


def launch_demand(curve: pd.DataFrame, avail: pd.DataFrame) -> pd.Series:
    """13-week demand per launch, sales grossed up in weeks after a sell-out. Availability = stores in stock / the most
    stores that held it so far in the launch (the early ramp-up is roll-out, not a stock-out). Below 70%: sales /
    sqrt(availability), floored at 0.3 — same rule as the CORE forecast (fc_engine.demand_from_sales)."""
    st = avail.pivot_table(index="parent", columns="wk", values="stores_in_stock", aggfunc="sum")
    st = st.reindex(columns=range(WEEKS)).fillna(0)
    st = st.loc[st.index.intersection(curve.index)]
    y = curve.loc[st.index].values.astype(float)
    peak = np.maximum.accumulate(st.values, axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        av = np.where(peak > 0, st.values / peak, np.nan)
    low = ~np.isnan(av) & (av < 0.7)
    y[low] = y[low] / np.sqrt(np.clip(av[low], 0.3, 1))
    return pd.Series(y.sum(axis=1), index=st.index)


def _price(t, H):
    if not t.rrp or not t.rrp > 0:
        return np.zeros(len(H))
    r = H["rrp"].values
    return np.nan_to_num(np.exp(-np.abs(np.log(np.where(r > 0, r, np.nan) / t.rrp)) / 0.25))


def _parts(t, H, w: dict, emb: dict | None = None, show_look: bool = False) -> tuple:
    """Weighted similarity of target t to every row of H, plus each attribute's match (1/0, price 0-1, look = visual
    similarity 0-1 from image fingerprints)."""
    parts = {}
    if (w.get("look", 0) or show_look) and emb is not None and t.parent in emb:   # show_look: for review, not scored
        parts["look"] = np.array([float(emb[p] @ emb[t.parent]) if p in emb else np.nan for p in H["parent"]])
    for f in ("ah2", "sport", "silhouette", "plc", "colour_family", "family") + tuple(IMAGE_TAGS):
        if w.get(f, 0) and f in H:
            v = getattr(t, f, None)
            parts[f] = ((H[f].values == v) & pd.notna(v)).astype(float)
    if w.get("price", 0):
        parts["price"] = _price(t, H)
    total = sum(w.get(f, 0) * np.nan_to_num(m) for f, m in parts.items()) if parts else np.zeros(len(H))
    return np.asarray(total, float), parts


def _score(t, H):
    """Similarity of target row t to history H with the fallback (master attribute) weights."""
    return _parts(t, H, MASTER_W)[0]


def _estimate(units: np.ndarray, sc: np.ndarray, how: str) -> float:
    """Look-alike estimate from the k best: mean (v1), score-weighted mean, or mean without the highest and lowest."""
    if how == "wmean" and sc.sum() > 0:
        return float(np.average(units, weights=sc))
    if how == "trim" and len(units) > 4:
        return float(np.sort(units)[1:-1].mean())
    return float(units.mean())


def forecast(targets: pd.DataFrame, hist: pd.DataFrame, w_model: float = W_MODEL, k: int = K, emb: dict | None = None,
             image_weights: dict | None = None,
             w: dict | None = None, estimator: str = ESTIMATOR, k_keep: int = K, use_cascade: bool = False,
             min_pool: int = MIN_POOL, use_demand: bool = False, per_store: bool = False,
             exclude: dict | None = None, show_look: bool = False) -> pd.DataFrame:
    """One row per target style: tier, method, A / B / C estimates (13-week region units), blend, analogues with the
    score and the attributes each one matched. w = fallback weights (default MASTER_W); the estimate uses the k best,
    the k_keep best are kept for review."""
    w_fb = w or MASTER_W
    H = hist.reset_index(drop=True)
    if use_demand:                    # estimate from demand (sales grossed up after sell-outs) instead of sales
        H = H.assign(units=H["demand"])
    by_dg = {key: g for key, g in H.groupby(["division", "gender"])}
    by_model = {m: g for m, g in H.groupby("model")}
    by_div = {d: g for d, g in H.groupby("division")}
    clus = H.groupby(["division", "ah2", "gender"])["units"].mean()
    rows = []
    for t in targets.itertuples():
        drop = (exclude or {}).get(t.parent, set()) | {t.parent}        # buyer-rejected analogues (nl_analogue_review)
        sib = by_model.get(t.model)
        sib = sib[~sib["parent"].isin(drop)] if sib is not None else None
        a = float(sib["units"].mean()) if sib is not None and len(sib) else np.nan
        g, level = by_dg.get((t.division, t.gender)), None
        if use_cascade:
            g, level = cascade(t, g, by_div.get(t.division), min_pool)
        if g is not None and exclude and t.parent in exclude:
            g = g[~g["parent"].isin(drop)]
        b, ana, detail, method = np.nan, [], [], "attributes"
        if g is not None and len(g):
            img = (IMAGE_WEIGHTS if image_weights is None else image_weights).get((t.division, t.gender, t.ah2))
            if img and pd.notna(getattr(t, "image_source", None)):        # an image was read for this style
                cand = g[(g["ah2"] == t.ah2) & g["image_source"].notna()]
                if img["weights"].get("look") and emb is not None:
                    cand = cand[cand["parent"].isin(emb.keys())] if t.parent in emb else cand.iloc[0:0]
                if len(cand) >= 5 * k:
                    g, wt, method = cand, img["weights"], "image + attributes"
                else:
                    wt = w_fb
            else:
                wt = w_fb
            sc, parts = _parts(t, g, wt, emb, show_look)
            order = np.lexsort((-g["first_sale"].values.astype("int64"), -sc))[:max(k, k_keep)]
            top = g.iloc[order[:k]]
            if per_store:                 # rate per selling store x the look-alikes' typical store count
                st = np.maximum(top["stores"].values.astype(float), 1)
                b = _estimate(top["units"].values / st, sc[order[:k]], estimator) * float(np.median(st))
            else:
                b = _estimate(top["units"].values, sc[order[:k]], estimator)
            ana = top["parent"].tolist()
            for j in order:
                detail.append({"analogue": g["parent"].iloc[j], "score": float(sc[j]),
                               "look": float(parts["look"][j]) if "look" in parts and not np.isnan(parts["look"][j]) else None,
                               "matched": ", ".join(f for f, m in parts.items() if f != "look" and m[j] >= 0.5),
                               "filter_level": level})
        c = float(clus.get((t.division, t.ah2, t.gender), np.nan))
        if not np.isnan(a) and not np.isnan(b):
            est, tier = w_model * a + (1 - w_model) * b, "A · same model"
        elif not np.isnan(a):
            est, tier = a, "A · same model"
        elif not np.isnan(b):
            est, tier = b, "B · look-alikes"
        else:
            est, tier = c, "C · cluster"
        rows.append({"parent": t.parent, "tier": tier, "method": method, "filter_level": level, "est_a": a, "est_b": b, "est_c": c,
                     "units_13w": max(0.0, float(est)) if not np.isnan(est) else 0.0,
                     "siblings": 0 if sib is None else len(sib), "analogues": ana, "detail": detail})
    return pd.DataFrame(rows)


def score(pred: pd.DataFrame, actual: pd.DataFrame, col: str = "units_13w") -> dict:
    m = pred.merge(actual[["parent", "units"]], on="parent")
    p, y = m[col].fillna(0).values, m["units"].values
    return {"styles": len(m), "wape": float(np.abs(p - y).sum() / max(y.sum(), 1)), "bias": float(p.sum() / max(y.sum(), 1) - 1),
            "within_2x": float(np.mean((np.maximum(p, 1) / np.maximum(y, 1) <= 2) & (np.maximum(y, 1) / np.maximum(p, 1) <= 2)))}


def country_split(fc: pd.DataFrame, share: pd.DataFrame, sibl: dict, analog: dict) -> pd.DataFrame:
    """Country shares: the average share of the style's siblings and look-alikes."""
    out = []
    sh = share.pivot_table(index="parent", columns="country", values="share", fill_value=0)
    for r in fc.itertuples():
        src = [p for p in (sibl.get(r.parent, []) + list(r.analogues)) if p in sh.index]
        w = sh.loc[src].mean() if src else sh.mean()
        w = w / w.sum() if w.sum() > 0 else w
        out += [{"parent": r.parent, "country": c, "units_13w": r.units_13w * float(v)} for c, v in w.items() if v > 0]
    return pd.DataFrame(out)


def launch_curve(hist: pd.DataFrame, curve: pd.DataFrame) -> pd.DataFrame:
    """Share of 13-week units by week since launch, per division x life cycle, weighted by volume: total units by
    week across the group's launches. (A per-style median or average is swamped by styles that sold one or two
    units, all "in week 1".) Groups with fewer than 50 launches use the division's shape."""
    c = curve.join(hist.set_index("parent")[["division", "plc"]])
    g = c.groupby(["division", "plc"])
    m = g[list(range(WEEKS))].sum()
    small = g.size() < 50
    div = c.groupby("division")[list(range(WEEKS))].sum()
    for key in m.index[small.reindex(m.index).values]:
        m.loc[key] = div.loc[key[0]]
    return m.div(m.sum(axis=1), axis=0)


def p80_multiplier(pred: pd.DataFrame, actual: pd.DataFrame) -> dict:
    """High case per tier: the 80th percentile of actual / forecast in the back-test."""
    m = pred.merge(actual[["parent", "units"]], on="parent")
    m["r"] = (m["units"] + 1) / (m["units_13w"] + 1)
    return m.groupby("tier")["r"].quantile(0.8).clip(lower=1.0).to_dict()


def prepare(launch: pd.DataFrame, attrs0: pd.DataFrame, colour: pd.DataFrame, tags: pd.DataFrame | None = None,
            emb_df: pd.DataFrame | None = None, avail: pd.DataFrame | None = None) -> dict:
    """Inputs -> attributes per style (A), launch history (tot, share, curve; demand grossed up for sell-outs when
    avail = LAUNCH_AVAIL is given) and image fingerprints (emb)."""
    for c in ("units", "wk", "stores"):
        launch[c] = pd.to_numeric(launch[c], errors="coerce").fillna(0)
    cmap = colour_map(attrs0, colour)
    A = attributes(attrs0, colour, cmap, tags)
    emb = ({r.parent: np.asarray(r.embedding, dtype=float) for r in emb_df.itertuples()}
           if emb_df is not None and len(emb_df) else None)
    tot, share, curve = history(launch, A, avail)
    return {"launch": launch, "A": A, "emb": emb, "tot": tot, "share": share, "curve": curve}


def backtest_split(tot: pd.DataFrame, season: str, year: str) -> tuple:
    """A past season as if it were new: its launches (T) and the history fully observed one month before the season's
    10th-percentile first sale (H)."""
    prev = tot[(tot["season"] == season) & (tot["season_year"] == year)]
    cut = prev["first_sale"].quantile(0.1) - pd.Timedelta(days=30)
    H = tot[tot["first_sale"] + pd.Timedelta(days=91) <= cut]
    T = prev[prev["first_sale"] >= cut]
    return H, T, cut


SEASONS = ("SPRG", "SUMR", "FALL", "HOLI")
MIN_BACKTEST = 200                # a season needs this many launches to set its own P80 multiplier


def target_seasons(attrs0: pd.DataFrame, from_year: int = 2027) -> list:
    """Every (season, year) from from_year on that has styles in the master, in calendar order."""
    a = attrs0[attrs0["season"].isin(SEASONS)]
    y = pd.to_numeric(a["season_year"], errors="coerce")
    keys = a.loc[y >= from_year, ["season", "season_year"]].drop_duplicates()
    return sorted(map(tuple, keys.values), key=lambda k: (k[1], SEASONS.index(k[0])))


def classify(A: pd.DataFrame, ever: pd.DataFrame, today: pd.Timestamp) -> pd.Series:
    """carryover = sold 13+ weeks (CORE/YEAR forecast owns it) · partial = started selling less than 13 weeks ago ·
    new_colourway = never sold, its model has · new_model = neither."""
    first = A["parent"].map(pd.to_datetime(ever.set_index("parent")["first_sale"]))
    sold_models = set(ever["parent"].str.split("-").str[0])
    return pd.Series(np.select([first <= today - pd.Timedelta(days=7 * WEEKS), first.notna(), A["model"].isin(sold_models)],
                               ["carryover", "partial", "new_colourway"], "new_model"), index=A.index)


def _backtest(D: dict, season: str, year: str) -> tuple:
    """Last year's same season, from what was known one month before it launched: report rows + P80 multipliers."""
    launch, A, emb, share = D["launch"], D["A"], D["emb"], D["share"]
    H, T, cut = backtest_split(D["tot"], season, year)
    if len(T) < MIN_BACKTEST:
        return pd.DataFrame(), {}
    bt = forecast(A[A["parent"].isin(T["parent"])], H, emb=emb, **D.get("engine", {}))
    mult = p80_multiplier(bt, T)
    rows = [{"level": "style", "groups": len(T), **score(bt, T)}]
    sib_bt = {t.parent: H.loc[(H["model"] == t.model) & (H["parent"] != t.parent), "parent"].tolist()
              for t in A[A["parent"].isin(T["parent"])].itertuples()}
    fcc = country_split(bt, share[share["parent"].isin(H["parent"])], sib_bt, {})
    act = launch[launch["parent"].isin(T["parent"]) & (launch["wk"] < WEEKS)].groupby(["parent", "country"])["units"].sum().reset_index()
    meta = A.set_index("parent")[["division", "gender", "ah2"]]
    for by in (["country"], ["division", "gender"], ["division", "gender", "country"]):
        p = fcc.join(meta, on="parent").groupby(by)["units_13w"].sum()
        y = act.join(meta, on="parent").groupby(by)["units"].sum()
        j = pd.concat([p, y], axis=1, keys=["p", "y"]).fillna(0)
        rows.append({"level": " x ".join(by), "groups": len(j), "styles": len(T),
                     "wape": float(np.abs(j.p - j.y).sum() / j.y.sum()), "bias": float(j.p.sum() / j.y.sum() - 1), "within_2x": np.nan})
    for meth in sorted(bt["method"].unique()):
        sub = bt[bt["method"] == meth]
        rows.append({"level": f"style · {meth}", "groups": len(sub), **score(sub, T)})
    m = bt.merge(T[["parent", "units"]], on="parent")
    return pd.DataFrame(rows).assign(season=f"{season} {year}", cutoff=str(cut.date()),
                                     p80_cover=float(np.mean(m["units"] <= m["units_13w"] * m["tier"].map(mult)))), mult


def _forecast_season(D: dict, names: dict, season: str, year: str, mult: dict) -> dict:
    """Forecast one target season's styles (A already filtered to the season's non-carryover styles)."""
    A, emb, tot, share, curve = D["A"], D["emb"], D["tot"], D["share"], D["curve"]
    tgt = A[(A["season"] == season) & (A["season_year"] == year) & D["is_target"]]
    if tgt.empty:
        return {}
    fc = forecast(tgt, tot, emb=emb, show_look=True, **D.get("engine", {}))
    fc["look_scale"] = look_scale(fc, tgt.set_index("parent"))
    fc["units_13w"] = fc["units_13w"] * fc["look_scale"]
    fc["units_p80"] = fc["units_13w"] * fc["tier"].map(mult).fillna(max(mult.values()) if mult else 1.5)
    ex = D.get("engine", {}).get("exclude") or {}
    sib = {t.parent: tot.loc[(tot["model"] == t.model) & (tot["parent"] != t.parent) & ~tot["parent"].isin(ex.get(t.parent, ())),
                             "parent"].tolist() for t in tgt.itertuples()}
    country = country_split(fc, share, sib, {})
    # launch week: last year's typical first sale for the division, one year on
    prev = tot[(tot["season"] == season) & (tot["season_year"] == str(int(year) - 1))]
    lw = prev.groupby("division")["first_sale"].median() + pd.DateOffset(years=1)
    lw = lw.apply(lambda d: (d - pd.Timedelta(days=d.weekday())).normalize())
    styles = fc.merge(tgt[["parent", "name", "model", "colourway", "division", "ah2", "gender", "sport", "silhouette",
                           "plc", "rrp", "colour_family", "family", "url", "image_source", "history_class"] + IMAGE_TAGS],
                      on="parent", how="left")
    styles["season"] = f"{season} {year}"
    styles["launch_week"] = styles["division"].map(lw).fillna(lw.median() if len(lw) else pd.NaT)
    if styles["launch_week"].isna().all():         # no launches of this season last year: season start
        styles["launch_week"] = pd.Timestamp(f"{year}-{SEASON_START[season]}-01")
    # selling window (TD-11): catalogue intro -> exit where Nike's catalogue has the style, else 13 weeks from the
    # assumed launch week; units_window = the 13-week forecast's share that falls inside it (launch curve)
    styles["launch_source"], styles["window_weeks"] = "last year's typical first sale", WEEKS
    ls = D.get("line_sheet")
    if ls is not None and len(ls):
        cat = styles[["parent"]].merge(ls, on="parent", how="left")
        intro, exit_ = pd.to_datetime(cat["intro_date"]), pd.to_datetime(cat["exit_date"])
        has = intro.notna().values
        monday = (intro - pd.to_timedelta(intro.dt.weekday, unit="D")).dt.normalize()
        styles.loc[has, "launch_week"] = monday[has].values
        styles.loc[has, "launch_source"] = "Nike catalogue intro date"
        weeks = np.ceil(((exit_ - monday).dt.days + 1) / 7).clip(1, WEEKS)
        ok = has & weeks.notna().values
        styles.loc[ok, "window_weeks"] = weeks[ok].astype(int).values
    lc = launch_curve(tot, curve)
    wk, share_in = [], []
    for r in styles.itertuples():
        shp = lc.loc[(r.division, r.plc)] if (r.division, r.plc) in lc.index else lc.mean()
        share_in.append(float(shp.iloc[:int(r.window_weeks)].sum()))
        for w in range(WEEKS):
            wk.append({"parent": r.parent, "wk": w, "week_start": (r.launch_week + pd.Timedelta(weeks=w)).date(),
                       "units_p50": r.units_13w * float(shp[w]), "units_p80": r.units_p80 * float(shp[w]),
                       "in_window": w < int(r.window_weeks)})
    styles["units_window"] = styles["units_13w"] * np.array(share_in)
    styles["units_window_p80"] = styles["units_p80"] * np.array(share_in)
    ana = []
    units = tot.set_index("parent")["units"].to_dict(); first = tot.set_index("parent")["first_sale"].to_dict()
    for r in styles.itertuples():
        src = [(p, "same model", None, "same model", None, None) for p in sib.get(r.parent, [])[:5]] + \
              [(d["analogue"], "look-alike", d["score"], d["matched"], d.get("look"), d.get("filter_level")) for d in r.detail]
        for rank, (p, kind, sc, matched, look, level) in enumerate(src):
            if p in units:
                ana.append({"parent": r.parent, "rank": rank, "kind": kind, "analogue": p, "analogue_name": names.get(p),
                            "analogue_units_13w": float(units[p]), "analogue_first_sale": first[p].date(),
                            "score": sc, "matched": matched, "look": look, "filter_level": level})
    styles["siblings"] = styles["siblings"].astype(int)
    styles["look_similarity"] = styles["detail"].apply(look_of)
    # an image was read but even the closest past launches do not look like it: novel product, low confidence
    low_look = styles["division"].map(LOW_LOOK_BY_DIVISION).fillna(LOW_LOOK)
    styles["confidence"] = np.where(styles["look_similarity"] < low_look, "low · no close look-alike",
                                    np.where(styles["look_similarity"].notna(), "normal", "attributes only"))
    styles = styles.drop(columns="detail")
    styles["analogues"] = styles["analogues"].apply(lambda x: ",".join(list(x)[:5]))
    styles["launch_week"] = pd.to_datetime(styles["launch_week"]).dt.date
    return {"styles": styles, "country": country, "weekly": pd.DataFrame(wk), "analogues": pd.DataFrame(ana)}


SEASON_START = {"SPRG": "01", "SUMR": "04", "FALL": "07", "HOLI": "10"}


def run(launch: pd.DataFrame, attrs0: pd.DataFrame, colour: pd.DataFrame, seasons: list,
        tags: pd.DataFrame | None = None, emb_df: pd.DataFrame | None = None, ever: pd.DataFrame | None = None,
        today: pd.Timestamp | None = None, line_sheet: pd.DataFrame | None = None, avail: pd.DataFrame | None = None,
        **engine) -> dict:
    """Back-test each target season on last year's same season, then forecast its styles from all launch history.
    seasons: [(season, year), ...] (target_seasons()). ever: every style that sold (EVER_SOLD) -> history_class;
    without it, "new" = not in the launch history (v1). tags: product attributes read from images (nl_image_tags)."""
    D = prepare(launch, attrs0, colour, tags, emb_df, avail)
    D["line_sheet"], D["engine"] = line_sheet, engine
    A, tot = D["A"], D["tot"]
    today = pd.Timestamp(today or pd.Timestamp.today()).normalize()
    if ever is not None:
        A["history_class"] = classify(A, ever, today)
        D["is_target"] = A["history_class"] != "carryover"
    else:
        A["history_class"] = None
        D["is_target"] = ~A["parent"].isin(tot["parent"])
    bts, mults = [], {}
    for season in dict.fromkeys(s for s, _ in seasons):
        year = str(int(max(y for s, y in seasons if s == season)) - 1)
        bt, mult = _backtest(D, season, year)
        bts.append(bt)
        if mult:
            mults[season] = mult
    pooled = pd.DataFrame(mults.values()).mean().to_dict() if mults else {}
    names = attrs0.set_index("parent")["name"].to_dict()
    outs = [_forecast_season(D, names, s, y, mults.get(s, pooled)) for s, y in seasons]
    outs = [o for o in outs if o]
    cat = lambda k: pd.concat([o[k] for o in outs], ignore_index=True) if outs else pd.DataFrame()
    wrows = [{"scope": "fallback · all styles", "attribute": f, "kind": "image" if f in IMAGE_TAGS else "master", "weight": v}
             for f, v in MASTER_W.items()]
    for key, cfg in IMAGE_WEIGHTS.items():
        for f, v in cfg["weights"].items():
            wrows.append({"scope": " · ".join(key), "attribute": f, "kind": "image" if f in IMAGE_TAGS else "master", "weight": v,
                          **{f"val_{k}": x for k, x in cfg["validation"].items()}})
    classes = (A[D["is_target"] | (A["history_class"] == "carryover")]
               .assign(season_key=lambda x: x["season"] + " " + x["season_year"])
               .loc[lambda x: x["season_key"].isin([f"{s} {y}" for s, y in seasons])]
               .groupby(["season_key", "division", "history_class"], dropna=False).size().rename("styles").reset_index())
    return {"styles": cat("styles"), "country": cat("country"), "weekly": cat("weekly"), "analogues": cat("analogues"),
            "backtest": pd.concat(bts, ignore_index=True), "mult": mults, "weights": pd.DataFrame(wrows), "classes": classes}

# COMMAND ----------
# MAGIC %md ### Run: launch history -> back-test (last spring) -> forecast the target season -> nl_ tables

# COMMAND ----------
import uuid
from datetime import datetime, timezone
RUN_ID = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
L = spark.sql(LAUNCH).toPandas()
A0 = spark.sql(ATTRS).toPandas()
C = spark.sql(COLOUR).toPandas()
try:
    TG = spark.sql(IMAGE_TAGS_SQL).toPandas()
except Exception as e:                       # no image tags yet: every style uses the attribute fallback
    print("no image tags:", e); TG = None
try:
    EM = spark.sql(EMBEDDINGS_SQL).toPandas()
except Exception as e:
    print("no image embeddings:", e); EM = None
EV = spark.sql(EVER_SOLD).toPandas()
try:
    LS = spark.sql(LINE_SHEET).toPandas()
except Exception as e:                       # no Nike catalogue loaded: launch week + 13 weeks from last year's pattern
    print("no line sheet:", str(e)[:120]); LS = None
try:
    RV = spark.sql(REVIEW).toPandas()
    EXCLUDE = RV.groupby("parent")["analogue"].agg(set).to_dict()
except Exception as e:                       # no buyer review yet
    print("no analogue review:", str(e)[:120]); EXCLUDE = {}
print("buyer-rejected look-alikes:", sum(len(v) for v in EXCLUDE.values()), "on", len(EXCLUDE), "styles")
SEASONS_RUN = target_seasons(A0, TARGET_FROM_YEAR)
print("target seasons:", SEASONS_RUN, "· schema:", FQ)
o = run(L, A0, C, SEASONS_RUN, TG, EM, ever=EV, line_sheet=LS, exclude=EXCLUDE)
print(o["classes"].pivot_table(index=["season_key", "division"], columns="history_class", values="styles", fill_value=0))


def save(pdf, table):
    pdf = pdf.copy()
    for c in pdf.columns:
        if pdf[c].dtype == object:
            pdf[c] = pdf[c].astype(str).replace({"nan": None, "None": None})
    pdf["run_id"] = RUN_ID
    spark.createDataFrame(pdf).write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{FQ}.{table}")
    print(table, len(pdf))


for name, table in (("styles", "nl_forecast"), ("country", "nl_forecast_country"), ("weekly", "nl_forecast_weekly"),
                    ("analogues", "nl_analogues"), ("backtest", "nl_backtest"),
                    ("weights", "nl_weights"), ("classes", "nl_class_counts")):
    save(o[name], table)
