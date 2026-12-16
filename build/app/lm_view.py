"""Line manager · Store review (LM Review deck, 11 Dec; business answers 13 Dec).

Replaces the Performance page for line managers only (executives keep it). Reads the per-run tables built by engine
step 09b (`lm_store_div`, `lm_store_div_cat`) and this run's APO / markdown / DC / IBT history. Sections:
store summary · capacity over / under (units and options) · stock age against the tier ladder · full vs cut size ·
option plan vs live (show only: plan, live, what APO and markdown remove) · actions (click through to the lines).
"""
from __future__ import annotations

import altair as alt
import pandas as pd
import streamlit as st

import databricks_io as dbio

ss = st.session_state
SAPPHIRE, COBALT, PEACH, COPPER, SILVER, WHITE = "#20274C", "#2658F2", "#F4CAA6", "#B15940", "#E9EFEF", "#FFFFFF"
OVER, UNDER = 110, 85           # capacity status bands, as on the SSS screen (business 13 Dec)
AGE_BANDS = [("units_0_6", "0-6 months"), ("units_6_9", "6-9 months"), ("units_9_18", "9-18 months"),
             ("units_18p", "18+ months"), ("units_core", "Core (exempt)")]
AGE_COLORS = [COBALT, "#7E9BF7", PEACH, COPPER, "#8C93AD"]
TIER_LABEL = {1: "Tier 1", 2: "Tier 2", 3: "Tier 3 (NFS)"}


def _sql(q: str) -> pd.DataFrame:
    return dbio.run_sql_full(q)


@st.cache_data(ttl=3600, show_spinner=False)
def _load(rid: str) -> dict:
    fq = dbio.FQ
    div = _sql(f"SELECT * FROM {fq}.lm_store_div")
    cat = _sql(f"SELECT * FROM {fq}.lm_store_div_cat")
    for df in (div, cat):
        for c in df.columns:
            if c not in ("country", "store_id", "store_name", "grade", "division", "category", "as_of_date"):
                df[c] = pd.to_numeric(df[c], errors="coerce")
        df["store_id"] = df["store_id"].astype(str)
    acts = _sql(f"""
        SELECT 'DC transfer' AS movement, country, CAST(receiver_store AS STRING) AS store_id, CASE WHEN UPPER(division) = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE UPPER(division) END AS division,
               SUM(recommended_qty) AS units, SUM(recommended_qty * COALESCE(unit_price_aed, 0)) AS aed, COUNT(*) AS lines
        FROM {fq}.replen_recommendations_history WHERE run_id = '{rid}' AND recommended_qty >= 1 GROUP BY 1, 2, 3, 4
        UNION ALL
        SELECT 'Store to store (in)', country, CAST(receiver_store AS STRING), CASE WHEN UPPER(division) = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE UPPER(division) END,
               SUM(recommended_qty), SUM(inventory_cost_aed), COUNT(*)
        FROM {fq}.recommendations_history WHERE run_id = '{rid}' GROUP BY 1, 2, 3, 4
        UNION ALL
        SELECT 'APO (pull-out to DC)', country, CAST(store_id AS STRING), division, SUM(apo_qty), SUM(value_at_cost_aed), COUNT(*)
        FROM {fq}.apo_recommendations_history WHERE run_id = '{rid}' GROUP BY 1, 2, 3, 4
        UNION ALL
        SELECT 'Markdown candidates', country, CAST(store_id AS STRING), division, SUM(units), SUM(value_at_cost_aed), COUNT(*)
        FROM {fq}.markdown_candidates_history WHERE run_id = '{rid}' GROUP BY 1, 2, 3, 4""")
    for c in ("units", "aed", "lines"):
        acts[c] = pd.to_numeric(acts[c], errors="coerce").fillna(0)
    try:        # how age is counted in this schema (cfg_business_rules.AGE_BASIS); default = season start / first sale
        ab = _sql(f"SELECT param_value FROM {fq}.cfg_business_rules WHERE param_name = 'AGE_BASIS'")
        basis = str(ab.iloc[0, 0]).strip().upper() if len(ab) else "SEASON_FIRST_SALE"
    except Exception:
        basis = "SEASON_FIRST_SALE"
    return {"div": div, "cat": cat, "acts": acts, "age_basis": basis}


@st.cache_data(ttl=3600, show_spinner=False)
def _lines(rid: str, movement: str, stores: tuple, divisions: tuple) -> pd.DataFrame:
    fq = dbio.FQ
    s_in = ", ".join(f"'{s}'" for s in stores)
    d_in = ", ".join(f"'{d}'" for d in divisions)
    if movement == "DC transfer":
        q = f"""SELECT country, CAST(receiver_store AS STRING) AS store, source AS from_dc, article, parent_article AS style,
                       generic_article_name AS name, size, division, category, recommended_qty AS qty, reason, auto_approve
                FROM {fq}.replen_recommendations_history WHERE run_id = '{rid}' AND recommended_qty >= 1
                  AND CAST(receiver_store AS STRING) IN ({s_in}) AND CASE WHEN UPPER(division) = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE UPPER(division) END IN ({d_in})"""
    elif movement == "Store to store (in)":
        q = f"""SELECT country, CAST(donor_store AS STRING) AS from_store, CAST(receiver_store AS STRING) AS store, article,
                       parent_article AS style, generic_article_name AS name, size, division, business_category AS category,
                       recommended_qty AS qty, movement_note AS note, auto_approve
                FROM {fq}.recommendations_history WHERE run_id = '{rid}'
                  AND CAST(receiver_store AS STRING) IN ({s_in}) AND CASE WHEN UPPER(division) = 'EQUIPMENT' THEN 'ACCESSORIES' ELSE UPPER(division) END IN ({d_in})"""
    elif movement == "APO (pull-out to DC)":
        q = f"""SELECT country, CAST(store_id AS STRING) AS store, article_code AS article, generic_article AS style, product_size AS size,
                       division, season_tag AS season, age_months, ROUND(100 * st_store, 1) AS sell_through_pct, apo_trigger AS trigger,
                       apo_qty AS qty, value_at_cost_aed, to_dc
                FROM {fq}.apo_recommendations_history WHERE run_id = '{rid}'
                  AND CAST(store_id AS STRING) IN ({s_in}) AND division IN ({d_in})"""
    else:
        q = f"""SELECT country, CAST(store_id AS STRING) AS store, generic_article AS style, division, season_tag AS season,
                       age_months, weeks_in_store, units, value_at_cost_aed
                FROM {fq}.markdown_candidates_history WHERE run_id = '{rid}'
                  AND CAST(store_id AS STRING) IN ({s_in}) AND division IN ({d_in})"""
    return _sql(q + " LIMIT 20000")


def _pct(a, b):
    if a is None or b is None or pd.isna(a) or pd.isna(b) or not b:
        return None
    return 100.0 * a / b


def _n(v):
    return 0 if v is None or pd.isna(v) else int(v)


def _status(use):
    if use is None or pd.isna(use):
        return "No capacity"
    return "Over" if use > OVER else "Under" if use < UNDER else "Within"


def _tile(p, label, value, sub=""):
    return (f"<div class='wb-glass' style='flex:1;min-width:150px;padding:14px 16px;'>"
            f"<div style='font-size:12px;color:{p['muted']};text-transform:uppercase;letter-spacing:.05em;'>{label}</div>"
            f"<div class='wb-num' style='font-size:26px;font-weight:700;margin-top:4px;'>{value}</div>"
            f"<div style='font-size:12px;color:{p['muted']};margin-top:2px;'>{sub}</div></div>")


def _h(p, title, sub):
    st.markdown(f"<div style='height:20px'></div><div style='font-size:20px;font-weight:700;'>{title}</div>"
                f"<div style='font-size:13px;color:{p['muted']};margin:2px 0 10px 0;'>{sub}</div>", unsafe_allow_html=True)


def _dark(chart):
    return (chart.configure(background="transparent")
            .configure_axis(labelColor=SILVER, titleColor=SILVER, gridColor="rgba(255,255,255,0.10)",
                            domainColor="rgba(255,255,255,0.25)", tickColor="rgba(255,255,255,0.25)", labelFontSize=12)
            .configure_legend(labelColor=SILVER, titleColor=SILVER).configure_view(stroke=None))


def render(p: dict, rid: str, country: str | None):
    with st.spinner("Loading the store review…"):
        try:
            data = _load(rid)
        except Exception as e:
            st.warning(f"The store review needs this run's line manager tables (engine step 09b). {e}")
            return
    div, cat, acts = data["div"], data["cat"], data["acts"]
    last_grn = data.get("age_basis") == "LAST_GRN"
    age_txt = ("months since the store last received the style (last GRN; business to confirm the basis)" if last_grn
               else "months since the earlier of season start and first sale anywhere in GMG")
    if country:
        div, cat, acts = div[div.country == country], cat[cat.country == country], acts[acts.country == country]

    st.markdown("<div style='font-size:22px;font-weight:700;'>Store review</div>"
                f"<div style='font-size:14px;color:{p['muted']};margin:4px 0 12px 0;'>Capacity, stock age, size runs and today's "
                "actions by store. Every figure follows the filters.</div>", unsafe_allow_html=True)

    # ---------- filters ----------
    f = st.columns([1.1, 2.2, 1.4, 1.6, 1.4])
    tiers = f[0].multiselect("Tier", [1, 2, 3], format_func=lambda t: TIER_LABEL[t], key="lm_tier", placeholder="All tiers")
    sl = div[["store_id", "store_name", "tier"]].drop_duplicates().sort_values(["tier", "store_name"])
    if tiers:
        sl = sl[sl.tier.isin(tiers)]
    stores = f[1].multiselect("Store", sl.store_id.tolist(), key="lm_store", placeholder="All stores",
                              format_func=lambda s: f"{s} · {sl.set_index('store_id').store_name.get(s, '')}")
    divs = f[2].multiselect("Division", sorted(div.division.dropna().unique()), key="lm_div", placeholder="All divisions")
    cats_all = cat if not divs else cat[cat.division.isin(divs)]
    cats = f[3].multiselect("Category", sorted(cats_all.category.dropna().unique()), key="lm_cat", placeholder="All categories")
    ages = f[4].multiselect("Age band", [b for _, b in AGE_BANDS], key="lm_age", placeholder="All ages",
                            help="Applies to the stock-age section")

    def keep(df):
        m = pd.Series(True, index=df.index)
        if tiers: m &= df.tier.isin(tiers)
        if stores: m &= df.store_id.isin(stores)
        if divs: m &= df.division.isin(divs)
        if cats and "category" in df.columns: m &= df.category.isin(cats)
        return df[m]

    # category chosen -> category grain (capacity only where the file has that category); else division grain
    base = keep(cat) if cats else keep(div)
    acts_f = acts[acts.store_id.isin(base.store_id.unique())]
    if divs:
        acts_f = acts_f[acts_f.division.isin(divs)]
    if base.empty:
        st.info("No stores match these filters.")
        return
    base = base.copy()   # a division / category with no capacity figure must not inflate the store's use and fulfilment
    _hu, _ho = base.cap_units.fillna(0) > 0, base.cap_options.fillna(0) > 0
    base["units_vs_cap"] = base.units_on_hand.where(_hu)
    base["options_vs_cap"] = base.options_live_excl_apo.where(_ho)
    base["options_ip_vs_cap"] = base.options_live_ip_excl_apo.where(_ho)
    num = base.select_dtypes("number").columns
    st_ = base.groupby(["country", "store_id", "store_name", "tier", "grade"], as_index=False)[list(num.drop("tier"))].sum(min_count=1)

    # ---------- KPI tiles ----------
    tot = st_.sum(numeric_only=True)
    wk = tot.sold_13w / 13 if tot.sold_13w else 0
    fs_share = _pct(tot.fs_atp, tot.fs_atp + tot.cs_atp)
    tiles = "".join([
        _tile(p, "Stores", f"{len(st_):,}", f"{int(tot.units_on_hand):,} units on hand"),
        _tile(p, "Unit capacity used", f"{_pct(tot.units_vs_cap, tot.cap_units) or 0:.0f}%", f"of {_n(tot.cap_units):,} units"),
        _tile(p, "Options vs plan", f"{_pct(tot.options_vs_cap, tot.cap_options) or 0:.0f}%",
              f"{_n(tot.options_vs_cap):,} live without APO flag · plan {_n(tot.cap_options):,}"),
        _tile(p, "Weeks of cover", f"{tot.units_on_hand / wk:.0f}" if wk else "-", "on last 13 weeks' sales"),
        _tile(p, "Outside the age ladder", f"{_pct(tot.units_outside_ladder, tot.units_non_core) or 0:.0f}%",
              f"{int(tot.units_outside_ladder):,} non-core units "
              + ("last received longer ago than the tier allows" if last_grn else "older than the tier allows")),
        _tile(p, "Full size", f"{fs_share or 0:.0f}%", "of styles with a size curve (on hand)"),
    ])
    st.markdown(f"<div style='display:flex;gap:12px;flex-wrap:wrap;'>{tiles}</div>", unsafe_allow_html=True)

    # ---------- 1 · store summary ----------
    _h(p, "Store summary", "One row per store. Fulfilment = options on hand ÷ capacity options, leaving out styles with an "
       "active APO flag. In process = in transit + lines approved or sent from the app (open STOs not visible yet). "
       f"Status on units: over above {OVER}%, under below {UNDER}%.")
    s = st_.copy()
    s["use"] = [(_pct(a, b)) for a, b in zip(s.units_vs_cap, s.cap_units)]
    s["status"] = s["use"].map(_status)
    s["weeks_cover"] = [(a / (b / 13)) if b else None for a, b in zip(s.units_on_hand, s.sold_13w)]
    s["fulfil"] = [_pct(a, b) for a, b in zip(s.options_vs_cap, s.cap_options)]
    s["fulfil_ip"] = [_pct(a, b) for a, b in zip(s.options_ip_vs_cap, s.cap_options)]
    show = s[["tier", "grade", "store_id", "store_name", "cap_options", "options_live", "cap_units", "units_on_hand",
              "units_in_process", "units_apo_flag", "units_apo_reco", "weeks_cover", "fulfil", "fulfil_ip", "use", "status"]]
    show = show.sort_values(["tier", "use"], ascending=[True, False])
    st.dataframe(show, hide_index=True, width="stretch", height=min(38 * (len(show) + 1), 460), column_config={
        "tier": st.column_config.NumberColumn("Tier", format="%d", width="small"),
        "grade": "Grade", "store_id": "Store", "store_name": "Store name",
        "cap_options": st.column_config.NumberColumn("Capacity (options)", format="%d"),
        "options_live": st.column_config.NumberColumn("Actual (options)", format="%d"),
        "cap_units": st.column_config.NumberColumn("Capacity (units)", format="%d"),
        "units_on_hand": st.column_config.NumberColumn("Actual ATP (units)", format="%d"),
        "units_in_process": st.column_config.NumberColumn("In process qty", format="%d"),
        "units_apo_flag": st.column_config.NumberColumn("Pull-outs: SAP APO flag", format="%d"),
        "units_apo_reco": st.column_config.NumberColumn("Pull-outs: recommended", format="%d"),
        "weeks_cover": st.column_config.NumberColumn("Weeks cover", format="%.0f"),
        "fulfil": st.column_config.NumberColumn("Fulfilment % (excl. APO)", format="%.0f%%"),
        "fulfil_ip": st.column_config.NumberColumn("ATP + in process fulfilment %", format="%.0f%%"),
        "use": st.column_config.ProgressColumn("Unit capacity used", format="%.0f%%", min_value=0, max_value=300),
        "status": "Status"})

    # ---------- 2 · capacity over / under ----------
    _h(p, "Capacity: over and under", "Per store and division (per category when a category is chosen; the capacity file "
       "does not have every category). Units and options. Accessories capacity is shown as the file has it (to verify).")
    c = base.copy()
    c["total_cap"] = c.cap_units
    c["over_under"] = c.units_on_hand - c.cap_units
    c["use"] = [_pct(a, b) for a, b in zip(c.units_on_hand, c.cap_units)]
    c["opt_use"] = [_pct(a, b) for a, b in zip(c.options_live, c.cap_options)]
    c["status"] = c["use"].map(_status)
    cols = ["store_id", "store_name", "tier", "division"] + (["category"] if cats else []) + \
           ["cap_floor", "cap_back", "total_cap", "units_on_hand", "units_in_process", "over_under", "use",
            "cap_options", "options_live", "opt_use", "status"]
    st_f = st.columns([1, 3])
    status_pick = st_f[0].selectbox("Status", ["All", "Over", "Within", "Under", "No capacity"], key="lm_cap_status")
    cv = c[cols] if status_pick == "All" else c[c.status == status_pick][cols]
    st.dataframe(cv.sort_values("over_under", ascending=False), hide_index=True, width="stretch", height=420,
                 column_config={
                     "store_id": "Store", "store_name": "Store name", "tier": st.column_config.NumberColumn("Tier", format="%d"),
                     "division": "Division", "category": "Category",
                     "cap_floor": st.column_config.NumberColumn("Floor cap", format="%d"),
                     "cap_back": st.column_config.NumberColumn("Back-store cap", format="%d"),
                     "total_cap": st.column_config.NumberColumn("Total cap", format="%d"),
                     "units_on_hand": st.column_config.NumberColumn("On hand", format="%d"),
                     "units_in_process": st.column_config.NumberColumn("In process", format="%d"),
                     "over_under": st.column_config.NumberColumn("Over / under", format="%+d"),
                     "use": st.column_config.ProgressColumn("Use (units)", format="%.0f%%", min_value=0, max_value=300),
                     "cap_options": st.column_config.NumberColumn("Option cap", format="%d"),
                     "options_live": st.column_config.NumberColumn("Options live", format="%d"),
                     "opt_use": st.column_config.NumberColumn("Use (options)", format="%.0f%%"),
                     "status": "Status"})

    # ---------- 3 · stock age vs the ladder ----------
    _h(p, "Stock age against the tier ladder", f"Units on hand by age ({age_txt}). "
       "Ladder: Tier 1 holds 0-6 months, Tier 2 0-9, NFS 9-18; 18+ months leaves all stores. "
       "Core (CORE, YEAR) is exempt.")
    ag = base.groupby("tier", as_index=False)[[k for k, _ in AGE_BANDS] + ["units_outside_ladder", "units_non_core"]].sum()
    long = ag.melt(id_vars="tier", value_vars=[k for k, _ in AGE_BANDS], var_name="band", value_name="units")
    long["band"] = long["band"].map(dict(AGE_BANDS))
    if ages:
        long = long[long.band.isin(ages)]
    long["tier_l"] = long["tier"].map(TIER_LABEL)
    order = [b for _, b in AGE_BANDS]
    if not long.empty:
        ch = alt.Chart(long).mark_bar().encode(
            y=alt.Y("tier_l:N", title=None, sort=list(TIER_LABEL.values())),
            x=alt.X("units:Q", stack="normalize", title="Share of units on hand", axis=alt.Axis(format="%")),
            color=alt.Color("band:N", sort=order, scale=alt.Scale(domain=order, range=AGE_COLORS), title=None,
                            legend=alt.Legend(orient="bottom")),
            order=alt.Order("band_order:Q"),
            tooltip=[alt.Tooltip("tier_l:N", title="Tier"), alt.Tooltip("band:N", title="Age"),
                     alt.Tooltip("units:Q", title="Units", format=",")]
        ).transform_calculate(band_order=f"indexof({order}, datum.band)").properties(height=150)
        st.altair_chart(_dark(ch), width="stretch")
    a = base.groupby(["store_id", "store_name", "tier"], as_index=False)[
        [k for k, _ in AGE_BANDS] + ["units_outside_ladder", "units_non_core", "units_on_hand"]].sum()
    for k, _ in AGE_BANDS:
        a[k] = [_pct(x, y) for x, y in zip(a[k], a.units_on_hand)]
    a["outside"] = [_pct(x, y) for x, y in zip(a.units_outside_ladder, a.units_non_core)]
    keep_cols = ["store_id", "store_name", "tier"] + [k for k, b in AGE_BANDS if not ages or b in ages] + ["outside", "units_outside_ladder"]
    st.dataframe(a[keep_cols].sort_values("outside", ascending=False), hide_index=True, width="stretch", height=320,
                 column_config={"store_id": "Store", "store_name": "Store name",
                                "tier": st.column_config.NumberColumn("Tier", format="%d"),
                                **{k: st.column_config.NumberColumn(b, format="%.0f%%") for k, b in AGE_BANDS},
                                "outside": st.column_config.ProgressColumn("Outside the ladder (non-core)", format="%.0f%%",
                                                                           min_value=0, max_value=100),
                                "units_outside_ladder": st.column_config.NumberColumn("Units outside", format="%d")})

    # ---------- 4 · full size vs cut size ----------
    _h(p, "Full size vs cut size", "Styles on hand by category: full size = more key sizes held than the size-curve threshold "
       "(engine definition). Second pair counts in-transit and in-process units too. Styles without a size curve are left out.")
    fsrc = keep(cat)
    fc = fsrc.groupby("category", as_index=False)[["fs_atp", "cs_atp", "fs_atp_ip", "cs_atp_ip"]].sum()
    fc = fc[(fc.fs_atp + fc.cs_atp) > 0]
    fc["fs"] = [_pct(x, x + y) for x, y in zip(fc.fs_atp, fc.cs_atp)]
    fc["cs"] = [_pct(y, x + y) for x, y in zip(fc.fs_atp, fc.cs_atp)]
    fc["fs_ip"] = [_pct(x, x + y) for x, y in zip(fc.fs_atp_ip, fc.cs_atp_ip)]
    fc["cs_ip"] = [_pct(y, x + y) for x, y in zip(fc.fs_atp_ip, fc.cs_atp_ip)]
    tt = fc[["fs_atp", "cs_atp", "fs_atp_ip", "cs_atp_ip"]].sum()
    fc = pd.concat([fc.sort_values("category"), pd.DataFrame([{
        "category": "Grand total", "fs_atp": tt.fs_atp, "cs_atp": tt.cs_atp,
        "fs": _pct(tt.fs_atp, tt.fs_atp + tt.cs_atp), "cs": _pct(tt.cs_atp, tt.fs_atp + tt.cs_atp),
        "fs_ip": _pct(tt.fs_atp_ip, tt.fs_atp_ip + tt.cs_atp_ip), "cs_ip": _pct(tt.cs_atp_ip, tt.fs_atp_ip + tt.cs_atp_ip)}])])
    st.dataframe(fc[["category", "fs_atp", "cs_atp", "fs", "cs", "fs_ip", "cs_ip"]], hide_index=True, width="stretch",
                 height=min(38 * (len(fc) + 1), 560), column_config={
                     "category": "Category", "fs_atp": st.column_config.NumberColumn("Full-size styles", format="%d"),
                     "cs_atp": st.column_config.NumberColumn("Cut-size styles", format="%d"),
                     "fs": st.column_config.NumberColumn("FS % (ATP)", format="%.0f%%"),
                     "cs": st.column_config.NumberColumn("CS % (ATP)", format="%.0f%%"),
                     "fs_ip": st.column_config.NumberColumn("FS % (ATP + in process)", format="%.0f%%"),
                     "cs_ip": st.column_config.NumberColumn("CS % (ATP + in process)", format="%.0f%%")})

    # ---------- 5 · option plan vs live (show only) ----------
    _h(p, "Options: plan vs live", "Plan = option count in the capacity file. Live = styles on hand. APO and markdown show "
       "how many styles today's lists remove; no extra option-cut rule yet.")
    o = base.groupby(["store_id", "store_name", "tier", "division"] + (["category"] if cats else []), as_index=False)[
        ["cap_options", "options_live", "options_apo_reco", "options_markdown"]].sum(min_count=1)
    o["use"] = [_pct(a_, b_) for a_, b_ in zip(o.options_live, o.cap_options)]
    o["after"] = o.options_live - o.options_apo_reco.fillna(0) - o.options_markdown.fillna(0)
    o["use_after"] = [_pct(a_, b_) for a_, b_ in zip(o.after, o.cap_options)]
    o["still_over"] = (o.after - o.cap_options).clip(lower=0)
    st.dataframe(o.sort_values("still_over", ascending=False), hide_index=True, width="stretch", height=380,
                 column_config={"store_id": "Store", "store_name": "Store name", "tier": st.column_config.NumberColumn("Tier", format="%d"),
                                "division": "Division", "category": "Category",
                                "cap_options": st.column_config.NumberColumn("Plan", format="%d"),
                                "options_live": st.column_config.NumberColumn("Live now", format="%d"),
                                "use": st.column_config.NumberColumn("Use now", format="%.0f%%"),
                                "options_apo_reco": st.column_config.NumberColumn("APO", format="%d"),
                                "options_markdown": st.column_config.NumberColumn("Markdown", format="%d"),
                                "after": st.column_config.NumberColumn("Live after", format="%d"),
                                "use_after": st.column_config.NumberColumn("Use after", format="%.0f%%"),
                                "still_over": st.column_config.NumberColumn("Still over plan", format="%d")})

    # ---------- 6 · actions ----------
    _h(p, "Today's actions", "This run's recommendations for the stores and divisions above. Open one to see its lines "
       "(units; AED at retail price for DC transfer, at cost for the others).")
    ag2 = acts_f.groupby("movement", as_index=False)[["lines", "units", "aed"]].sum()
    for mv in ["DC transfer", "Store to store (in)", "APO (pull-out to DC)", "Markdown candidates"]:
        r = ag2[ag2.movement == mv]
        n, u, v = (int(r.lines.iloc[0]), int(r.units.iloc[0]), float(r.aed.iloc[0])) if len(r) else (0, 0, 0.0)
        tag = " · review numbers, not for action" if mv.startswith("APO") else ""   # business 14 Dec
        with st.expander(f"{mv}{tag} · {n:,} lines · {u:,} units · AED {v:,.0f}", expanded=False):
            if n:
                st_ids = tuple(sorted(base.store_id.unique()))
                dv = tuple(sorted(base.division.unique()))
                try:
                    st.dataframe(_lines(rid, mv, st_ids, dv), hide_index=True, width="stretch", height=360)
                except Exception as e:
                    st.warning(f"Could not load the lines: {e}")
