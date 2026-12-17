"""Sell-through tab: for any article, where it is in its life and what to do to reach its sell-through target.

Read only. It reads the plc_* tables built by pipeline/dev/plc_build.py. Sell-through comes from the sell-through pipeline's
own tables (never recomputed here). Nothing on this tab enters the review queue or the SAP file."""
from __future__ import annotations

import html

import altair as alt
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
       "md_max_discount", "md_units", "pace_index", "pace_needed", "md_now", "md_step", "md_new_price_u", "md_lift", "md_extra_units",
       "md_gain_aed", "md_projected_st", "md_best_gain_aed", "md_total_pct"]
COLS = ("country, generic_article, product_title, division, business_category, ah2, season, plc_desc, stage, status, decision, st_source, "
        "launch_date, life_end_date, next_season_intro, as_of_date, next_point, next_point_date, lever_move, lever_expand, lever_markdown, "
        "md_reco, md_basis, "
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
def _store_list(country: str) -> pd.DataFrame:
    df = dbio.run_sql(f"""SELECT store_id, MAX(store_name) store_name, MAX(tier) tier FROM {dbio.FQ}.plc_article_store
                          WHERE country = '{country}' GROUP BY 1 ORDER BY 3, 2""")
    df["tier"] = pd.to_numeric(df["tier"], errors="coerce")
    return df


@st.cache_data(show_spinner="Reading the store's articles…", ttl=600)
def _store_articles(country: str, store_id: str) -> pd.DataFrame:
    sid = store_id.replace("'", "")
    df = dbio.run_sql_full(f"""SELECT generic_article, stock, sold_4wk, rate_wk FROM {dbio.FQ}.plc_article_store
                               WHERE country = '{country}' AND store_id = '{sid}' AND (stock > 0 OR sold_13wk > 0)""")
    for c in ("stock", "sold_4wk", "rate_wk"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


@st.cache_data(show_spinner=False, ttl=3600)
def _curve() -> pd.DataFrame:
    df = dbio.run_sql(f"SELECT division, step, cum_share FROM {dbio.FQ}.plc_reference_curve ORDER BY 1, 2")
    df["step"] = pd.to_numeric(df["step"]); df["cum_share"] = pd.to_numeric(df["cum_share"])
    return df


@st.cache_data(show_spinner=False, ttl=600)
def _weekly(country: str, article: str) -> pd.DataFrame:
    a = article.replace("'", "")
    df = dbio.run_sql(f"""SELECT week_no, units FROM {dbio.FQ}.plc_article_weekly
                          WHERE country = '{country}' AND generic_article = '{a}' ORDER BY 1""")
    df["week_no"] = pd.to_numeric(df["week_no"]); df["units"] = pd.to_numeric(df["units"])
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


def _markdown(r: pd.Series) -> str:
    """What the measured price response says about a markdown for this article."""
    reco = r.get("md_reco")
    if not isinstance(reco, str):
        return ""
    if reco.startswith("Mark down") and pd.notna(r.get("md_total_pct")):
        now = float(r["md_now"]) if pd.notna(r.get("md_now")) else 0.0
        today = f" (it sells at {now:.0f}% off today)" if now >= 1 else ""
        s = (f" A markdown to {int(r['md_total_pct'])}% off the original price{today} pays: about {_n(r['md_extra_units'])} more units at"
             f" AED {_n(r['md_new_price_u'])}, worth about AED {_n(r['md_gain_aed'])} more margin, ending at {_pct(r['md_projected_st'])}.")
        if pd.notna(r["md_projected_st"]) and pd.notna(r["target"]) and float(r["md_projected_st"]) < float(r["target"]):
            s += " It still ends short of the target."
        return s
    if reco == "No markdown pays":
        return (" No markdown depth pays: at the response measured for this kind of article, the discount given on units that would"
                " sell anyway costs more than the extra units earn. What is left is for the factory stores.")
    if reco == "Cannot be judged":
        return " It has no sales to judge a markdown on."
    return ""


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
        if d.startswith("Mark down now") or d.startswith("Too late to move stock"):
            return s + " Fewer than 3 weeks of its life are left, so stock moved now would not sell in time." + _markdown(r)
        levers = [f"{name} {_n(r[col])}" for name, col in (("from the DC", "from_dc_units"), ("from slow stores", "from_store_units"),
                                                          ("to new stores", "expand_units")) if (r[col] or 0) > 0]
        rec = float(r["margin_recoverable_aed"] or 0) if pd.notna(r["margin_recoverable_aed"]) else 0
        if fix > 0:
            s += f" Moving stock can close about {_n(fix)} of that (available: {', '.join(levers)})." if levers else f" Moving stock can close about {_n(fix)} of that."
            if rec > 0:
                s += f" That is worth about AED {_n(rec)} more margin than leaving those units for the outlet."
        if fix < 0.5 * gap:
            s += _markdown(r) or " The rest needs a price or marketing decision."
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


# ---------------------------------------------------------------------------------------------------------------------
# Life of one article: where it is, and its sell curve
# ---------------------------------------------------------------------------------------------------------------------
READ_WEEK, MARKDOWN_WEEK, WIDEN_LEFT, MOVE_LEFT = 3, 4, 6, 3      # decision points of the scorecard (rulebook A-22)


def _day(x) -> str:
    d = pd.to_datetime(x, errors="coerce")
    return "" if pd.isna(d) else f"{d.day} {d.strftime('%b')}"


def _tone(status: str) -> str:
    return "ok" if status in ("Target met", "On pace", "Life over, target met") else ("warm" if status in BEHIND + ["Life over, target missed"] else "dim")


def _share(curve: pd.DataFrame, division: str, frac: float) -> float:
    """Share of a life's sales that normally comes by this fraction (0..1) of the life."""
    d = "ACCESSORIES" if division == "EQUIPMENT" else division
    c = curve[curve["division"] == d]
    if c.empty:
        c = curve[curve["division"] == "ALL"]
    if c.empty:
        return max(0.0, min(frac, 1.0))
    pos = max(0.0, min(frac, 1.0)) * 13
    lo = int(pos)
    cum = dict(zip(c["step"].astype(int), c["cum_share"]))
    a, b = cum.get(lo, lo / 13), cum.get(min(lo + 1, 13), 1.0)
    return float(a + (pos - lo) * (b - a))


def _timeline(r: pd.Series, t: dict) -> str:
    """The life as one bar: its stages, today, and the dated decision points."""
    life, live = r["life_weeks"], r["weeks_live"]
    if r["stage"] not in IN_LIFE + ["Life over"] or pd.isna(life) or pd.isna(live) or float(life) <= 0:
        msg = ("Core and long-life lines have no end date." if r["stage"] == "Core or long life"
               else "Not in full-price stores yet, so its life has not started.")
        return f'<div class="pl-tl-none">{msg}</div>'
    L, w = float(life), float(live)
    over, again = w > L, pd.notna(r.get("next_season_intro"))
    pos = max(0.0, min(w / L, 1.0)) * 100
    cuts = [("Launch", 0, min(READ_WEEK, L)), ("Early", min(READ_WEEK, L), max(L / 3, min(READ_WEEK, L))), ("Mid", max(L / 3, min(READ_WEEK, L)), 2 * L / 3), ("Late", 2 * L / 3, L)]
    full = {"Launch": "Launch", "Early": "Early life", "Mid": "Mid life", "Late": "Late life"}
    segs = ""
    for name, a, b in cuts:
        if b - a <= 0:
            continue
        cls = "now" if (full[name] == r["stage"]) else ("past" if w >= b else "next")
        side_ = ""
        if cls == "now":      # keep the stage name clear of today's marker
            side_ = "justify-content:flex-start;padding-left:10px;" if (w - a) / (b - a) > 0.5 else "justify-content:flex-end;padding-right:10px;"
        segs += (f'<div class="pl-seg {cls}" style="width:{(b - a) / L * 100:.3f}%;{side_}" title="{full[name]}: weeks {a:.0f} to {b:.0f}">'
                 f'<span>{name}</span></div>')
    pin = (f"Life ended {_n(w - L)} weeks ago" if over else f"Today · week {max(int(w) + 1, 1)} of {int(L)}")
    side = "right:0;text-align:right" if pos > 72 else ("left:0" if pos < 12 else f"left:{pos:.2f}%;transform:translateX(-50%)")
    launch = pd.to_datetime(r["launch_date"], errors="coerce")
    def when(week):      # date of a point at this week of the life
        return "" if pd.isna(launch) else _day(launch + pd.Timedelta(days=int(round(week * 7))))
    end_lbl = (f"Next season starts {_day(r['next_season_intro'])}" if again else f"Life ends {when(L)} · then factory stores")
    pts = [(READ_WEEK, "First read", 0), (MARKDOWN_WEEK, "Markdown can be flagged", 1)]
    if not again:
        pts += [(L - WIDEN_LEFT, "Last day to widen placement", 0), (L - MOVE_LEFT, "Last day to move stock", 1)]
    marks, labels = "", ""
    for week, name, row in pts:
        if week <= 0 or week >= L:
            continue
        x = week / L * 100
        done = w >= week
        nxt = (not done) and str(r.get("next_point") or "").lower() == name.lower()
        cls = "done" if done else ("nxt" if nxt else "")
        marks += f'<div class="pl-pt {cls}" style="left:{x:.2f}%"></div>'
        labels += (f'<div class="pl-pl r{row} {cls}" style="left:{x:.2f}%"><b>{name}</b> {when(week)}</div>')
    labels += f'<div class="pl-pl r0 end {"done" if over else ""}"><b>{end_lbl}</b></div>'
    return f"""<div class="pl-tl">
      <div class="pl-pin" style="{side}">{pin}</div>
      <div class="pl-track">{segs}<div class="pl-now" style="left:{pos:.2f}%"></div>{marks}</div>
      <div class="pl-pls">{labels}</div>
    </div>"""


def _curve_frames(r: pd.Series, wk: pd.DataFrame, curve: pd.DataFrame):
    """Three series on the same axis (week of the life, % of what the BU has had to sell): sold so far, the expected
    pace for the target, and where today's pace leads. Returns (expected, sold, heading, hover table, x max, y max)."""
    L, w = float(r["life_weeks"]), float(r["weeks_live"])
    base, target = float(r["delivered"] or 0), float(r["target"])
    st_now = float(r["st_now"]) if pd.notna(r["st_now"]) else None
    div = str(r["division"] or "")
    xs = [i / 2 for i in range(int(L * 2) + 1)]
    exp = pd.DataFrame({"week": xs, "pct": [target * _share(curve, div, x / L) * 100 for x in xs]})
    last = min(w, L + 13)
    pts = [(0.0, 0.0)]
    if base > 0 and st_now is not None:
        cum = 0.0
        for k, u in zip(wk["week_no"], wk["units"]):
            cum += float(u)
            if k <= int(last) and k < last:          # complete weeks only; today's point closes the line
                pts.append((float(k), max(cum, 0) / base * 100))
        pts.append((last, st_now * 100 if w <= last + 1e-9 else max(sum(float(u) for k, u in zip(wk["week_no"], wk["units"]) if k <= last), 0) / base * 100))
    sold = pd.DataFrame(pts, columns=["week", "pct"]) if len(pts) > 1 else pd.DataFrame(columns=["week", "pct"])
    head = pd.DataFrame(columns=["week", "pct"])
    proj = float(r["projected_st"]) if pd.notna(r["projected_st"]) else None
    if st_now is not None and proj is not None and w < L and r["stage"] in IN_LIFE:
        c0 = _share(curve, div, w / L)
        ws = [w] + [x for x in xs if x > w]
        head = pd.DataFrame({"week": ws, "pct": [(st_now + (proj - st_now) * ((_share(curve, div, x / L) - c0) / max(1 - c0, 1e-9))) * 100 for x in ws]})
    xmax = max(L, last)
    grid = sorted(set([float(i) for i in range(int(xmax) + 1)] + ([round(last, 1)] if len(sold) else [])))
    def at(df, x):
        if df.empty or x < df["week"].min() - 1e-9 or x > df["week"].max() + 1e-9:
            return None
        lo = df[df["week"] <= x + 1e-9].iloc[-1]; hi = df[df["week"] >= x - 1e-9].iloc[0]
        return float(lo["pct"]) if hi["week"] == lo["week"] else float(lo["pct"] + (hi["pct"] - lo["pct"]) * (x - lo["week"]) / (hi["week"] - lo["week"]))
    hover = pd.DataFrame({"week": grid})
    hover["Sold"] = [at(sold, x) for x in grid]
    hover["Expected"] = [at(exp, x) if x <= L else target * 100 for x in grid]
    hover["Heading for"] = [at(head, x) for x in grid]
    top = max([target * 100] + list(sold["pct"]) + list(head["pct"]) + [0])
    ymax = float(min(max(10 * (int(top / 10) + 2), 20), 100)) if top <= 90 else float(10 * (int(top / 10) + 1))
    return exp, sold, head, hover, xmax, ymax


def _curve_chart(r: pd.Series, wk: pd.DataFrame, curve: pd.DataFrame, t: dict):
    exp, sold, head, hover, xmax, ymax = _curve_frames(r, wk, curve)
    L, w, target = float(r["life_weeks"]), float(r["weeks_live"]), float(r["target"]) * 100
    step = 1 if xmax <= 16 else (2 if xmax <= 30 else 4)
    x = alt.X("week:Q", title="Week of its life", scale=alt.Scale(domain=[0, xmax], nice=False),
              axis=alt.Axis(values=list(range(0, int(xmax) + 1, step)), format="d", grid=False))
    y = alt.Y("pct:Q", title="Sold, % of what it has had to sell", scale=alt.Scale(domain=[0, ymax], nice=False),
              axis=alt.Axis(tickCount=5, format=".0f"))
    cuts = [("Launch", 0, min(READ_WEEK, L)), ("Early", min(READ_WEEK, L), max(L / 3, min(READ_WEEK, L))), ("Mid", max(L / 3, min(READ_WEEK, L)), 2 * L / 3), ("Late", 2 * L / 3, L)]
    if xmax > L:
        cuts.append(("After its life", L, xmax))
    names = {"Launch": "Launch", "Early": "Early life", "Mid": "Mid life", "Late": "Late life", "After its life": "Life over"}
    bands = pd.DataFrame([{"stage": n, "x0": a, "x1": b, "mid": (a + b) / 2, "top": ymax,
                           "fill": t["accent"] if names[n] == r["stage"] else t["ink"],
                           "op": 0.13 if names[n] == r["stage"] else (0.035 if i % 2 == 0 else 0.0),
                           "ink": t["ink"] if names[n] == r["stage"] else t["dim"]}
                          for i, (n, a, b) in enumerate(cuts) if b > a])
    layers = [
        alt.Chart(bands).mark_rect().encode(x=alt.X("x0:Q", scale=alt.Scale(domain=[0, xmax], nice=False)), x2="x1:Q",
            color=alt.Color("fill:N", scale=None, legend=None), opacity=alt.Opacity("op:Q", scale=None, legend=None), tooltip=alt.value(None)),
        alt.Chart(bands[(bands["x1"] - bands["x0"]) / xmax >= 0.08]).mark_text(baseline="top", dy=6, fontSize=11.5, fontWeight=600).encode(
            x="mid:Q", y=alt.Y("top:Q", scale=alt.Scale(domain=[0, ymax], nice=False)), text="stage:N",
            color=alt.Color("ink:N", scale=None, legend=None), tooltip=alt.value(None)),
        alt.Chart(pd.DataFrame({"pct": [target]})).mark_rule(strokeDash=[6, 4], strokeWidth=1.5, color=t["dim"]).encode(y="pct:Q", tooltip=alt.value(None)),
        alt.Chart(pd.DataFrame({"week": [0.15], "pct": [target], "lbl": [f"Target {target:.0f}%"]})).mark_text(
            align="left", baseline="bottom", dy=-4, fontSize=12, color=t["dim"]).encode(x="week:Q", y="pct:Q", text="lbl:N", tooltip=alt.value(None)),
        alt.Chart(exp).mark_line(strokeWidth=1.5, strokeDash=[2, 3], color=t["dim"]).encode(x=x, y=y, tooltip=alt.value(None)),
    ]
    close = bool(len(head) and len(sold) and w > 0.55 * xmax and abs(float(head["pct"].iloc[-1]) - float(sold["pct"].iloc[-1])) < 0.10 * ymax)
    if len(head):
        layers.append(alt.Chart(head).mark_line(strokeWidth=2, strokeDash=[6, 4], color=t["accent"], opacity=0.75).encode(x="week:Q", y="pct:Q", tooltip=alt.value(None)))
        if not close:
            end = head.iloc[[-1]].assign(lbl=lambda d: [f"Heading for {v:.0f}%" for v in d["pct"]])
            layers.append(alt.Chart(end).mark_text(align="right", baseline="bottom", dx=-4, dy=-6, fontSize=12.5, fontWeight=600, color=t["ink"]).encode(
                x="week:Q", y="pct:Q", text="lbl:N", tooltip=alt.value(None)))
    if len(sold):
        layers.append(alt.Chart(sold).mark_line(strokeWidth=2.5, color=t["accent"], strokeJoin="round", strokeCap="round").encode(x="week:Q", y="pct:Q", tooltip=alt.value(None)))
        tail = (f" · heading for {float(head['pct'].iloc[-1]):.0f}%" if close else "") if w <= xmax + 1e-9 else f" by week {sold['week'].iloc[-1]:.0f}"
        now = sold.iloc[[-1]].assign(lbl=lambda d: [f"{v:.0f}% sold{tail}" for v in d["pct"]])
        layers.append(alt.Chart(now).mark_rule(strokeWidth=1, color=t["ink"], opacity=0.45).encode(x="week:Q", tooltip=alt.value(None)))
        layers.append(alt.Chart(now).mark_point(size=110, filled=True, color=t["accent"], opacity=1, stroke=t["card_solid"], strokeWidth=2).encode(x="week:Q", y="pct:Q", tooltip=alt.value(None)))
        up = float(now["pct"].iloc[0]) < ymax * 0.82
        lft = (min(w, xmax) < xmax * 0.8) and not close
        layers.append(alt.Chart(now).mark_text(align="left" if lft else "right", dx=9 if lft else -9, dy=-12 if up else 16,
                                              fontSize=12.5, fontWeight=700, color=t["ink"]).encode(x="week:Q", y="pct:Q", text="lbl:N", tooltip=alt.value(None)))
    pick = alt.selection_point(nearest=True, on="mouseover", fields=["week"], empty=False, clear="mouseout")
    tip = [alt.Tooltip("week:Q", title="Week", format=".1f"), alt.Tooltip("Sold:Q", format=".0f", title="Sold %"),
           alt.Tooltip("Expected:Q", format=".0f", title="Expected %"), alt.Tooltip("Heading for:Q", format=".0f", title="Heading for %")]
    layers.append(alt.Chart(hover).mark_rule(strokeWidth=1, color=t["ink"]).encode(
        x="week:Q", opacity=alt.condition(pick, alt.value(0.35), alt.value(0)), tooltip=tip).add_params(pick))
    return (alt.layer(*layers).properties(height=310)
            .configure(background="transparent").configure_view(stroke=None)
            .configure_axis(labelColor=t["dim"], titleColor=t["dim"], gridColor=t["grid"], domainColor=t["grid"], tickColor=t["grid"],
                            labelFontSize=12, titleFontSize=12, titleFontWeight="normal", titlePadding=8))


def _figures(r: pd.Series) -> str:
    stake = r["margin_at_stake_aed"]
    return f"""<div class="pl-kv">
      <div><span>Sold so far</span><b>{_pct(r['st_now'])}</b><i>{_n(r['sold'])} of {_n(r['delivered'])} available in this life</i></div>
      <div><span>Expected by now</span><b>{_pct(r['target_to_date'])}</b><i>target {_pct(r['target'])} at the end</i></div>
      <div><span>Heading for</span><b>{_pct(r['projected_st'])}</b><i>at {_n(r['rate_wk'], 1)} units a week</i></div>
      <div><span>Margin at stake</span><b>{'n/a' if pd.isna(stake) else 'AED ' + _n(stake)}</b><i>{_n(r['leftover_units'])} units likely left at the end</i></div>
      <div><span>Left to sell</span><b>{_n(r['store_stock'])}</b><i>in stores, plus {_n(r['dc_stock'])} at the DC</i></div>
      <div><span>Outlet value</span><b>{'n/a' if pd.isna(r['outlet_price_u']) else 'AED ' + _n(r['outlet_price_u'])}</b><i>a unit, against AED {_n(r['price_u'])} at full price</i></div>
    </div>"""


def _levers(r: pd.Series) -> str:
    out = ""
    for name, col in (("Move stock", "lever_move"), ("Wider placement", "lever_expand"), ("Markdown", "lever_markdown")):
        v = r.get(col)
        if not isinstance(v, str):
            continue
        is_open = v.startswith("Open")
        out += f'<span class="pl-chip {"on" if is_open else "off"}" title="{html.escape(v)}">{name}: {"open" if is_open else html.escape(v[0].lower() + v[1:]).split(":")[0]}</span>'
    return f'<div class="pl-chips">{out}</div>' if out else ""


def _header(r: pd.Series, t: dict) -> str:
    tone = _tone(r["status"])
    life, live = r["life_weeks"], r["weeks_live"]
    if r["stage"] in IN_LIFE and pd.notna(life) and pd.notna(live):
        when = (f"next season starts {_day(r['next_season_intro'])}" if pd.notna(r.get("next_season_intro"))
                else f"its {int(life)}-week life ends {_day(r.get('life_end_date'))}")
    elif r["stage"] == "Life over" and pd.notna(life) and pd.notna(live):
        when = f"its {int(life)}-week life ended {_day(r.get('life_end_date'))}"
    else:
        when = "no end date" if r["stage"] == "Core or long life" else "not in full-price stores yet"
    crumbs = " · ".join(html.escape(str(x).title()) for x in (r.get("division"), r.get("business_category"), r.get("ah2")) if isinstance(x, str) and x and x != "NOT MAPPED")
    return f"""<div class="pl-hd">
      <div><div class="pl-name">{html.escape(str(r['product_title'] or r['generic_article']))}</div>
        <div class="pl-sub">{html.escape(r['generic_article'])} · {html.escape(COUNTRY.get(r['country'], r['country']))}{' · ' + crumbs if crumbs else ''}</div></div>
      <div class="pl-right"><div class="pl-status" style="background:{t[tone + '_soft'] if tone != 'dim' else t['soft']};color:{t[tone]}">{html.escape(r['status'])}</div>
        <div class="pl-when"><b>{html.escape(r['stage'])}</b> · {when}</div></div>
    </div>"""


def _decision(r: pd.Series) -> str:
    nxt = _next(r)
    return f"""<div class="pl-dec"><div class="bf-eyebrow">Decision</div><div class="pl-d">{html.escape(r['decision'])}</div>
      <p>{html.escape(_why(r))}</p>{'<p class="pl-nx">' + html.escape(nxt.split(' · not open now')[0]) + '</p>' if nxt else ''}{_levers(r)}</div>"""


def _stores_table(r: pd.Series, store_id: str | None):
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
    if store_id:
        ss = pd.concat([ss[ss["store_id"] == store_id], ss[ss["store_id"] != store_id]])
    st.dataframe(ss[["store_name", "stock", "sold_4wk", "rate_wk", "Suggested"]].rename(columns={
        "store_name": "Store", "stock": "Stock", "sold_4wk": "Sold, 4 weeks", "rate_wk": "Sells a week"}), hide_index=True, width="stretch",
        column_config={"Sells a week": st.column_config.NumberColumn(format="%.1f"), "Stock": st.column_config.NumberColumn(format="%d"),
                       "Sold, 4 weeks": st.column_config.NumberColumn(format="%d")})


def _article(r: pd.Series, t: dict, store_id: str | None = None):
    """Everything about one article in one country: where it is in its life, its sell curve, and the decision."""
    st.markdown(f'<div class="pl-card">{_header(r, t)}{_timeline(r, t)}</div>', unsafe_allow_html=True)
    has_curve = r["stage"] in IN_LIFE + ["Life over"] and pd.notna(r["life_weeks"]) and pd.notna(r["weeks_live"]) and pd.notna(r["target"])
    left, right = st.columns([3, 2], gap="large")
    with left:
        if has_curve:
            st.markdown(f"""<div class="pl-lg"><b>Sell curve</b>
              <span><i class="k solid"></i>Sold so far</span><span><i class="k dash"></i>Heading for, at today's pace</span>
              <span><i class="k dot"></i>Expected pace for the target</span></div>""", unsafe_allow_html=True)
            try:
                wk, curve = _weekly(r["country"], r["generic_article"]), _curve()
                st.altair_chart(_curve_chart(r, wk, curve, t), width="stretch")
                with st.expander("The curve as a table"):
                    hv = _curve_frames(r, wk, curve)[3].rename(columns={"week": "Week", "Sold": "Sold %", "Expected": "Expected %", "Heading for": "Heading for %"})
                    st.dataframe(hv, hide_index=True, width="stretch", column_config={
                        c: st.column_config.NumberColumn(format="%.0f") for c in ("Sold %", "Expected %", "Heading for %")} | {"Week": st.column_config.NumberColumn(format="%.1f")})
            except Exception as e:
                st.info(f"The sell curve is not available for this article ({e}).")
        else:
            st.markdown('<div class="pl-tl-none">There is no sell curve for an article without a dated life.</div>', unsafe_allow_html=True)
    with right:
        st.markdown(_decision(r) + _figures(r), unsafe_allow_html=True)
    with st.expander("Stores holding or selling this article", expanded=bool(store_id)):
        _stores_table(r, store_id)


def _stage_strip(df: pd.DataFrame, t: dict) -> str:
    """Where the articles are in their life: one cell per stage."""
    cells = ""
    notes = {"Launch": "weeks 1–3 · too early to judge", "Early life": "first third", "Mid life": "middle third", "Late life": "last third",
             "Life over": "past its life"}
    for stg in IN_LIFE + ["Life over"]:
        d = df[df["stage"] == stg]
        n, units = len(d), d["store_stock"].sum()
        if stg == "Life over":
            held = int(d["decision"].fillna("").str.startswith("Hold: carries").sum())
            foot = f"{_n(held)} held for next season" if held else "to factory stores"
            bar = ""
        else:
            beh = int(d["status"].isin(BEHIND).sum()); judged = int(d["status"].isin(BEHIND + ["On pace", "Target met"]).sum())
            share = beh / judged * 100 if judged else 0
            foot = f"{share:.0f}% behind" if judged else "no reading yet"
            bar = f'<div class="pl-sb"><div style="width:{share:.0f}%"></div></div>'
        cells += f"""<div class="pl-sc"><div class="l">{stg}</div><div class="v">{_n(n)}</div>
          <div class="s">{_n(units)} units in stores · {notes[stg]}</div>{bar}<div class="f">{foot}</div></div>"""
    return f'<div class="pl-strip">{cells}</div>'


STAGE_PICK = {"In their life": IN_LIFE, "Launch": ["Launch"], "Early life": ["Early life"], "Mid life": ["Mid life"], "Late life": ["Late life"],
              "Life over": ["Life over"], "Core or long life": ["Core or long life"], "Not in stores yet": ["Not in stores yet"], "All": STAGES}


def _css(t: dict) -> str:
    return brief_view._css(t) + f"""<style>
      .bf-figs.pl-4 {{ grid-template-columns:repeat(4, minmax(0, 1fr)); }}
      @media (max-width: 900px) {{ .bf-figs.pl-4 {{ grid-template-columns:repeat(2, minmax(0, 1fr)); }} .pl-strip {{ grid-template-columns:repeat(2, minmax(0, 1fr)) !important; }} }}
      .pl-head {{ font:600 22px/1.3 Georgia, serif; color:{t['ink']}; margin:10px 0 8px; }}
      .pl-h2 {{ font-size:11.5px; letter-spacing:.08em; text-transform:uppercase; font-weight:700; color:{t['dim']}; margin:18px 0 6px; }}
      .pl-strip {{ display:grid; grid-template-columns:repeat(5, minmax(0, 1fr)); gap:8px; }}
      .pl-sc {{ border:1px solid {t['line']}; border-radius:10px; background:{t['card']}; padding:11px 14px; min-width:0; }}
      .pl-sc .l {{ font-size:13px; font-weight:700; color:{t['ink']}; }} .pl-sc .v {{ font-size:24px; font-weight:700; color:{t['ink']}; line-height:1.2; font-variant-numeric:tabular-nums; }}
      .pl-sc .s {{ font-size:12px; color:{t['dim']}; min-height:32px; }} .pl-sc .f {{ font-size:12.5px; color:{t['ink']}; margin-top:4px; }}
      .pl-sb {{ height:6px; border-radius:4px; background:{t['ok_soft']}; margin-top:6px; overflow:hidden; }} .pl-sb div {{ height:100%; background:{t['warm']}; border-radius:4px 0 0 4px; }}
      .pl-card {{ border:1px solid {t['line']}; border-radius:12px; background:{t['card']}; padding:16px 18px 14px; margin:14px 0 10px; }}
      .pl-hd {{ display:flex; justify-content:space-between; gap:14px; align-items:flex-start; flex-wrap:wrap; }}
      .pl-name {{ font:600 22px/1.25 Georgia, serif; color:{t['ink']}; }} .pl-sub {{ font-size:13px; color:{t['dim']}; margin-top:3px; }}
      .pl-right {{ text-align:right; }} .pl-when {{ font-size:13.5px; color:{t['ink']}; margin-top:6px; }}
      .pl-status {{ display:inline-block; font-size:12.5px; font-weight:700; padding:5px 11px; border-radius:999px; white-space:nowrap; }}
      .pl-tl {{ position:relative; margin:30px 0 4px; }} .pl-tl-none {{ color:{t['dim']}; font-size:14px; padding:12px 0 4px; }}
      .pl-pin {{ position:absolute; top:-24px; font-size:12.5px; font-weight:700; color:{t['ink']}; white-space:nowrap; }}
      .pl-track {{ position:relative; display:flex; gap:2px; height:30px; }}
      .pl-seg {{ display:flex; align-items:center; justify-content:center; min-width:0; border-radius:5px; font-size:12px; font-weight:600; }}
      .pl-seg span {{ overflow:hidden; white-space:nowrap; }}
      .pl-seg.past {{ background:{t['soft']}; color:{t['dim']}; border:1px solid {t['line']}; }}
      .pl-seg.next {{ background:transparent; color:{t['dim']}; border:1px dashed {t['line']}; }}
      .pl-seg.now {{ background:{t['acc_soft']}; color:{t['ink']}; border:1.5px solid {t['accent']}; }}
      .pl-now {{ position:absolute; top:-5px; width:3px; height:40px; margin-left:-1.5px; background:{t['ink']}; border-radius:2px; }}
      .pl-pt {{ position:absolute; bottom:-5px; width:9px; height:9px; margin-left:-4.5px; border-radius:50%; background:{t['card_solid']}; border:2px solid {t['dim']}; }}
      .pl-pt.done {{ background:{t['dim']}; }} .pl-pt.nxt {{ border-color:{t['accent']}; background:{t['accent']}; }}
      .pl-pls {{ position:relative; height:46px; margin-top:9px; }}
      .pl-pl {{ position:absolute; transform:translateX(-50%); font-size:12px; color:{t['dim']}; white-space:nowrap; }} .pl-pl b {{ font-weight:600; color:{t['ink']}; }}
      .pl-pl.r1 {{ top:21px; }} .pl-pl.r0 {{ top:0; }} .pl-pl.done, .pl-pl.done b {{ color:{t['dim']}; font-weight:400; }}
      .pl-pl.nxt b {{ color:{t['accent']}; font-weight:700; }} .pl-pl.end {{ right:0; left:auto; transform:none; text-align:right; }}
      .pl-lg {{ display:flex; flex-wrap:wrap; gap:6px 18px; align-items:center; font-size:12.5px; color:{t['dim']}; margin:2px 0 2px; }}
      .pl-lg b {{ font-size:11.5px; letter-spacing:.08em; text-transform:uppercase; color:{t['dim']}; margin-right:4px; }}
      .pl-lg .k {{ display:inline-block; width:22px; height:0; vertical-align:middle; margin-right:6px; border-top:2.5px solid {t['accent']}; }}
      .pl-lg .k.dash {{ border-top:2px dashed {t['accent']}; }} .pl-lg .k.dot {{ border-top:2px dotted {t['dim']}; }}
      .pl-dec {{ border:1px solid {t['line']}; border-radius:10px; background:{t['card']}; padding:12px 14px; }}
      .pl-d {{ font:600 18px/1.3 Georgia, serif; color:{t['accent']}; margin:2px 0 6px; }}
      .pl-dec p {{ color:{t['ink']}; font-size:14px; line-height:1.5; margin:4px 0; }} .pl-dec p.pl-nx {{ color:{t['dim']}; font-size:13px; margin-top:8px; }}
      .pl-chips {{ display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; }}
      .pl-chip {{ font-size:12px; font-weight:600; padding:3px 9px; border-radius:999px; border:1px solid {t['line']}; }}
      .pl-chip.on {{ background:{t['ok_soft']}; color:{t['ok']}; border-color:transparent; }} .pl-chip.off {{ background:{t['soft']}; color:{t['dim']}; }}
      .pl-kv {{ display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:0; margin-top:10px; border:1px solid {t['line']}; border-radius:10px; overflow:hidden; background:{t['card']}; }}
      .pl-kv div {{ padding:10px 14px; border-bottom:1px solid {t['line']}; border-right:1px solid {t['line']}; min-width:0; }}
      .pl-kv div:nth-child(2n) {{ border-right:0; }} .pl-kv div:nth-last-child(-n+2) {{ border-bottom:0; }}
      .pl-kv span {{ display:block; font-size:11px; letter-spacing:.07em; text-transform:uppercase; font-weight:700; color:{t['dim']}; }}
      .pl-kv b {{ display:block; font-size:21px; color:{t['ink']}; font-variant-numeric:tabular-nums; line-height:1.25; }}
      .pl-kv i {{ display:block; font-style:normal; font-size:12px; color:{t['dim']}; }}
    </style>"""


def render(theme: str):
    if theme == "glass":    # role pages: glass tints over Sapphire, the same surfaces as the rest of the workbench
        t = dict(brief_view.TOKENS["dark"], ink="#FFFFFF", dim="rgba(233,239,239,0.78)", line="rgba(255,255,255,0.14)",
                 card="rgba(255,255,255,0.055)", soft="rgba(255,255,255,0.08)", accent="#F4CAA6", acc_soft="rgba(244,202,166,0.10)",
                 warm="#F4CAA6", warm_soft="rgba(177,89,64,0.35)", ok="#FFFFFF", ok_soft="rgba(38,88,242,0.30)",
                 card_solid="#20274C", grid="rgba(255,255,255,0.12)")
    else:
        t = dict(brief_view.TOKENS.get(theme, brief_view.TOKENS["light"]))
        t.update(card_solid=t["card"], grid=t["line"])
    st.markdown(_css(t), unsafe_allow_html=True)
    try:
        sm = _summary()
    except Exception as e:
        st.info(f"The sell-through scorecard is not available yet ({e}).")
        return
    if sm.empty:
        st.info("No sell-through scorecard yet.")
        return

    # ---- filters: one block above everything they drive ----
    codes = [c for c in COUNTRY if c in set(sm["country"])]
    a1, a2, a3, a4, a5 = st.columns([1, 1.6, 1.1, 1.4, 1.4])
    country = a1.selectbox("Country", codes, format_func=lambda c: COUNTRY[c], key="plc_country")
    df = _articles(country)
    try:
        sl = _store_list(country)
    except Exception:
        sl = pd.DataFrame(columns=["store_id", "store_name", "tier"])
    names = dict(zip(sl["store_id"], sl["store_name"]))
    store = a2.selectbox("Store", ["All stores"] + list(sl["store_id"]), key="plc_store",
                         format_func=lambda s: s if s == "All stores" else f"{names.get(s, s)} ({s})")
    store_id = None if store == "All stores" else store
    if store_id:
        sa = _store_articles(country, store_id)
        df = df[df["generic_article"].isin(set(sa["generic_article"]))]
    def opts(col):
        return sorted(x for x in df[col].dropna().unique() if x)
    div = a3.multiselect("Division", opts("division"), key="plc_div", format_func=str.title, placeholder="All")
    if div:
        df = df[df["division"].isin(div)]
    cat = a4.multiselect("Category", opts("business_category"), key="plc_cat", format_func=str.title, placeholder="All")
    if cat:
        df = df[df["business_category"].isin(cat)]
    ah2 = a5.multiselect("AH2", opts("ah2"), key="plc_ah2", format_func=str.title, placeholder="All")
    if ah2:
        df = df[df["ah2"].isin(ah2)]
    b1, b2, b3 = st.columns([1, 1.6, 2.4])
    stage = b1.selectbox("Stage of life", list(STAGE_PICK), key="plc_stage1")
    find = b3.text_input("Article", key="plc_find", placeholder="Article code or part of a name").strip()
    if find:
        key = find.upper()
        df = df[df["product_title"].fillna("").str.upper().str.contains(key, regex=False) | df["generic_article"].str.upper().str.contains(key, regex=False)]
    scope = df                                        # every stage, for the overview
    v = df[df["stage"].isin(STAGE_PICK[stage])]
    dec = b2.selectbox("Decision", ["All"] + sorted(v["decision"].dropna().unique()), key="plc_dec1")
    if dec != "All":
        v = v[v["decision"] == dec]

    if scope.empty:
        st.info("No article matches these filters.")
        if find:      # the article may live in another country
            one = _one(find)
            if len(one):
                st.caption("It is in other countries")
                st.dataframe(pd.DataFrame({"Country": one["country"].map(COUNTRY), "Stage": one["stage"], "Sold %": (one["st_now"].clip(upper=9.99) * 100).round(0),
                                           "Expected %": (one["target_to_date"] * 100).round(0), "Decision": one["decision"]}), hide_index=True, width="stretch")
        return

    # ---- overview: the headline, four figures, and where the articles are in their life ----
    live = scope[scope["stage"].isin(IN_LIFE)]
    beh = live[live["status"].isin(BEHIND)]
    soon = live[(pd.to_datetime(live["next_point_date"], errors="coerce") <= pd.to_datetime(live["as_of_date"], errors="coerce") + pd.Timedelta(days=7))
                & (live["next_point"] != "Next season starts")]
    stake, rec = beh["margin_at_stake_aed"].sum(), beh["margin_recoverable_aed"].sum()
    pays, none = beh[beh["md_step"].notna()], beh[beh["md_reco"] == "No markdown pays"]
    where = names.get(store_id, "") if store_id else COUNTRY[country]
    st.markdown(f"""<div class="pl-head">{_n(len(beh))} of {_n(len(live))} articles in their life are behind the pace for their target{' · ' + html.escape(where) if where else ''}.</div>
      <div class="bf-figs pl-4">
        <div class="bf-fig need"><div class="l">Margin at stake</div><div class="v">AED {_n(stake)}</div><div class="s">if what is left of them ends at the outlet</div></div>
        <div class="bf-fig"><div class="l">Recoverable by moving stock</div><div class="v">AED {_n(rec)}</div><div class="s">{_n(beh['fixable_units'].sum())} units to stores that sell them</div></div>
        <div class="bf-fig"><div class="l">Markdown that pays</div><div class="v">AED {_n(pays['md_gain_aed'].sum())}</div><div class="s">{_n(len(pays))} articles · none pays for {_n(len(none))} others</div></div>
        <div class="bf-fig"><div class="l">Decision due in 7 days</div><div class="v">{_n(len(soon))}</div><div class="s">articles: first reads, last days to move or widen</div></div>
      </div>
      <div class="pl-h2">Where the articles are in their life</div>{_stage_strip(scope, t)}""", unsafe_allow_html=True)
    if store_id:
        st.caption("Figures are for the country, for the articles this store holds or sold in the last 13 weeks.")

    # ---- the list: pick an article to open its life ----
    if v.empty:
        st.info("No articles for this stage and decision.")
        return
    v = v.sort_values(["margin_at_stake_aed", "gap_units", "store_stock"], ascending=False, na_position="last").head(300).reset_index(drop=True)
    wk = [(f"{max(int(a) + 1, 1)} of {int(b)}" if pd.notna(a) and pd.notna(b) and a <= b else ("" if pd.isna(a) or pd.isna(b) else f"+{a - b:.0f}"))
          for a, b in zip(v["weeks_live"], v["life_weeks"])]
    nxt = [("" if not isinstance(p, str) else f"{p} · {_day(d)}") for p, d in zip(v["next_point"], v["next_point_date"])]
    mdc = [(f"{int(s_)}% off" if pd.notna(s_) else ("none pays" if rr == "No markdown pays" else "")) for s_, rr in zip(v["md_total_pct"], v["md_reco"])]
    show = pd.DataFrame({"Article": v["generic_article"], "Name": v["product_title"], "Stage": v["stage"], "Week": wk,
                         "Sold %": (v["st_now"].clip(upper=9.99) * 100).round(0), "Expected %": (v["target_to_date"] * 100).round(0),
                         "Heading for %": (v["projected_st"].clip(upper=9.99) * 100).round(0), "Margin at stake": v["margin_at_stake_aed"].round(0),
                         "Markdown": mdc, "Next decision": nxt, "Decision": v["decision"]})
    st.markdown(f'<div class="pl-h2">Articles · {len(v):,} shown, largest margin at stake first · stock as of {scope["as_of_date"].max()} · select a row to open its life</div>',
                unsafe_allow_html=True)
    ev = st.dataframe(show, hide_index=True, width="stretch", height=330, on_select="rerun", selection_mode="single-row", key="plc_tbl",
                      column_config={"Sold %": st.column_config.NumberColumn(format="%d%%"), "Expected %": st.column_config.NumberColumn(format="%d%%"),
                                     "Heading for %": st.column_config.NumberColumn(format="%d%%"),
                                     "Margin at stake": st.column_config.NumberColumn(format="AED %d"), "Week": st.column_config.TextColumn(width="small"),
                                     "Name": st.column_config.TextColumn(width="medium"), "Decision": st.column_config.TextColumn(width="large")})
    rows = ev.selection.rows if ev and ev.selection else []
    if rows and rows[0] < len(v):
        _article(v.iloc[rows[0]], t, store_id)
    elif len(v) == 1:
        _article(v.iloc[0], t, store_id)
