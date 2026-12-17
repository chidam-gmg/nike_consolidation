"""Sell-through tab: for any article, where it is in its life and what to do to reach its sell-through target.

Read only. It reads the plc_* tables built by pipeline/dev/plc_build.py. Sell-through comes from the sell-through pipeline's
own tables (never recomputed here). Nothing on this tab enters the review queue or the SAP file."""
from __future__ import annotations

import html

import pandas as pd
import streamlit as st

import brief_view
import databricks_io as dbio

COUNTRY = {"AE": "UAE", "SA": "KSA", "KW": "Kuwait", "QA": "Qatar", "BH": "Bahrain", "OM": "Oman", "EG": "Egypt"}
IN_LIFE = ["Launch", "Early life", "Mid life", "Late life"]
STAGES = IN_LIFE + ["Life over", "Core or long life", "Not in stores yet"]
BEHIND = ["Behind", "Slightly behind"]
NUM = ["weeks_live", "life_weeks", "weeks_left", "target", "st_now", "target_to_date", "projected_st", "sold", "delivered", "store_stock",
       "fol_stock", "dc_stock", "dc_stock_own", "dc_stock_hub", "rate_wk", "needed_wk", "gap_units", "fixable_units", "from_dc_units",
       "from_store_units", "expand_units", "surplus_units", "short_units", "idle_stores", "short_stores", "fp_stores", "carry_stores",
       "fp_stores_country", "eng_dc_qty", "eng_move_qty", "eng_pullout_qty", "markdown_flag", "stores_with_stock",
       "list_price_u", "price_u", "outlet_price_u", "uplift_u", "leftover_units", "margin_at_stake_aed", "margin_recoverable_aed",
       "md_max_discount", "md_units", "pace_index", "pace_needed"]
COLS = ("country, generic_article, product_title, division, season, plc_desc, stage, status, decision, st_source, launch_date, as_of_date, "
        "next_point, next_point_date, lever_move, lever_expand, lever_markdown, "
        + ", ".join(NUM))


def _n(x, d=0) -> str:
    if x is None or pd.isna(x):
        return "n/a"
    x = float(x)
    if abs(x) >= 1e6:
        return f"{x / 1e6:,.1f}M"
    if abs(x) >= 1e4:
        return f"{x / 1e3:,.0f}K"
    return f"{x:,.{d}f}"


def _pct(x) -> str:
    return "n/a" if x is None or pd.isna(x) else f"{min(float(x), 9.99) * 100:,.0f}%"


@st.cache_data(show_spinner="Reading the sell-through scorecard…", ttl=600)
def _summary() -> pd.DataFrame:
    df = dbio.run_sql(f"""SELECT country, stage, status, decision, COUNT(*) articles, SUM(store_stock) store_stock, SUM(gap_units) gap_units,
                                 SUM(fixable_units) fixable_units, SUM(markdown_flag) markdown_flag, MAX(as_of_date) as_of_date,
                                 SUM(margin_at_stake_aed) margin_at_stake_aed, SUM(margin_recoverable_aed) margin_recoverable_aed
                          FROM {dbio.FQ}.plc_article_decision GROUP BY 1, 2, 3, 4""")
    for c in ("articles", "store_stock", "gap_units", "fixable_units", "markdown_flag", "margin_at_stake_aed", "margin_recoverable_aed"):
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)
    return df


@st.cache_data(show_spinner="Reading the articles…", ttl=600)
def _articles(country: str) -> pd.DataFrame:
    df = dbio.run_sql_full(f"""SELECT {COLS} FROM {dbio.FQ}.plc_article_decision
                               WHERE country = '{country}' AND (store_stock > 0 OR dc_stock_own > 0 OR stage IN ('Launch','Early life','Mid life','Late life'))""")
    for c in NUM:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


@st.cache_data(show_spinner=False, ttl=600)
def _one(article: str) -> pd.DataFrame:
    a = article.replace("'", "").strip().upper()
    df = dbio.run_sql(f"SELECT {COLS} FROM {dbio.FQ}.plc_article_decision WHERE upper(generic_article) = '{a}'")
    for c in NUM:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


@st.cache_data(show_spinner=False, ttl=600)
def _stores(country: str, article: str) -> pd.DataFrame:
    a = article.replace("'", "")
    df = dbio.run_sql(f"""SELECT store_id, store_name, tier, stock, sold_4wk, sold_13wk, rate_wk, st_store, weeks_in_store, surplus, short
                          FROM {dbio.FQ}.plc_article_store WHERE country = '{country}' AND generic_article = '{a}'""")
    for c in ("tier", "stock", "sold_4wk", "sold_13wk", "rate_wk", "st_store", "weeks_in_store", "surplus", "short"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def _next(r: pd.Series) -> str:
    """The next dated decision point of the article's life, and the levers that are shut."""
    if r.get("next_point") is None or pd.isna(r.get("next_point")):
        return ""
    d = pd.to_datetime(r["next_point_date"], errors="coerce")
    when = "" if pd.isna(d) else f", {d.day} {d.strftime('%b')}"
    shut = [name for name, col in (("moving stock", "lever_move"), ("wider placement", "lever_expand"), ("markdown", "lever_markdown"))
            if isinstance(r.get(col), str) and not r[col].startswith("Open")]
    tail = f" · not open now: {', '.join(shut)}" if shut else ""
    return f"Next: {str(r['next_point']).lower()}{when}{tail}"


def _why(r: pd.Series) -> str:
    """Two sentences at most: where it is heading, and what moving stock can do."""
    d, gap, fix = r["decision"], float(r["gap_units"] or 0), float(r["fixable_units"] or 0)
    if r["stage"] in IN_LIFE and r["status"] in BEHIND:
        s = (f"At {_n(r['rate_wk'], 1)} a week it ends at {_pct(r['projected_st'])}, {_n(gap)} units short of the "
             f"{_pct(r['target'])} target.")
        need = r["pace_needed"]
        if pd.notna(need) and float(need) > 1.05:
            s += (" It would have to sell more than 20 times faster to reach it." if float(need) > 20
                  else f" It would have to sell {float(need):,.1f} times faster to reach it.")
        if d.startswith("Mark down now"):
            md = r["md_max_discount"]
            s += " Fewer than 3 weeks of its life are left, so stock moved now would not sell in time."
            if pd.notna(md) and pd.notna(r["outlet_price_u"]) and float(md) > 0:
                s += (f" A markdown of up to {_pct(md)} still earns more than the outlet, where a unit fetches about"
                      f" AED {_n(r['outlet_price_u'])}.")
            return s
        levers = [f"{name} {_n(r[col])}" for name, col in (("from the DC", "from_dc_units"), ("from slow stores", "from_store_units"),
                                                          ("to new stores", "expand_units")) if (r[col] or 0) > 0]
        rec = float(r["margin_recoverable_aed"] or 0) if pd.notna(r["margin_recoverable_aed"]) else 0
        if fix > 0:
            s += f" Moving stock recovers about {_n(fix)} ({', '.join(levers)})." if levers else f" Moving stock recovers about {_n(fix)}."
            if rec > 0:
                s += f" That is worth about AED {_n(rec)} more margin than leaving those units for the outlet."
        if fix < 0.5 * gap:
            md = r["md_max_discount"]
            if pd.notna(md) and pd.notna(r["outlet_price_u"]) and float(md) > 0:
                s += (f" The rest needs a price decision: a markdown of up to {_pct(md)} still earns more than the outlet,"
                      f" where a unit fetches about AED {_n(r['outlet_price_u'])}.")
            else:
                s += " The rest needs a price or marketing decision."
        return s
    if d.startswith("Send to factory stores now"):
        return (f"It sells for about AED {_n(r['price_u'])} a unit in full-price stores and about AED {_n(r['outlet_price_u'])} in the outlet,"
                " so keeping it at full price no longer earns more.")
    if r["stage"] in IN_LIFE and r["status"] in ("On pace", "Target met"):
        return f"At {_n(r['rate_wk'], 1)} a week it ends at {_pct(r['projected_st'])}, against a target of {_pct(r['target'])}."
    if d.startswith("Send remaining") or d.startswith("Send DC stock"):
        return (f"Its life ended {_n(float(r['weeks_live'] or 0) - float(r['life_weeks'] or 0))} weeks ago with {_pct(r['st_now'])} sold. "
                f"{_n(r['store_stock'])} units are still in full-price stores.")
    if d.startswith("Hold: carries"):
        return "Its life has ended, but it is listed again for the next season, so it is held for that instead of going to factory stores."
    if d.startswith("Hold"):
        return "It is in its first 3 weeks, so it is too early to judge."
    if d.startswith("Replenish as a core"):
        return "Core and long-life lines have no end date, so they are kept in stock rather than steered to a target."
    if d.startswith("Allocate"):
        return f"{_n(r['dc_stock'])} units are at the DC and none have reached full-price stores yet."
    if d.startswith("No sell-through"):
        return "There is no usable sell-through reading for this article in this country."
    return ""


def _engine(r: pd.Series) -> str:
    bits = [f"{name} {_n(r[col])} units" for name, col in (("DC top-up", "eng_dc_qty"), ("store-to-store", "eng_move_qty"),
                                                          ("pull-out list", "eng_pullout_qty")) if (r[col] or 0) > 0]
    return " · ".join(bits) if bits else "no lines for this article"


def _card(r: pd.Series, t: dict) -> str:
    life, live = r["life_weeks"], r["weeks_live"]
    if r["stage"] in IN_LIFE + ["Life over"] and pd.notna(life) and pd.notna(live):
        pos = max(0.0, min(float(live) / float(life), 1.0)) * 100
        when = (f"week {max(int(float(live)) + 1, 1)} of {int(life)}" if float(live) <= float(life)
                else f"{_n(float(live) - float(life))} weeks past its {int(life)}-week life")
        bar = f'<div class="pl-bar"><div class="pl-fill" style="width:{pos:.0f}%"></div><div class="pl-t" style="left:{pos:.0f}%"></div></div>'
    else:
        when, bar = "no end date" if r["stage"] == "Core or long life" else "not in full-price stores yet", ""
    tone = "ok" if r["status"] in ("Target met", "On pace", "Life over, target met") else ("warm" if r["status"] in BEHIND + ["Life over, target missed"] else "dim")
    return f"""<div class="pl-card">
      <div class="pl-top"><div class="pl-name">{html.escape(str(r['product_title'] or r['generic_article']))}
          <span>{html.escape(r['generic_article'])} · {html.escape(COUNTRY.get(r['country'], r['country']))}</span></div>
        <div class="pl-status" style="background:{t[tone + '_soft'] if tone != 'dim' else t['soft']};color:{t[tone]}">{html.escape(r['status'])}</div></div>
      <div class="pl-stage"><b>{html.escape(r['stage'])}</b> · {when}</div>{bar}
      <div class="pl-stage">{html.escape(_next(r))}</div>
      <div class="bf-figs pl-3">
        <div class="bf-fig"><div class="l">Sold so far</div><div class="v">{_pct(r['st_now'])}</div><div class="s">{_n(r['sold'])} of {_n(r['delivered'])} available in this life</div></div>
        <div class="bf-fig"><div class="l">Expected by now</div><div class="v">{_pct(r['target_to_date'])}</div><div class="s">target {_pct(r['target'])} at end of life</div></div>
        <div class="bf-fig"><div class="l">Left to sell</div><div class="v">{_n(r['store_stock'])}</div><div class="s">in stores, plus {_n(r['dc_stock'])} at the DC</div></div>
      </div>
      <div class="pl-dec"><div class="bf-eyebrow">Decision</div><div class="pl-d">{html.escape(r['decision'])}</div>
        <p>{html.escape(_why(r))}</p></div>
    </div>"""


def _detail(r: pd.Series):
    """Collapsed: the stores behind the decision."""
    with st.expander("Stores"):
        try:
            ss = _stores(r["country"], r["generic_article"])
        except Exception as e:
            st.info(f"Store detail unavailable: {e}")
            return
        src = {"Life, by BU": "this life for the Nike stores BU: sold ÷ (sold + on hand, with its DC share, + sent to the outlet)",
               "Country table": "the country sell-through table", "Store table": "the store sell-through table"}.get(r["st_source"], "no reading")
        st.caption(f"Engine today: {_engine(r)}. Sell-through: {src}.")
        if ss.empty:
            st.caption("No store holds or sold this article in the last 13 weeks.")
            return
        ss = ss.sort_values(["tier", "stock"], ascending=[True, False])
        ss["Suggested"] = ss.apply(lambda x: ("Factory store" if x["tier"] == 3 else f"Can give {int(x['surplus'])}" if x["surplus"] > 0 else
                                              f"Could sell {int(x['short'])} more" if x["short"] > 0 else "Keep"), axis=1)
        st.dataframe(ss[["store_name", "stock", "rate_wk", "Suggested"]].rename(columns={
            "store_name": "Store", "stock": "Stock", "rate_wk": "Sells a week"}), hide_index=True, width="stretch",
            column_config={"Sells a week": st.column_config.NumberColumn(format="%.1f"), "Stock": st.column_config.NumberColumn(format="%d")})


STAGE_PICK = {"In their life": IN_LIFE, "Life over": ["Life over"], "Core or long life": ["Core or long life"],
              "Not in stores yet": ["Not in stores yet"], "All": STAGES}


def render(theme: str):
    if theme == "glass":    # role pages: glass tints over Sapphire, the same surfaces as the rest of the workbench
        t = dict(brief_view.TOKENS["dark"], ink="#FFFFFF", dim="rgba(233,239,239,0.78)", line="rgba(255,255,255,0.14)",
                 card="rgba(255,255,255,0.055)", soft="rgba(255,255,255,0.08)", accent="#F4CAA6", acc_soft="rgba(244,202,166,0.10)",
                 warm="#F4CAA6", warm_soft="rgba(177,89,64,0.35)", ok="#FFFFFF", ok_soft="rgba(38,88,242,0.30)")
    else:
        t = brief_view.TOKENS.get(theme, brief_view.TOKENS["light"])
    st.markdown(brief_view._css(t) + f"""<style>
      .bf-figs.pl-3 {{ grid-template-columns:repeat(3, minmax(0, 1fr)); }}
      .pl-card {{ border:1px solid {t['line']}; border-radius:12px; background:{t['card']}; padding:16px 18px; margin:8px 0; }}
      .pl-top {{ display:flex; justify-content:space-between; gap:12px; align-items:flex-start; flex-wrap:wrap; }}
      .pl-name {{ font:600 20px/1.25 Georgia, serif; color:{t['ink']}; }} .pl-name span {{ font:500 13px/1 sans-serif; color:{t['dim']}; margin-left:6px; }}
      .pl-status {{ font-size:12.5px; font-weight:700; padding:5px 10px; border-radius:999px; white-space:nowrap; }}
      .pl-stage {{ color:{t['ink']}; font-size:14px; margin:8px 0 6px; }}
      .pl-bar {{ position:relative; height:8px; border-radius:6px; background:{t['soft']}; border:1px solid {t['line']}; margin-bottom:12px; }}
      .pl-fill {{ height:100%; border-radius:6px; background:{t['accent']}; opacity:.35; }}
      .pl-t {{ position:absolute; top:-4px; width:3px; height:16px; background:{t['accent']}; border-radius:2px; }}
      .pl-dec {{ border-top:1px solid {t['line']}; margin-top:12px; padding-top:10px; }}
      .pl-d {{ font:600 18px/1.3 Georgia, serif; color:{t['accent']}; margin:2px 0 4px; }}
      .pl-dec p {{ color:{t['ink']}; font-size:14px; line-height:1.5; margin:4px 0; max-width:900px; }}
      .pl-head {{ font:600 22px/1.3 Georgia, serif; color:{t['ink']}; margin:4px 0 8px; }}
    </style>""", unsafe_allow_html=True)
    try:
        sm = _summary()
    except Exception as e:
        st.info(f"The sell-through scorecard is not available yet ({e}).")
        return
    if sm.empty:
        st.info("No sell-through scorecard yet.")
        return

    c1, c2 = st.columns([1, 3])
    codes = [c for c in COUNTRY if c in set(sm["country"])]
    country = c1.selectbox("Country", codes, format_func=lambda c: COUNTRY[c], key="plc_country")
    find = c2.text_input("Look up an article", key="plc_find", placeholder="Article code or part of a name").strip()
    df = _articles(country)

    # ---- look-up: one article, nothing else ----
    if find:
        one = _one(find)
        if len(one):
            here = one[one["country"] == country]
            r = here.iloc[0] if len(here) else one.sort_values("store_stock", ascending=False).iloc[0]
            st.markdown(_card(r, t), unsafe_allow_html=True)
            _detail(r)
            rest = one[one["country"] != r["country"]]
            if len(rest):
                st.caption("In other countries")
                st.dataframe(pd.DataFrame({"Country": rest["country"].map(COUNTRY), "Stage": rest["stage"], "Sold %": (rest["st_now"].clip(upper=9.99) * 100).round(0),
                                           "Expected %": (rest["target_to_date"] * 100).round(0), "Decision": rest["decision"]}),
                             hide_index=True, width="stretch")
            return
        key = find.upper()
        df = df[df["product_title"].fillna("").str.upper().str.contains(key, regex=False) | df["generic_article"].str.upper().str.contains(key, regex=False)]
        if df.empty:
            st.info("No article matches that in this country.")
            return

    # ---- country view: one headline, three figures, one list ----
    s = sm[sm["country"] == country]
    live = s[s["stage"].isin(IN_LIFE)]
    n_live, n_beh = live["articles"].sum(), live[live["status"].isin(BEHIND)]["articles"].sum()
    gap, fix = live["gap_units"].sum(), live["fixable_units"].sum()
    beh = live[live["status"].isin(BEHIND)]
    stake, rec = beh["margin_at_stake_aed"].sum(), beh["margin_recoverable_aed"].sum()
    over = s[s["stage"] == "Life over"]["store_stock"].sum()
    if not find:
        st.markdown(f"""<div class="pl-head">{_n(n_beh)} of {_n(n_live)} articles in their life are behind the pace for their target.</div>
          <div class="bf-figs pl-3">
            <div class="bf-fig need"><div class="l">Units short at today's pace</div><div class="v">{_n(gap)}</div><div class="s">across the articles behind · AED {stake / 1e6:,.1f}M of margin at stake</div></div>
            <div class="bf-fig"><div class="l">Recoverable by moving stock</div><div class="v">{_n(fix)}</div><div class="s">{(fix / gap * 100 if gap else 0):,.0f}% of the shortfall · AED {rec / 1e6:,.1f}M of margin</div></div>
            <div class="bf-fig"><div class="l">Past its life, still full price</div><div class="v">{_n(over)}</div><div class="s">units to go to factory stores</div></div>
          </div>""", unsafe_allow_html=True)

    f1, f2 = st.columns(2)
    stage = f1.selectbox("Stage of life", list(STAGE_PICK), key="plc_stage1")
    v = df[df["stage"].isin(STAGE_PICK[stage])]
    dec = f2.selectbox("Decision", ["All"] + sorted(v["decision"].dropna().unique()), key="plc_dec1")
    if dec != "All":
        v = v[v["decision"] == dec]
    v = v.sort_values(["gap_units", "store_stock"], ascending=False).head(200).reset_index(drop=True)
    if v.empty:
        st.info("No articles for this choice.")
        return
    show = pd.DataFrame({"Article": v["generic_article"], "Name": v["product_title"], "Stage": v["stage"],
                         "Sold %": (v["st_now"].clip(upper=9.99) * 100).round(0), "Expected %": (v["target_to_date"] * 100).round(0),
                         "Units short": v["gap_units"], "Decision": v["decision"]})
    st.caption(f"Stock as of {s['as_of_date'].max()} · the {len(v):,} articles furthest from target · select a row for the detail")
    ev = st.dataframe(show, hide_index=True, width="stretch", height=320, on_select="rerun", selection_mode="single-row", key="plc_tbl",
                      column_config={"Units short": st.column_config.NumberColumn(format="%d"),
                                     "Sold %": st.column_config.NumberColumn(format="%d%%"),
                                     "Expected %": st.column_config.NumberColumn(format="%d%%")})
    rows = ev.selection.rows if ev and ev.selection else []
    if rows and rows[0] < len(v):
        r = v.iloc[rows[0]]
        st.markdown(_card(r, t), unsafe_allow_html=True)
        _detail(r)
