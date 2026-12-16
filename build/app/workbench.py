"""Stock Movement workbench: role pages on top of the engine (Allocator · Line manager · Executive).

Allocator   Today (First allocation · DC transfer · IBT; select, approve, change qty, reject; send to SAP), Sent to SAP
Manager     Approvals (changes over the tolerance, rejections, added transfers), Rules, Sent to SAP, Impact
Executive   Impact, Sent to SAP
"Engine" in the role picker falls through to the full analyst app (all existing tabs).
Everything is counted the way the business talks about it: SKUs (child articles) and qty.
"""
from __future__ import annotations

import functools
import hashlib
import html
import os
import re
from datetime import datetime, timedelta, timezone
import threading

import altair as alt
import pandas as pd
import streamlit as st
from streamlit.runtime.scriptrunner import add_script_run_ctx, get_script_run_ctx

import databricks_io as dbio
import wb_io as w

ss = st.session_state
ROLES = ["Allocator", "Line manager", "Executive", "Engine"]
@st.cache_data(ttl=300, show_spinner=False)
def _refreshed() -> str:
    """When the engine last finished (run_stats.computed_at), in UAE time. Empty if not available."""
    try:
        iso = dbio.load_atp_info().get("engine_refreshed_at")
        if not iso or pd.isna(iso):
            return ""
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone(timedelta(hours=4))).strftime("%d %b %Y, %H:%M") + " GST"
    except Exception:
        return ""


PAGES = {"Allocator": ["Today", "Return to DC", "Sell-through", "Sent to SAP"],
         "Line manager": ["Review", "Approvals", "Rules", "Sell-through", "Sent to SAP"],   # Review replaces Performance (LM Review, 13 Dec)
         "Executive": ["Impact", "Sell-through", "Sent to SAP"]}   # Sell-through: read-only article life-cycle view (16 Dec)
REASONS = ["Visual merchandising", "Event at the store", "Store has no space", "Stock figure looks wrong",
           "Keep where it is", "Store request", "Other"]
# GMG Brand Book V6 palette (exact). On Sapphire: text White, accent text Soft Peach; Copper fills carry White text;
# Cobalt for graphics and the active highlight. Status bars: ready = Cobalt, needs you = Soft Peach.
SAPPHIRE, COBALT, PEACH, COPPER, SILVER, WHITE = "#20274C", "#2658F2", "#F4CAA6", "#B15940", "#E9EFEF", "#FFFFFF"
GREEN, ORANGE, BLUE, RED, SOFTBLUE = COBALT, PEACH, COBALT, COPPER, "rgba(233,239,239,0.45)"
ENGINE = "Meridian"            # the engine's name in the app
PAGE_SIZE = 20


def _fmt(n) -> str:
    try:
        return f"{int(round(float(n))):,}"
    except Exception:
        return "—"


def _k(n) -> str:
    n = float(n or 0)
    return f"{n / 1e6:.2f}M" if n >= 1e6 else f"{n / 1e3:.1f}K" if n >= 1e4 else _fmt(n)


def _pal(theme: str = "dark") -> dict:
    """Workbench surfaces: glass tints of White over Sapphire."""
    return dict(card="rgba(255,255,255,0.06)", line="rgba(255,255,255,0.14)", text=WHITE, muted="rgba(233,239,239,0.78)",
                soft="rgba(255,255,255,0.08)", sel="rgba(38,88,242,0.18)", row="rgba(255,255,255,0.10)")


def _kid(*parts) -> str:
    return hashlib.md5("|".join(str(x) for x in parts).encode()).hexdigest()[:12]


@st.cache_resource
def _ver_box() -> dict:
    return {"v": 0}


def _ver() -> int:
    """App-wide decision version: a write by any user re-reads decision-dependent data for everyone."""
    return _ver_box()["v"]


def _bump():
    # only loaders keyed on `ver` re-query; run-level loaders (`_v`, unhashed) keep their cache
    _ver_box()["v"] += 1
    ss.wb_dirty = True


def _fver() -> int:
    """Opening-pack version: bumped only by pack approvals, so a transfer decision does not reload the pack totals."""
    return _ver_box().get("fa", 0)


_par = dbio.par    # run cached loaders side by side


_WARMED = set()


def _warm(rid, codes):
    """Once per run per app instance: load every page's data in the background, so the first visit is a cache hit."""
    if rid in _WARMED:
        return
    _WARMED.add(rid)
    ctx, ver, tok = get_script_run_ctx(), _ver(), dbio.viewer_token()
    fc = "AE" if "AE" in codes else (codes[0] if codes else "AE")     # opening packs open on this country

    def go():
        add_script_run_ctx(threading.current_thread(), ctx)
        dbio._tl.token = tok
        try:
            _par((_exec, rid, ver), (_universe_data, ver), (_coverage, rid, ver), (_master, ver), (_gap, ver),
                 (_rules, ver), (_export_data, rid, ver), (_mgr, rid, ver), (_team, rid, ver), (_sent_runs, ver), (_sends, rid, ver),
                 (_not_sent, rid, ver), (_img_cov, ver), (_fa_sum, tuple(codes), ver), (_fa_sum, (fc,), ver),
                 (_fa_rows, fc, "need", "", ver), (_dc_name, fc),
                 (_alloc, tuple(codes), ver), (_fa_hier, tuple(codes), _fver()), (_flow, rid, ver),
                 (_pv, rid, ver), (_fa_rows, fc, "all", "", ver))
        except Exception:
            _WARMED.discard(rid)
    threading.Thread(target=go, daemon=True).start()


def _flash(msg: str):
    ss.wb_flash_msg = msg
    ss.wb_dirty = True


def _live(fn):
    """Queue as a fragment: a stepper, checkbox, page or Explain click reruns only the queue, not the whole page.
    A write or a message (wb_dirty) still redraws the page, so tiles, counts and the flash stay right."""
    @st.fragment
    @functools.wraps(fn)
    def run(*a, **k):
        if ss.pop("wb_dirty", False):
            st.rerun(scope="app")
        return fn(*a, **k)
    return run


# ---------- cached reads: `ver` (decision version) busts after a write; `_v` is unhashed, so run-level data stays cached ----------
@st.cache_data(ttl=300, show_spinner=False)
def _run(_v):          # not keyed on the decision version: a decision never changes which run is the latest
    return w.latest_run()


@st.cache_data(ttl=3600, show_spinner=False)
def _scope(_v):
    return w.store_scope()


@st.cache_data(ttl=3600, show_spinner=False)
def _names(_v):
    return w.store_names()


@st.cache_data(ttl=600, show_spinner=False)
def _totals(rid, _v):
    return w.type_totals(rid)


DEC_COLS = ["status", "decided_qty", "reason", "decided_by", "mgr_decision", "mgr_note"]


@st.cache_data(ttl=900, show_spinner=False)
def _queue_base(rid, mt, _v):
    """Review lines of a run: everything that stays the same all day (article, route, value, hierarchy)."""
    q = w.review_queue(rid, mt)
    q["kid"] = [_kid(mt, k) for k in q["line_key"]]
    return _with_value(q, rid).drop(columns=DEC_COLS)


@st.cache_data(ttl=600, show_spinner=False)
def _decs(rid, ver):
    return w.decisions(rid)


def _queue(rid, mt, ver):
    """Review lines with today's decisions. After a write only the small decisions read repeats (was: the whole queue,
    twice), so an approval comes back in a few seconds. Open lines first, then by value; ties keep one fixed order."""
    d = _decs(rid, ver)
    d = d[d["movement_type"] == mt].drop(columns="movement_type")
    q = _queue_base(rid, mt, 0).merge(d, on="line_key", how="left")
    done = ~(q["status"].isna() | (q["mgr_decision"].fillna("") == "SENT_BACK"))
    return (q.assign(_done=done.astype(int)).sort_values(["_done", "value_aed", "line_key"], ascending=[True, False, True])
            .drop(columns="_done").reset_index(drop=True))


@st.cache_data(ttl=3600, show_spinner=False)
def _pv(rid, _v):
    return w.proposal_value(rid)


@st.cache_data(ttl=3600, show_spinner=False)
def _fresh(_v):
    return w.store_freshness()


def _with_value(df: pd.DataFrame, rid) -> pd.DataFrame:
    """Add each line's 3-week expected sales, top-seller rank at the receiver and zero-seller flag."""
    cols = ["movement_type", "line_key", "exp_aed", "top_rank", "zero_seller", "cost_aed"] + \
        ([] if "division" in df.columns else ["division"])
    return df.merge(_pv(rid, 0)[cols], on=["movement_type", "line_key"], how="left")


@st.cache_data(ttl=600, show_spinner=False)
def _ready(rid, country, ver):
    return w.ready_to_send(rid, country)


@st.cache_data(ttl=3600, show_spinner=False)
def _fa_sum(countries, ver):
    return w.fa_summary(list(countries))


@st.cache_data(ttl=600, show_spinner=False)
def _fa_hier(countries, ver):
    return w.fa_hier_totals(list(countries))


@st.cache_data(ttl=600, show_spinner=False)
def _fa_rows(country, which, search, ver):
    return w.fa_articles(country, which, search)


@st.cache_data(ttl=3600, show_spinner=False)
def _fa_pack(country, parent):
    return w.fa_pack(country, parent)


@st.cache_data(ttl=600, show_spinner=False)
def _mgr(rid, ver):
    q = w.manager_queue(rid)
    q["kid"] = [_kid("M", a, b) for a, b in zip(q["movement_type"], q["line_key"])]
    return _with_value(q, rid)


@st.cache_data(ttl=3600, show_spinner=False)
def _flow(rid, _v):
    return w.flow_totals(rid)


@st.cache_data(ttl=600, show_spinner=False)
def _team(rid, ver):
    return w.team_progress(rid)


@st.cache_data(ttl=300, show_spinner=False)
def _sent_runs(ver):
    return w.sent_runs()


@st.cache_data(ttl=300, show_spinner=False)
def _sends(rid, ver):
    return w.sends(rid)


@st.cache_data(ttl=300, show_spinner=False)
def _sap_upload_run(rid, ver):
    return w.sap_upload(run_id=rid)


@st.cache_data(ttl=300, show_spinner=False)
def _not_sent(rid, ver):
    return w.not_sent(rid)


@st.cache_data(ttl=3600, show_spinner=False)
def _series(_v):
    return w.daily_series(35)


@st.cache_data(ttl=3600, show_spinner=False)
def _dev_runs(ver):
    try:
        return dbio.run_sql(f"SELECT run_id FROM {dbio.FQ}.run_stats_history WHERE triggered_by LIKE 'dev-%'")["run_id"].tolist()
    except Exception:
        return []


@st.cache_data(ttl=3600, show_spinner=False)
def _coverage(rid, _v):
    return w.coverage(rid)


@st.cache_data(ttl=3600, show_spinner=False)
def _master(_v):
    return w.master_funnel()


@st.cache_data(ttl=3600, show_spinner=False)
def _gap(_v):
    return w.coverage_gap()


@st.cache_data(ttl=3600, show_spinner=False)
def _rules(_v):
    return tuple(_par((w.size_rules,), (w.run_settings,), (w.change_log,)))


# ---------- styling ----------
ICON = {
    "box": "M3 7l9-4 9 4v10l-9 4-9-4V7zm0 0l9 4 9-4M12 11v10",
    "store": "M3 9l1.5-5h15L21 9M3 9h18v2a3 3 0 01-6 0 3 3 0 01-6 0 3 3 0 01-6 0V9zm2 4v8h14v-8M10 21v-5h4v5",
    "swap": "M7 4L3 8l4 4M3 8h14M17 12l4 4-4 4M21 16H7",
    "bell": "M6 8a6 6 0 0112 0c0 7 3 8 3 8H3s3-1 3-8M10 20a2 2 0 004 0",
    "search": "M11 4a7 7 0 100 14 7 7 0 000-14zM21 21l-4.3-4.3",
}


def _svg(name, size=22, color=WHITE) -> str:
    return (f"<svg width='{size}' height='{size}' viewBox='0 0 24 24' fill='none' stroke='{color}' stroke-width='1.8' "
            f"stroke-linecap='round' stroke-linejoin='round' aria-hidden='true'><path d='{ICON[name]}'/></svg>")


def _css(p: dict, active_card: str | None = None, active_nav: str | None = None):
    glass = ("background:rgba(255,255,255,0.055); border:1px solid rgba(255,255,255,0.14); border-radius:20px;"
             "backdrop-filter:blur(16px) saturate(140%); -webkit-backdrop-filter:blur(16px) saturate(140%);"
             "box-shadow:inset 0 1px 0 rgba(255,255,255,0.08), 0 10px 28px rgba(5,8,25,0.35);")
    st.markdown(f"""<style>
  @import url('https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,600&display=swap');
  .stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"] {{
      background: radial-gradient(900px 520px at 100% 0%, rgba(177,89,64,0.38), transparent 60%),
                  radial-gradient(700px 480px at 100% 100%, rgba(177,89,64,0.22), transparent 60%),
                  radial-gradient(800px 600px at 0% 40%, rgba(38,88,242,0.10), transparent 60%), {SAPPHIRE} !important; }}
  header[data-testid="stHeader"] {{ background:transparent !important; }}
  [data-testid="stSidebar"] {{ background:{SAPPHIRE} !important; border-right:1px solid rgba(255,255,255,0.10); }}
  [data-testid="stSidebar"] [data-testid="stSidebarUserContent"] {{ padding-top:8px; }}
  .block-container {{ max-width:1600px; padding:1.1rem 1.6rem 2rem 1.6rem !important; }}
  section[data-testid="stSidebar"] {{ width:264px !important; min-width:264px !important; max-width:264px !important; }}
  [data-testid="stButtonGroup"] button[aria-checked="true"], [data-testid="stButtonGroup"] button[aria-pressed="true"] {{
      background:{COPPER} !important; border-color:{COPPER} !important; }}
  [data-testid="stButtonGroup"] button[aria-checked="true"] *, [data-testid="stButtonGroup"] button[aria-pressed="true"] * {{
      color:{WHITE} !important; font-weight:700 !important; }}
  .st-key-wb_rowhdr, .st-key-wb_grphdr {{ padding:0 16px; }}
  .topbar, .st-key-dark_mode {{ display:none !important; }}
  *:focus-visible {{ outline:3px solid {PEACH} !important; outline-offset:2px !important; }}
  [data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] * {{ color:{p['muted']} !important; }}
  .wb-title {{ font-family:'Recoleta','Fraunces',Georgia,serif; font-weight:600; font-size:30px; line-height:1.1; color:{WHITE}; }}
  .wb-eyebrow {{ font-size:12px; font-weight:700; letter-spacing:.14em; text-transform:uppercase; color:{PEACH}; }}
  .wb-h {{ font-size:12px; font-weight:700; letter-spacing:.08em; text-transform:uppercase; color:{p['muted']}; }}
  .wb-chip {{ display:inline-block; font-size:12px; font-weight:600; padding:4px 8px; border-radius:999px; white-space:nowrap; margin:2px 4px 2px 0;
           max-width:100%; overflow:hidden; text-overflow:ellipsis; vertical-align:middle; box-sizing:border-box; }}
  .wb-num {{ font-variant-numeric:tabular-nums; }}
  .wb-glass {{ {glass} }}
  /* sidebar navigation */
  [class*="st-key-wbnav_"] button {{ justify-content:flex-start !important; background:transparent !important; border:1px solid transparent !important;
      border-radius:14px !important; min-height:46px; padding-left:14px !important; }}
  [class*="st-key-wbnav_"] button > div, [class*="st-key-wbnav_"] button [data-testid="stMarkdownContainer"] {{ justify-content:flex-start !important; text-align:left !important; width:100%; }}
  [class*="st-key-wbnav_"] button p {{ font-size:15px !important; font-weight:500 !important; color:{SILVER} !important; }}
  [class*="st-key-wbnav_"] button:hover {{ background:rgba(255,255,255,0.06) !important; }}
  .stButton > button, [data-testid="stPopover"] button, .stDownloadButton > button {{ min-height:40px; }}
  .st-key-wb_actions button, .st-key-wb_actions [data-testid="stPopover"] button, .st-key-wb_send button {{ min-height:44px; }}
  {f'.st-key-wbnav_{active_nav} button, .st-key-wbnav_{active_nav} button:hover {{ background:linear-gradient(135deg, rgba(177,89,64,0.95), {COPPER}) !important; border-color:rgba(244,202,166,0.35) !important; box-shadow:0 6px 18px rgba(177,89,64,0.35); }} .st-key-wbnav_{active_nav} button p {{ color:{WHITE} !important; font-weight:700 !important; }}' if active_nav else ''}
  /* KPI tiles: liquid glass, whole tile clickable */
  [class*="st-key-wbcard_"] {{ {glass} padding:16px 20px 8px 20px; gap:4px; position:relative; transition:border-color .15s, box-shadow .15s; }}
  [class*="st-key-wbcard_"]:hover {{ border-color:rgba(38,88,242,0.75); }}
  {f'.st-key-wbcard_{active_card} {{ border:1.5px solid {COBALT}; box-shadow:0 0 0 1px rgba(38,88,242,0.45), 0 0 34px rgba(38,88,242,0.35), inset 0 1px 0 rgba(255,255,255,0.10); }}' if active_card else ''}
  [class*="st-key-wbcardbtn_"] {{ position:absolute !important; inset:0; z-index:3; margin:0 !important; width:100% !important; }}
  [class*="st-key-wbcardbtn_"] > div, [class*="st-key-wbcardbtn_"] button {{ width:100% !important; height:100% !important; }}
  [class*="st-key-wbcardbtn_"] button, [class*="st-key-wbhitbtn_"] button {{ opacity:0 !important; cursor:pointer; }}
  /* toolbars */
  .st-key-wb_bulk, .st-key-wb_mbulk, .st-key-wb_fbulk, .st-key-wb_actions {{ {glass} border-radius:20px; padding:8px 16px; margin:8px 0; }}
  /* one glass pill per article */
  [class*="st-key-wbrow_"] {{ {glass} border-radius:24px; padding:8px 16px; margin:8px 0; gap:0; }}
  [class*="st-key-wbrow_"]:hover {{ border-color:rgba(244,202,166,0.45); }}
  [class*="st-key-wbrow_"] [data-testid="stMarkdown"], [class*="st-key-wbrow_"] [data-testid="stMarkdownContainer"],
  [class*="st-key-wbrow_"] [data-testid="stMarkdown"] > div {{ margin-bottom:0 !important; }}
  [class*="st-key-wbrow_"] [data-testid="stElementContainer"] {{ height:auto !important; }}
  [class*="st-key-wbrow_"] [data-testid="stMarkdownContainer"] p {{ margin:0 !important; }}
  [class*="st-key-wbhit_"] {{ position:relative; }}
  .wb-tm {{ width:100%; border-collapse:collapse; font-size:13px; }}
  .wb-tm, .wb-tm th, .wb-tm td {{ border-left:none !important; border-right:none !important; border-bottom:none !important; background:transparent !important; }}
  .wb-tm th {{ text-align:left; font-size:11px; letter-spacing:.06em; text-transform:uppercase; color:{PEACH}; padding:8px 8px 6px 0; }}
  .wb-tm td {{ padding:7px 8px 7px 0; border-top:1px solid rgba(255,255,255,0.10); }}
  [class*="st-key-wbhit_drill"] .wb-glass {{ transition:border-color .15s, box-shadow .15s; }}
  [class*="st-key-wbhit_drill"]:hover .wb-glass {{ border-color:rgba(38,88,242,0.85); box-shadow:0 0 28px rgba(38,88,242,0.30); }}
  [class*="st-key-wbhit_drill"] .wb-glass {{ display:flex; flex-direction:column; }}
  .wb-drill-hint {{ font-size:12px; font-weight:600; color:{PEACH}; margin-top:auto; padding-top:8px; }}
  [class*="st-key-wbhitbtn_"] {{ position:absolute !important; inset:0; z-index:2; margin:0 !important; width:100% !important; }}
  [class*="st-key-wbhitbtn_"] > div, [class*="st-key-wbhitbtn_"] button {{ width:100% !important; height:100% !important; }}
  .wb-thumb {{ width:52px; height:52px; border-radius:12px; background:{WHITE}; object-fit:contain; display:block; }}
  .wb-thumb-none {{ width:52px; height:52px; border-radius:12px; display:grid; place-items:center; font-size:12px; font-weight:700;
      color:{SILVER}; background:rgba(255,255,255,0.08); border:1px solid rgba(255,255,255,0.16); }}
  /* qty stepper:  [ 8 | − | + ] */
  [class*="st-key-wbstep_"] {{ background:rgba(255,255,255,0.07); border:1px solid rgba(255,255,255,0.20); border-radius:12px;
      padding:0 4px; gap:0; }}
  [class*="st-key-wbstep_"] [data-testid="stHorizontalBlock"] {{ gap:2px !important; }}
  [class*="st-key-wbstep_"] [data-testid="stMarkdown"], [class*="st-key-wbstep_"] [data-testid="stMarkdownContainer"],
  [class*="st-key-wbstep_"] [data-testid="stElementContainer"] {{ height:38px !important; margin:0 !important; }}
  .wb-qty {{ height:38px; display:grid; place-items:center; font-size:17px; font-weight:700; }}
  [class*="st-key-qd_"] button, [class*="st-key-qi_"] button {{ min-height:38px !important; height:38px; padding:0 !important;
      border:0 !important; border-radius:10px !important; background:transparent !important; }}
  [class*="st-key-qd_"] button:hover, [class*="st-key-qi_"] button:hover {{ background:rgba(255,255,255,0.10) !important; }}
  [class*="st-key-qd_"] button p, [class*="st-key-qi_"] button p {{ font-size:20px !important; font-weight:600 !important; }}
  .st-key-wb_searchbox input {{ border-radius:14px !important; }}
  [data-testid="stDialog"] [role="dialog"] {{ background:rgba(25,31,64,0.97) !important; border:1px solid rgba(244,202,166,0.35) !important;
      border-radius:24px !important; }}
  @media (prefers-reduced-motion: reduce) {{ * {{ transition:none !important; }} }}
</style>""", unsafe_allow_html=True)


def _bar(parts, height=8) -> str:
    """parts: [(share 0..1, color)] -> one stacked bar."""
    segs = "".join(f"<span style='width:{max(0.0, s) * 100:.2f}%;background:{c};'></span>" for s, c in parts)
    return (f"<span style='display:flex;width:100%;height:{height}px;border-radius:4px;overflow:hidden;"
            f"background:rgba(255,255,255,0.12);'>{segs}</span>")


def _chip(text, kind="todo") -> str:
    col = {"todo": ("rgba(177,89,64,0.30)", PEACH, "rgba(244,202,166,0.45)"),
           "ok": ("rgba(38,88,242,0.28)", WHITE, "rgba(38,88,242,0.70)"),
           "info": ("rgba(255,255,255,0.10)", WHITE, "rgba(255,255,255,0.30)"),
           "bad": (COPPER, WHITE, COPPER),
           "muted": ("rgba(255,255,255,0.08)", SILVER, "rgba(255,255,255,0.22)")}[kind]
    return (f"<span class='wb-chip' title='{text}' style='background:{col[0]};color:{col[1]};border:1px solid {col[2]};'>{text}</span>")


def _chips(reason: str) -> str:
    """'High value · Large qty' -> one chip per reason."""
    return " ".join(_chip(x.strip()) for x in str(reason or "Review").split(" · ") if x.strip())


def _h1(text, sub=""):
    """Section headline under the top-bar title (the page title lives in the top bar)."""
    if text:
        st.markdown(f"<div style='font-size:20px;font-weight:700;line-height:1.3;margin:8px 0 4px 0;'>{text}</div>",
                    unsafe_allow_html=True)
    if sub:
        st.caption(sub)


def _store(code, names) -> str:
    c = str(code)
    return f"{c} {names[c].title()}" if c in names else c


def _route(frm, to, names) -> str:
    return (f"<div style='font-size:13px;line-height:1.3;'><span style='opacity:.75;'>{_store(frm, names)}</span><br>"
            f"→ <b>{_store(to, names)}</b></div>")


def _valtag(r) -> str:
    """Top seller at the receiving store / giver sold none (same tags on allocator and manager rows)."""
    t = []
    if pd.notna(r.get("top_rank")):
        t.append(f"<span style='color:{PEACH};font-weight:700;' title='Top {w.TOP_N} style by sales at the receiving store'>Top #{int(r['top_rank'])}</span>")
    if r.get("zero_seller") is True:
        t.append("<span style='opacity:.8;'>giver sold 0</span>")
    return f"<div style='font-size:11px;margin-top:2px;'>{' · '.join(t)}</div>" if t else ""


def _item(name, article, size=None) -> str:
    sz = f" · size <b>{size}</b>" if size is not None else ""
    return (f"<div style='line-height:1.25;'><b style='font-size:14px;'>{str(name).title() if name else article}</b><br>"
            f"<span style='font-size:12px;opacity:.75;'>{article}{sz}</span></div>")


def _note(msg, kind="ok"):
    """Brand message bar: White text on glass, Cobalt (done) or Peach (attention) edge."""
    edge = COBALT if kind == "ok" else PEACH
    st.markdown(f"<div class='wb-glass' role='status' style='padding:12px 16px;border-left:4px solid {edge};font-size:15px;"
                f"margin:8px 0;'>{msg}</div>", unsafe_allow_html=True)


def _howto(kind: str):
    """Who does what, in order, on one line. Shown on the allocator's Today and the line manager's Approvals."""
    steps = {"alloc": [f"{ENGINE} auto-approves routine lines", "You approve, change or reject the lines that need you",
                       "Changes over ±1 qty, rejections and added lines go to your line manager",
                       f"You press Send: everything ready goes to SAP (cut-off {w.CUTOFF})"],
             "mgr": ["Allocators approve the review lines they agree with",
                     "Their changes over ±1 qty, rejections and added lines come to you",
                     f"Approve: their call stands · Keep: {ENGINE}'s qty goes · Send back: returns to them with your note",
                     f"Nothing goes to SAP from this page: the allocator sends by {w.CUTOFF}"]}[kind]
    cells = "".join(
        f"<div style='display:flex;gap:8px;align-items:flex-start;flex:1 1 200px;min-width:0;'>"
        f"<span class='wb-num' style='flex:none;width:22px;height:22px;border-radius:50%;display:grid;place-items:center;font-size:12px;"
        f"font-weight:700;background:rgba(38,88,242,0.45);border:1px solid rgba(38,88,242,0.9);'>{i}</span>"
        f"<span style='font-size:13px;line-height:1.4;color:rgba(233,239,239,0.88);'>{t}</span></div>"
        for i, t in enumerate(steps, 1))
    st.markdown(f"<div class='wb-glass' aria-label='How this works' style='padding:10px 16px;margin:6px 0 2px 0;display:flex;gap:18px;"
                f"flex-wrap:wrap;'>{cells}</div>", unsafe_allow_html=True)


def _flash_box():
    msg = ss.pop("wb_flash_msg", None)
    if msg:
        _note(msg, "attn" if msg.startswith(("Pick", "Add a note")) else "ok")
        try:
            st.toast(re.sub(r"<[^>]+>", "", msg).split(". ")[0] + ".", icon=":material/check_circle:")
        except Exception:
            pass


# ---------- selection helpers (kept in session, not in widget state, so pages and bulk actions stay safe) ----------
def _sel(prefix) -> set:
    return ss.setdefault(f"{prefix}_sel", set())


def _cb_toggle(prefix, kid):
    s = _sel(prefix)
    s.discard(kid) if kid in s else s.add(kid)


def _cb_select(prefix, kids, on=True):
    s = _sel(prefix)
    (s.update if on else s.difference_update)(kids)
    ss[f"{prefix}_sv"] = ss.get(f"{prefix}_sv", 0) + 1


def _cb_clear(prefix):
    ss[f"{prefix}_sel"] = set()
    ss[f"{prefix}_all"] = False
    ss[f"{prefix}_sv"] = ss.get(f"{prefix}_sv", 0) + 1


def _cb_all(prefix):
    ss[f"{prefix}_all"] = True


def _cb_page(prefix, delta, n_pages):
    ss[f"{prefix}_pg"] = min(max(0, ss.get(f"{prefix}_pg", 0) + delta), max(0, n_pages - 1))


def _cb_reset_page(prefix):
    ss[f"{prefix}_pg"] = 0
    _cb_clear(prefix)


def _checkbox(col, prefix, kid, label):
    col.checkbox(label, value=kid in _sel(prefix), key=f"cb_{prefix}_{kid}_{ss.get(prefix + '_sv', 0)}",
                 on_change=_cb_toggle, args=(prefix, kid), label_visibility="collapsed")


def _pager(prefix, n):
    pages = max(1, -(-n // PAGE_SIZE))
    pg = min(ss.get(f"{prefix}_pg", 0), pages - 1)
    return pg, pages


def _pager_row(prefix, n, pg, pages):
    c = st.columns([6, 1, 1], vertical_alignment="center")
    c[0].caption(f"Showing {pg * PAGE_SIZE + 1 if n else 0:,}–{min(n, (pg + 1) * PAGE_SIZE):,} of {n:,}")
    c[1].button("‹ Prev", key=f"{prefix}_prev", on_click=_cb_page, args=(prefix, -1, pages), disabled=pg == 0, width="stretch")
    c[2].button("Next ›", key=f"{prefix}_next", on_click=_cb_page, args=(prefix, 1, pages), disabled=pg >= pages - 1,
                width="stretch")


# ---------- nav: page tabs · country · role on one bar ----------
def _cb_country():
    for px in ("wb_q_DC_TRANSFER", "wb_q_IBT", "wb_fa", "wb_mgr"):
        _cb_reset_page(px)
        ss.pop(f"{px}_focus", None)
        ss[f"{px}_grp_pg"] = 0


# ---------- product filters (allocator): division > category > AH2, sport, gender ----------
def _filters() -> dict:
    return {d: ss.get(f"wb_f_{d}") or [] for d in w.DIMS}


def _apply(df: pd.DataFrame, f: dict | None = None) -> pd.DataFrame:
    """Rows of df matching the product filters (df carries the w.DIMS columns)."""
    f = _filters() if f is None else f
    m = pd.Series(True, index=df.index)
    for d, vals in f.items():
        if vals and d in df.columns:
            m &= df[d].isin(vals)
    return df[m]


def _cb_clear_filters():
    for d in w.DIMS:
        ss[f"wb_f_{d}"] = []
    _cb_country()


_KEEP_UPPER = {"NSW", "ACG", "NBA", "NFL", "DC", "IBT", "FW", "AP", "AC", "EQ"}


def _dim_txt(v) -> str:
    v = str(v)
    return v if len(v) <= 3 else " ".join(x if x in _KEEP_UPPER else x.title() for x in v.split(" "))


def _filter_bar(opts: pd.DataFrame):
    """One multiselect per level. Each one offers the values left by the other selections (plus its own picks)."""
    f = _filters()
    with st.container(key="wb_filters"):
        c = st.columns([1.55, 1.15, 1.5, 1.2, 1.05, 0.7], vertical_alignment="center")
        for col, d in zip(c, w.DIMS):
            rest = _apply(opts, {k: v for k, v in f.items() if k != d})
            vals = sorted(set(rest[d].dropna()) | set(f[d]))
            col.multiselect(w.DIM_LABEL[d], vals, key=f"wb_f_{d}", placeholder=w.DIM_LABEL[d], format_func=_dim_txt,
                            label_visibility="collapsed", on_change=_cb_country)
        c[5].button("Clear", icon=":material/filter_alt_off:", key="wb_f_clear", on_click=_cb_clear_filters,
                    width="stretch", disabled=not any(f.values()))


def _filter_txt() -> str:
    f = _filters()
    return " · ".join(", ".join(_dim_txt(v) for v in vals) for d, vals in f.items() if vals)


NAV = {"Today": ("Inventory optimisation", ":material/inventory_2:", "Article review queue"),
       "Approvals": ("Approvals", ":material/fact_check:", "Changes waiting for you"),
       "Rules": ("Settings", ":material/tune:", "Rules the engine follows"),
       "Return to DC": ("Return to DC", ":material/assignment_return:", "Leftovers no store took · APO file"),
       "Sent to SAP": ("Sent to SAP", ":material/local_shipping:", "Every transfer, traced to its run"),
       "Sell-through": ("Sell-through", ":material/timeline:", "Where each article is in its life, and what to do"),
       "Impact": ("Performance", ":material/monitoring:", "Our universe, today's moves and the opportunity"),
       "Review": ("Store review", ":material/storefront:", "Capacity, stock age, size runs and actions by store")}


def current_role() -> str:
    return ss.get("wb_role", "Allocator")


def _cb_page_nav(role, page):
    ss[f"wb_page_{role}"] = page


def engine_sidebar():
    with st.sidebar:
        st.selectbox("View as", ROLES, key="wb_role")


def _sidebar(role: str) -> str:
    from brand_assets import GMG_LOGO_WHITE_ON_SAPPHIRE
    pages = PAGES[role]
    page = ss.get(f"wb_page_{role}") or pages[0]
    if page not in pages:
        page = pages[0]
    with st.sidebar:
        st.markdown(f"<img src='{GMG_LOGO_WHITE_ON_SAPPHIRE}' alt='GMG' style='width:150px;display:block;margin:2px 0 4px 2px;'>"
                    f"<div class='wb-eyebrow' style='margin:0 0 18px 10px;'>{ENGINE} · Nike</div>", unsafe_allow_html=True)
        for pg in pages:
            label, icon, _ = NAV[pg]
            st.button(label, key=f"wbnav_{pg.replace(' ', '_')}", icon=icon, width="stretch",
                      on_click=_cb_page_nav, args=(role, pg))
        st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
        _export_box()
        st.selectbox("View as", ROLES, key="wb_role")
        _rf = _refreshed()
        if _rf:
            st.caption(f"Data refreshed **{_rf}**")
        st.caption(f"{ENGINE} engine · daily run {'07:15' if os.environ.get('APP_MODE', '').strip().lower() == 'dev' else '10:30'} GST")
    return page


def _export_box():
    """Sidebar entry for the moves list workbook (same file as the validation exports)."""
    st.markdown("<div class='wb-eyebrow' style='margin:0 0 6px 10px;'>Moves list · Excel</div>", unsafe_allow_html=True)
    st.button("Export moves", key="wb_export_go", icon=":material/download:", width="stretch",
              on_click=lambda: ss.update(wb_export_open=True),
              help="Summary, DC transfer, IBT, Return to DC, Skipped and Notes for the latest run, filtered as you choose.")
    st.markdown("<div style='height:16px'></div>", unsafe_allow_html=True)


@st.cache_data(ttl=6 * 3600, max_entries=3, show_spinner=False)
def _export_data(rid, ver):
    import moves_export
    return moves_export.load(rid)


@st.dialog("Export moves list", width="large")
def _export_dialog(run, ver):
    import moves_export as mx
    rid = str(run["run_id"])
    with st.spinner("Loading the run…"):
        data = _export_data(rid, ver)
    opts = mx.options(data)
    st.caption(f"Run {rid} · stock as at {str(run['as_of_date'])[:10]}. Leave a filter empty for all.")
    c = st.columns(2)
    filt = {}
    for i, (f, label) in enumerate(mx.FILTERS.items()):
        fmt = (lambda x: f"{w.CC_NAME.get(x, x)} ({x})") if f == "country" else (lambda x: str(x).title())
        filt[f] = c[i % 2].multiselect(label, opts[f], key=f"wb_exp_{f}", format_func=fmt,
                                       placeholder={"country": "All countries", "category": "All categories"}.get(f, f"All {label.lower()}s"))
    v = mx.apply(data, filt)
    n = {k: (len(v[k]), int(pd.to_numeric(v[k]["qty"], errors="coerce").fillna(0).sum()) if len(v[k]) else 0)
         for k in ("dc", "ibt", "ret")}
    st.markdown(f"**DC transfer** {n['dc'][0]:,} lines · {n['dc'][1]:,} qty &nbsp;·&nbsp; **IBT** {n['ibt'][0]:,} lines · "
                f"{n['ibt'][1]:,} qty &nbsp;·&nbsp; **Return to DC** {n['ret'][0]:,} lines · {n['ret'][1]:,} qty")
    chosen = {f: list(x) for f, x in filt.items() if x}
    st.download_button("Download Excel", data=lambda: mx.write(run, data, chosen), file_name=mx.file_name(run, chosen),
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", icon=":material/download:",
                       type="primary", width="stretch", on_click="ignore", key="wb_exp_dl",
                       disabled=not (n["dc"][0] or n["ibt"][0] or n["ret"][0]))


def _topbar(role, page, user, codes):
    label, _, sub = NAV[page]
    initials = "".join(x[0] for x in str(user).split("@")[0].replace(".", " ").split()[:2]).upper() or "GM"
    c = st.columns([3.4, 3.2, 1.6, 0.45, 0.6], vertical_alignment="center")
    c[0].markdown(f"<div class='wb-title'>{label}</div><div style='font-size:14px;color:rgba(233,239,239,0.78);margin-top:4px;'>"
                  f"{sub} · {role}</div>", unsafe_allow_html=True)
    if page in ("Today",):
        with c[1].container(key="wb_searchbox"):
            st.text_input("Search", key="wb_search", placeholder="Search article, style or SKU…", label_visibility="collapsed",
                          on_change=lambda: [_cb_reset_page(px) for px in ("wb_q_DC_TRANSFER", "wb_q_IBT", "wb_fa")])
    opts = ["All"] + [x for x in ["AE", "SA", "KW", "QA", "BH", "OM", "EG"] if x in codes]
    if page in ("Today", "Approvals"):
        c[2].selectbox("Country", opts, key="wb_cty", label_visibility="collapsed", on_change=_cb_country,
                       format_func=lambda x: "All countries" if x == "All" else w.CC_NAME.get(x, x))
    c[3].markdown(f"<div title='Notifications' style='position:relative;width:44px;height:44px;border-radius:50%;display:grid;place-items:center;"
                  f"background:rgba(255,255,255,0.07);border:1px solid rgba(255,255,255,0.16);'>{_svg('bell', 20)}"
                  f"<span style='position:absolute;top:8px;right:9px;width:9px;height:9px;border-radius:50%;background:{COPPER};'></span></div>",
                  unsafe_allow_html=True)
    c[4].markdown(f"<div title='{user}' style='width:44px;height:44px;border-radius:50%;display:grid;place-items:center;font-weight:700;"
                  f"background:rgba(255,255,255,0.10);border:1px solid rgba(244,202,166,0.45);color:{WHITE};'>{initials}</div>",
                  unsafe_allow_html=True)


def main(dev: bool):
    role = current_role()
    if role == "Engine":
        return
    ss.pop("wb_dirty", None)    # this is a full run: fragments only need a page redraw after their own writes
    page = _sidebar(role)
    _css(_pal(), ss.get("wb_type", "DC_TRANSFER") if page == "Today" else None, page.replace(" ", "_"))
    try:
        scope = _scope(_ver())
        codes = w.country_codes(scope["countries"])
    except Exception:
        codes = []
    user = dbio.current_user()
    _topbar(role, page, user, codes)
    if ss.pop("wb_export_open", False):
        try:
            run = _run(_ver())
            if run:
                _export_dialog(run, _ver())
        except Exception as e:
            st.error(f"Export failed: {e}")
    render(role, "dark", dev, page)
    try:
        _warm(str(_run(_ver())["run_id"]), codes)
    except Exception:
        pass


def render(role: str, theme: str, dev: bool, page: str | None = None):
    p = _pal()
    pages = PAGES[role]
    page = page or ss.get(f"wb_page_{role}") or pages[0]
    country = ss.get("wb_cty", "All")
    country = None if country in (None, "All") else country
    try:
        run = _run(_ver())
    except Exception as e:
        st.warning(f"Could not load the latest run: {e}")
        return
    if not run:
        _note("No completed engine run yet.")
        return
    rid = str(run["run_id"])
    user = dbio.current_user()
    if page == "Today":
        _today(p, run, rid, user, country)
    elif page == "Approvals":
        _approvals(p, rid, user, country)
    elif page == "Rules":
        _rules_page(p, rid)
    elif page == "Sent to SAP":
        _saplog(p, rid)
    elif page == "Return to DC":
        _returns(p, rid, user)
    elif page == "Impact":
        _impact(p, rid, country)
    elif page == "Review":
        import lm_view
        lm_view.render(p, rid, country)
    elif page == "Sell-through":
        import plc_view
        plc_view.render("glass")


# ---------- ALLOCATOR · TODAY ----------
def _open_mask(q):
    return q["status"].isna() | (q["mgr_decision"].fillna("") == "SENT_BACK")


def _run_status(rid, tt_c, qs, country, ready, snt):
    """Where every proposed line of this run stands (DC transfer + IBT, the selected country, all products): five states
    that add up to the total, then what is ready to send, what is sent, and the allocator's next step."""
    ftxt = _filter_txt()
    t = _apply(tt_c[tt_c["movement_type"].isin(["DC_TRANSFER", "IBT"])])[["transfers", "qty"]].sum()
    tot_n, tot_q = int(t["transfers"] or 0), int(t["qty"] or 0)
    q_all = pd.concat([q_ if country is None else q_[q_["country"] == country] for q_ in qs.values()], ignore_index=True)
    q = _apply(q_all)
    om = _open_mask(q)
    mgr = ~om & q["status"].isin(["CHANGED", "REJECTED"]) & q["mgr_decision"].isna()
    drop = ~om & (q["status"] == "REJECTED") & (q["mgr_decision"] == "APPROVED")
    ok = ~om & ~mgr & ~drop
    back = int((q["mgr_decision"].fillna("") == "SENT_BACK").sum())
    nq = lambda m: (int(m.sum()), int(q.loc[m, "proposed_qty"].sum()))
    auto = (tot_n - len(q), tot_q - int(q["proposed_qty"].sum()))
    sn = snt[snt["movement_type"].isin(["DC_TRANSFER", "IBT"])]
    if country is not None and len(sn):
        sn = sn.merge(_pv(rid, 0)[["movement_type", "line_key", "country"]], on=["movement_type", "line_key"], how="left")
        sn = sn[sn["country"] == country]
    sent_n, sent_q = len(sn), int(sn["qty"].sum()) if len(sn) else 0
    rdy_n, rdy_q = int(ready["transfers"]), int(ready["qty"])
    states = [("Auto-approved", auto, COBALT, "Inside the tier size max. Nothing to do: they go with your Send."),
              ("Needs your review", nq(om), PEACH, "Above the tier size max. Approve, change or reject below."
               + (f" {back:,} sent back by the line manager." if back else "")),
              ("With line manager", nq(mgr), COPPER, f"Your changes over ±{w.TOLERANCE_QTY}, and rejections. They decide by {w.MANAGER_BY}."),
              ("Approved", nq(ok), "#7C9BFF", "By you or the line manager. They go with your Send."),
              ("Rejected", nq(drop), "rgba(233,239,239,0.45)", "Rejection approved by the line manager. Not sent.")]
    cards = "".join(
        f"<div style='flex:1 1 150px;min-width:0;padding:2px 14px;border-left:3px solid {c};'>"
        f"<div class='wb-h' style='font-size:11px;'>{lab}</div>"
        f"<div class='wb-num' style='font-size:22px;font-weight:700;line-height:1.25;'>{n:,} <span style='font-size:13px;font-weight:500;"
        f"opacity:.8;'>lines · {qy:,} qty</span></div>"
        f"<div style='font-size:12px;line-height:1.35;color:rgba(233,239,239,0.80);'>{hint}</div></div>"
        for lab, (n, qy), c, hint in states)
    om_all = _open_mask(q_all)          # the next step looks at the whole run, whatever the product filter shows
    n_open = int(om_all.sum())
    n_mgr = int((~om_all & q_all["status"].isin(["CHANGED", "REJECTED"]) & q_all["mgr_decision"].isna()).sum())
    in_f = f" ({int(om.sum()):,} in this filter)" if ftxt else ""
    if n_open:
        nxt = (f"<b>Next:</b> review the {n_open:,} lines that need you{in_f}. Send takes whatever is ready at that moment, so you can send the "
               f"ready lines now and send again after your review.")
    elif n_mgr:
        nxt = (f"<b>Next:</b> your review is done. {n_mgr:,} lines wait for the line manager. Send the ready lines now and "
               f"send again once they decide.")
    elif rdy_n:
        nxt = "<b>Next:</b> your review is done. Press Send."
    else:
        nxt = "<b>Done:</b> nothing is waiting, and everything ready has been sent." if sent_n else "Nothing to send in this run."
    bar = _bar([(n / tot_n if tot_n else 0, c) for _, (n, _q), c, _h in states], height=6)
    all_note = " <span style='opacity:.75;'>(Send takes all products)</span>" if ftxt else ""
    st.markdown(
        f"<div class='wb-glass' aria-label='Run status' style='padding:12px 16px;margin:6px 0 2px 0;'>"
        f"<div style='display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;font-size:13px;margin-bottom:8px;'>"
        f"<span><b style='font-size:14px;'>This run: {tot_n:,} lines · {tot_q:,} qty proposed</b> "
        f"<span style='opacity:.75;'>· DC transfer + IBT · {w.CC_NAME.get(country, country) if country else 'all countries'} · "
        f"{'filtered: ' + ftxt if ftxt else 'all products'}</span></span>"
        f"<span class='wb-num'><b style='color:{PEACH};'>Ready to send now: {rdy_n:,} lines · {rdy_q:,} qty</b> · Sent to SAP: "
        f"{sent_n:,} lines · {sent_q:,} qty{all_note}</span></div>"
        f"<div style='display:flex;gap:6px;flex-wrap:wrap;'>{cards}</div>"
        f"<div style='margin:10px 0 8px 0;'>{bar}</div>"
        f"<div style='font-size:13px;color:rgba(233,239,239,0.92);'>{nxt} Nothing reaches SAP until you press Send "
        f"(cut-off {w.CUTOFF}).</div></div>", unsafe_allow_html=True)


def _today(p, run, rid, user, country):
    ver = _ver()
    with st.spinner("Loading today's run…"):
        scope = _scope(ver)
        codes = w.country_codes(scope["countries"])
        tt, q_dc, q_ibt, fh, ready, _, snt = _par((_totals, rid, ver), (_queue, rid, "DC_TRANSFER", ver), (_queue, rid, "IBT", ver),
                                                  (_fa_hier, tuple(codes), _fver()), (_ready, rid, country, ver), (_names, ver),
                                                  (_sends, rid, ver))
        qs = {"DC_TRANSFER": q_dc, "IBT": q_ibt}
    tt_c = tt[tt["country"].isna()] if country is None else tt[tt["country"] == country]
    fh_c = fh[fh["country"].isna()] if country is None else fh[fh["country"] == country]   # filter options when First allocation is open
    tot = _apply(tt_c).groupby("movement_type")[["transfers", "qty"]].sum().reindex(["DC_TRANSFER", "IBT"]).fillna(0)

    m = {}
    for mt, q in qs.items():
        q = _apply(q if country is None else q[q["country"] == country])
        o = q[_open_mask(q)]
        wait = q[q["status"].isin(["CHANGED", "REJECTED"]) & q["mgr_decision"].isna()]
        m[mt] = dict(need_n=len(o), need_qty=int(o["proposed_qty"].sum()), wait_n=len(wait),
                     wait_qty=int(wait["proposed_qty"].sum()))
    by = scope["by_country"]
    n_stores = int(by["in_run"].sum()) if country is None else \
        int(by.loc[by["country"].map(lambda c: w.country_codes([c])[0]) == country, "in_run"].sum())
    where = w.CC_NAME.get(country, country) if country else f"{len(codes)} {'country' if len(codes) == 1 else 'countries'}"

    sel = ss.setdefault("wb_type", "DC_TRANSFER")
    cards = {
        "DC_TRANSFER": dict(n="1", label="DC transfer", route="DC → Store", lines=tot.loc["DC_TRANSFER", "transfers"],
                            qty=tot.loc["DC_TRANSFER", "qty"]),
        "IBT": dict(n="2", label="IBT", route="Store → Store", lines=tot.loc["IBT", "transfers"], qty=tot.loc["IBT", "qty"]),
    }
    for mt in ["DC_TRANSFER", "IBT"]:
        n_all, q_all = float(cards[mt]["lines"] or 0), float(cards[mt]["qty"] or 0)
        rn, rq = n_all - m[mt]["need_n"] - m[mt]["wait_n"], q_all - m[mt]["need_qty"] - m[mt]["wait_qty"]
        cards[mt].update(ready=rn / n_all if n_all else 0, ready_txt=f"{_fmt(rn)} lines · {_fmt(rq)} qty",
                         need_txt=f"{_fmt(m[mt]['need_n'])} lines · {_fmt(m[mt]['need_qty'])} qty")

    icons = {"FIRST_ALLOCATION": "box", "DC_TRANSFER": "store", "IBT": "swap"}
    with st.container(key="wb_actions"):
        a = st.columns([5, 1.4, 2.2], vertical_alignment="center")
        _rf = _refreshed()
        done_txt = (f"Run of {_rf}" if _rf else f"Run {rid}") + " · your decisions belong to this run"
        a[0].markdown(f"<div style='font-size:15px;'><b style='font-size:18px;'>Today's run</b> "
                      f"<span style='color:rgba(233,239,239,0.78);'>· {where} · {n_stores} stores · SAP cut-off "
                      f"<b style='color:{PEACH};'>{w.CUTOFF}</b> (proposed)</span></div>"
                      f"<div style='font-size:13px;color:rgba(233,239,239,0.86);margin-top:2px;'>{done_txt}</div>",
                      unsafe_allow_html=True)
        with a[1].popover("Add transfer", icon=":material/add:", width="stretch"):
            _add_transfer_form(rid, user, scope)
        if a[2].button(f"Send {ready['transfers']:,} lines · {ready['qty']:,} qty to SAP", icon=":material/send:", type="primary",
                       width="stretch", disabled=ready["qty"] == 0, key="wb_send"):
            _confirm_send(rid, ready, user, country)
    _flash_box()
    if ss.get("wb_last_send"):          # the SAP upload file of the send just made
        sid = ss.wb_last_send
        try:
            sf = w.sap_upload(send_id=sid)       # the business SAP order upload layout (15 columns)
            st.download_button(f"Download SAP order upload file · {sid} · {int(sf['Quantity'].sum()):,} qty · {len(sf):,} lines",
                               w.sap_upload_xlsx(sf), file_name=f"SAP_order_upload_{sid}.xlsx",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                               icon=":material/download:", key="wb_sapfile")
        except Exception as e:
            st.warning(f"Could not build the SAP file: {e}")
    _filter_bar(pd.concat([tt_c[w.DIMS]] + ([fh_c[w.DIMS]] if sel == "FIRST_ALLOCATION" else []), ignore_index=True).drop_duplicates())
    _run_status(rid, tt_c, qs, country, ready, snt)
    tiles = st.columns([1, 1, 0.42], gap="medium")
    for c, mt in zip(tiles, ["DC_TRANSFER", "IBT"]):
        d, on = cards[mt], sel == mt
        with c.container(key=f"wbcard_{mt}"):
            st.markdown(f"""
<div style="display:flex;align-items:center;gap:16px;">
  <div style="width:52px;height:52px;border-radius:14px;display:grid;place-items:center;flex:none;
       background:{'rgba(38,88,242,0.35)' if on else 'rgba(177,89,64,0.35)'};border:1px solid {'rgba(38,88,242,0.8)' if on else 'rgba(244,202,166,0.35)'};">{_svg(icons[mt], 26, PEACH if not on else WHITE)}</div>
  <div style="flex:1;min-width:0;">
    <div class="wb-eyebrow" style="font-size:11px;">{d['n']} · {d['label']} · {d['route']}</div>
    <div style="display:flex;align-items:center;gap:18px;margin-top:4px;">
      <div><div class="wb-num" style="font-size:28px;font-weight:700;line-height:1.05;">{_fmt(d['lines'])}</div><div style="font-size:13px;color:rgba(233,239,239,0.78);">Lines</div></div>
      <div style="width:1px;height:38px;background:rgba(255,255,255,0.22);"></div>
      <div><div class="wb-num" style="font-size:28px;font-weight:700;line-height:1.05;">{_fmt(d['qty'])}</div><div style="font-size:13px;color:rgba(233,239,239,0.78);">Qty</div></div>
    </div>
  </div>
</div>
<div style="margin:14px 0 8px 0;">{_bar([(d['ready'], COBALT), (1 - d['ready'], PEACH)], height=8)}</div>
<div style="display:flex;justify-content:space-between;gap:8px;font-size:13px;margin-bottom:6px;">
  <span><span style="color:{COBALT};font-size:16px;">●</span> Auto-approved + approved {d['ready_txt']}</span>
  <span><span style="color:{PEACH};font-size:16px;">●</span> Needs you <b>{d['need_txt']}</b></span></div>""",
                        unsafe_allow_html=True)
            if st.button(f"Show {d['label']}", key=f"wbcardbtn_{mt}", disabled=on):
                ss.wb_type = mt
                st.rerun()
    # First allocation is not part of the daily run: a small door to it, not a headline number
    on = sel == "FIRST_ALLOCATION"
    with tiles[2].container(key="wbcard_FIRST_ALLOCATION"):
        st.markdown(f"""
<div class="wb-eyebrow" style="font-size:11px;">First allocation</div>
<div style="font-size:14px;font-weight:600;margin-top:6px;">Spring 2027 opening packs</div>
<div style="font-size:12px;line-height:1.4;color:rgba(233,239,239,0.78);margin:4px 0 8px 0;">Provisional. Not part of
today's run or its counts. {'Showing below.' if on else 'Open to review.'}</div>""", unsafe_allow_html=True)
        if st.button("Show First allocation", key="wbcardbtn_FIRST_ALLOCATION", disabled=on):
            ss.wb_type = "FIRST_ALLOCATION"
            st.rerun()

    if sel == "FIRST_ALLOCATION":
        fc = country or ("AE" if "AE" in codes else codes[0])
        if not country:
            st.caption(f"Opening packs are approved per country · showing {w.CC_NAME.get(fc, fc)}")
        _fa_queue(p, fc, user)
    else:
        _transfer_queue(p, rid, sel, user, country, qs[sel])


@st.dialog("Send to SAP")
def _confirm_send(rid, ready, user, country=None):
    st.markdown(f"**{ready['transfers']:,} lines · {ready['qty']:,} qty** from run {rid}"
                + (f" · {w.CC_NAME.get(country, country)} only" if country else " · all countries"))
    for _, r in ready["by_type"].iterrows():
        st.write(f"- {w.TYPE_LABEL.get(r['mt'], r['mt'])}: {int(r['n']):,} lines · {int(r['qty']):,} qty")
    st.caption("Auto-approved lines (inside the tier's size max) plus the ones you approved. "
               "Changes over ±1 qty, rejections and added transfers wait "
               "for your manager and go in your next send. The SAP confirmation feed is not connected yet: the send is "
               "logged with its run ID and exported from Sent to SAP.")
    if st.button("Send now", type="primary", width="stretch"):
        with st.spinner("Sending…"):
            res = w.send_to_sap(rid, user, country)
        ss.wb_last_send = res["send_id"]
        _flash(f"Sent {res['qty']:,} qty to SAP · send `{res['send_id']}` · download the SAP upload file below.")
        _bump()
        st.rerun()


def _add_transfer_form(rid, user, scope):
    stores = scope["stores"]
    opts = [f"{r.store_code} {str(r.store_name).title()}" for r in stores[stores["in_run"]].itertuples()]
    src = st.selectbox("From", ["DC"] + opts, key="wb_add_from")
    dst = st.selectbox("To", opts, key="wb_add_to")
    art = st.text_input("Article (SKU)", placeholder="NKIU0249-01004", key="wb_add_art")
    size = st.text_input("Size", placeholder="M", key="wb_add_size")
    qty = st.number_input("Qty", min_value=1, max_value=200, value=2, key="wb_add_qty")
    why = st.selectbox("Reason", REASONS, key="wb_add_reason")
    if st.button("Add · goes to your manager", type="primary", width="stretch", disabled=not art):
        mt = "DC_TRANSFER" if src == "DC" else "IBT"
        w.add_transfer(rid, mt, "UAE hub (1D00/1D01)" if mt == "DC_TRANSFER" else src.split(" ")[0], dst.split(" ")[0],
                       art.strip().upper(), size.strip().upper(), int(qty), why, user)
        _flash(f"Added {art} → {dst}. It is with your manager.")
        _bump()
        st.rerun()


# --- allocator decisions (callbacks: run before the rerun, so widget state can be reset safely) ---
def _cb_decide(rid, rows: pd.DataFrame, status, reason_key, user, prefix):
    reason = ss.get(reason_key) if reason_key else None
    if status in ("CHANGED", "REJECTED") and not reason:
        _flash("Pick a reason first.")
        return
    n = w.save_decisions(rid, rows, status, reason, user)
    nl, nq = len(rows), int(rows["proposed_qty"].sum())
    ln = f"{nl:,} line{'' if nl == 1 else 's'} · {nq:,} qty"
    if status == "APPROVED":
        msg = (f"<b>Approved: {ln}.</b> They are ready to send and listed under Decided (Undo is there). "
               f"Nothing goes to SAP until you press Send.")
    elif status == "REJECTED":
        msg = (f"<b>Rejected: {ln}.</b> With your line manager now: they approve the rejection, keep {ENGINE}'s qty or send "
               f"it back to you. Listed under Decided.")
    else:
        big = int((abs(rows["new_qty"].astype(float) - rows["proposed_qty"].astype(float)) > w.TOLERANCE_QTY).sum()) \
            if "new_qty" in rows.columns else nl
        msg = (f"<b>Changed: {ln}.</b> " + ("Within ±1 qty: ready to send." if big == 0 else
               "Over ±1 qty: with your line manager now, and it goes in your next send once they approve."))
    _flash(msg)
    _cb_clear(prefix)
    _bump()


def _cb_undo(rid, rows, prefix):
    w.undo_decisions(rid, rows)
    _flash(f"<b>Undone: {len(rows):,} line{'' if len(rows) == 1 else 's'}.</b> Back under Needs you.")
    _cb_clear(prefix)
    _bump()


def _search_mask(df, cols):
    t = str(ss.get("wb_search") or "").strip().upper()
    if not t:
        return pd.Series(True, index=df.index)
    m = pd.Series(False, index=df.index)
    for c in cols:
        if c in df.columns:
            m |= df[c].astype(str).str.upper().str.contains(t, regex=False)
    return m


def _bulk_bar(key, prefix, page_kids, chosen_txt, actions, all_n=None, allm=False):
    """Glass toolbar: [select page] N selected · … [actions…] [select all matching]."""
    selset = _sel(prefix)
    all_on = bool(page_kids) and all(k in selset for k in page_kids)
    with st.container(key=key):
        b = st.columns([0.35, 3.4] + [w_ for w_, _ in actions] + [2.2], vertical_alignment="center")
        b[0].checkbox("Select this page", value=all_on, key=f"{prefix}_pgcb_{ss.get(prefix + '_sv', 0)}",
                      on_change=_cb_select, args=(prefix, page_kids, not all_on), label_visibility="collapsed")
        b[1].markdown(chosen_txt, unsafe_allow_html=True)
        for col, (_, fn) in zip(b[2:-1], actions):
            with col:
                fn()
        if all_n and not allm:
            b[-1].button(f"Select all {all_n:,} matching", key=f"{prefix}_allm", on_click=_cb_all, args=(prefix,), width="stretch")
        elif allm:
            b[-1].caption(f"All {all_n:,} matching selected")


VIEWS = ["By reason", "By store", "Lines"]
GROUP_W = [3.9, 0.9, 0.9, 1.2, 1.2, 1.2, 1.7]


def _cb_view(prefix):
    ss.pop(f"{prefix}_focus", None)
    ss[f"{prefix}_grp_pg"] = 0
    _cb_reset_page(prefix)


def _cb_open_group(prefix, kind, val, label):
    ss[f"{prefix}_focus"] = (kind, val, label)
    ss[f"{prefix}_view"] = "Lines"
    _cb_reset_page(prefix)


def _cb_back_groups(prefix, kind):
    ss.pop(f"{prefix}_focus", None)
    ss[f"{prefix}_view"] = "By reason" if kind == "reason" else "By store"
    _cb_reset_page(prefix)


def _approve_pop(col, rid, pend, user, prefix, key, label):
    """Approve a set of open lines in one step, after a preview of what it covers."""
    with col.popover(label, icon=":material/done_all:", disabled=pend.empty, width="stretch"):
        if pend.empty:
            return
        big = float(pend["value_aed"].max()) if pd.notna(pend["value_aed"].max()) else 0.0
        st.markdown(f"**{len(pend):,} line{'' if len(pend) == 1 else 's'} · {int(pend['proposed_qty'].sum()):,} qty** · "
                    f"{pend['article'].nunique():,} SKUs · {pend['to_site'].nunique():,} "
                    f"store{'' if pend['to_site'].nunique() == 1 else 's'}")
        st.markdown(f"Value AED {_amt(float(pend['value_aed'].sum()))} · 3-week sales AED "
                    f"{_amt(float(pend['exp_aed'].sum()))} · largest line AED {_amt(big)}")
        st.caption(f"At {ENGINE}'s qty. They become ready to send; Undo is under Decided. Nothing goes to SAP until "
                   f"you press Send.")
        st.button(f"Approve all {len(pend):,}", key=key, type="primary", icon=":material/check:",
                  on_click=_cb_decide, args=(rid, pend, "APPROVED", None, user, prefix))


def _group_view(rid, v, kind, user, prefix, names):
    """The queue as groups: one row per review reason (the exact combination, so a line sits in one group only) or per
    receiving store, with its lines, qty and value. Open a group to work line by line, or approve it whole after a preview."""
    if v.empty:
        _note("Nothing here.")
        return
    col = "review_reason" if kind == "reason" else "to_site"
    v = v.assign(_g=v[col].fillna("").astype(str), _open=_open_mask(v))
    g = (v.groupby("_g", sort=False).agg(lines=("kid", "size"), n_open=("_open", "sum"), skus=("article", "nunique"),
                                         stores=("to_site", "nunique"), qty=("proposed_qty", "sum"),
                                         value=("value_aed", "sum"), exp=("exp_aed", "sum"))
         .reset_index().sort_values(["exp", "_g"], ascending=[False, True]).reset_index(drop=True))
    what = "reason" if kind == "reason" else "receiving store"
    st.markdown(f"<div style='font-size:14px;margin:6px 0 0 4px;'><b>{len(g):,}</b> group{'' if len(g) == 1 else 's'} by {what}"
                f" · {len(v):,} lines · {int(v['proposed_qty'].sum()):,} qty · AED {_amt(float(v['value_aed'].sum()))} value"
                f" · AED {_amt(float(v['exp_aed'].sum()))} 3-wk sales <span style='opacity:.75;'>· biggest first. "
                f"Open a group to go line by line, or approve it whole.</span></div>", unsafe_allow_html=True)
    with st.container(key="wb_grphdr"):
        hdr = st.columns(GROUP_W, vertical_alignment="bottom")
        for c, t in zip(hdr, ["Why it needs you" if kind == "reason" else "Receiving store", "Lines", "Qty", "Value AED",
                              "3-wk sales", "", ""]):
            if t:
                c.markdown(f"<div class='wb-h' style='padding:10px 0 0 0;'>{t}</div>", unsafe_allow_html=True)
    gp = f"{prefix}_grp"
    pg, pages = _pager(gp, len(g))
    num = lambda x: f"<span class='wb-num' style='font-size:15px;font-weight:600;'>{x}</span>"
    for _, r in g.iloc[pg * PAGE_SIZE:(pg + 1) * PAGE_SIZE].iterrows():
        rows = v[v["_g"] == r["_g"]]
        pend = rows[rows["_open"]].drop(columns=["_g", "_open"])
        gid = _kid(prefix, kind, r["_g"])
        if kind == "reason":
            label = r["_g"] or "Review"
            head = _chips(label)
            sub = f"{int(r['stores']):,} store{'' if r['stores'] == 1 else 's'}"
        else:
            label = _store(r["_g"], names)
            head = f"<b style='font-size:14px;'>{html.escape(label)}</b>"
            rs = rows["review_reason"].fillna("").str.split(" · ").explode()
            sub = " · ".join(f"{k} {n:,}" for k, n in rs[rs != ""].value_counts().head(3).items())
        with st.container(key=f"wbrow_g_{gid}"):
            c = st.columns(GROUP_W, vertical_alignment="center")
            c[0].markdown(f"{head}<div style='font-size:12px;opacity:.75;margin-top:2px;'>{sub}</div>", unsafe_allow_html=True)
            c[1].markdown(num(f"{int(r['lines']):,}"), unsafe_allow_html=True)
            c[2].markdown(num(f"{int(r['qty']):,}"), unsafe_allow_html=True)
            c[3].markdown(num(_amt(float(r["value"] or 0))), unsafe_allow_html=True)
            c[4].markdown(num(_amt(float(r["exp"] or 0))), unsafe_allow_html=True)
            c[5].button("Open", icon=":material/list:", key=f"go_{gid}", on_click=_cb_open_group,
                        args=(prefix, kind, r["_g"], label), width="stretch", help="See these lines one by one")
            _approve_pop(c[6], rid, pend, user, prefix, f"gok_{gid}", f"Approve {len(pend):,}")
    if pages > 1:
        _pager_row(gp, len(g), pg, pages)


@_live
def _transfer_queue(p, rid, mt, user, country, q):
    ver = _ver()
    names = _names(ver)
    prefix = f"wb_q_{mt}"
    if country:
        q = q[q["country"] == country]
    q = _apply(q)
    q = q[_search_mask(q, ["article", "name", "parent_article"])]
    if q.empty:
        _note("Nothing needs you here" + (" for these filters." if _filter_txt() else "."))
        return
    snt = _sends(rid, ver)
    q = q.assign(is_sent=q["line_key"].isin(set(snt.loc[snt["movement_type"] == mt, "line_key"])))
    om = _open_mask(q)
    reasons = q.loc[om, "review_reason"].fillna("").str.split(" · ").explode()
    counts = reasons[reasons != ""].value_counts()
    ss.setdefault(f"{prefix}_view", "By store" if w.REVIEW_RULE == "SIZE_MAX" else "By reason")   # one reason only: group by store
    f = st.columns([3.2, 2.9, 1.7, 2.4], vertical_alignment="center")
    show_opts = {"Needs you": int(om.sum()), "Decided": int((~om).sum()), "All": len(q)}
    show = f[0].segmented_control("Show", list(show_opts), default="Needs you", key=f"{prefix}_show",
                                  format_func=lambda k: f"{k} ({show_opts[k]:,})",
                                  label_visibility="collapsed", on_change=_cb_reset_page, args=(prefix,)) or "Needs you"
    view = f[1].segmented_control("View", VIEWS, key=f"{prefix}_view", label_visibility="collapsed",
                                  on_change=_cb_view, args=(prefix,),
                                  help="By reason / By store: the queue as groups, each with its lines, qty and value. "
                                       "Open a group to go line by line, or approve the whole group.") or "Lines"
    stores = sorted(set(q["to_site"].astype(str)) | set(q["from_site"].astype(str)))
    store = f[3].selectbox("Store", ["All stores"] + [_store(s_, names) for s_ in stores], key=f"{prefix}_store",
                           label_visibility="collapsed", on_change=_cb_reset_page, args=(prefix,))
    chips = None
    if view != "By reason" and len(counts):      # in the reason view the groups are the reasons
        chips = st.pills("Why", [f"{r} ({n:,})" for r, n in counts.items()], selection_mode="multi", key=f"{prefix}_chip",
                         label_visibility="collapsed", on_change=_cb_reset_page, args=(prefix,))
    v = q[om] if show == "Needs you" else q[~om] if show == "Decided" else q
    if chips:
        keep = [c.rsplit(" (", 1)[0] for c in chips]
        v = v[v["review_reason"].fillna("").apply(lambda s_: any(k in s_.split(" · ") for k in keep))]
    if store != "All stores":
        code = store.split(" ")[0]
        v = v[(v["to_site"].astype(str) == code) | (v["from_site"].astype(str) == code)]
    if view != "Lines":
        _group_view(rid, v.reset_index(drop=True), "reason" if view == "By reason" else "store", user, prefix, names)
        return
    focus = ss.get(f"{prefix}_focus")
    if focus:
        kind, val, label = focus
        v = v[v["review_reason"].fillna("") == val] if kind == "reason" else v[v["to_site"].astype(str) == val]
        fb = st.columns([6.2, 2.1, 1.9], vertical_alignment="center")
        fb[0].markdown(f"<div style='font-size:14px;'>Group <b>{html.escape(label)}</b> · {len(v):,} line{'' if len(v) == 1 else 's'}"
                       f" · {int(v['proposed_qty'].sum()):,} qty</div>", unsafe_allow_html=True)
        left = v[_open_mask(v)]
        _approve_pop(fb[1], rid, left, user, prefix, f"{prefix}_fok", f"Approve remaining {len(left):,}")
        fb[2].button("All groups", icon=":material/arrow_back:", key=f"{prefix}_back", on_click=_cb_back_groups,
                     args=(prefix, kind), width="stretch")
        if v.empty:
            _note("No lines left in this group." if show == "Needs you" else "No lines here.")
            return
    v = v.reset_index(drop=True)
    pg, pages = _pager(prefix, len(v))
    page = v.iloc[pg * PAGE_SIZE:(pg + 1) * PAGE_SIZE]
    allm = ss.get(f"{prefix}_all", False)
    chosen = v if allm else v[v["kid"].isin(_sel(prefix))]
    pend = chosen[_open_mask(chosen)]

    def _approve():
        st.button("Approve", icon=":material/check:", key=f"{prefix}_ok", disabled=pend.empty, width="stretch",
                  on_click=_cb_decide, args=(rid, pend, "APPROVED", None, user, prefix))

    def _reject():
        with st.popover("Reject", icon=":material/close:", disabled=pend.empty, width="stretch"):
            st.selectbox("Reason", REASONS, key=f"{prefix}_rr", index=None, placeholder="Pick a reason")
            st.button(f"Reject {len(pend):,} → manager", key=f"{prefix}_rejgo", type="primary",
                      on_click=_cb_decide, args=(rid, pend, "REJECTED", f"{prefix}_rr", user, prefix))

    def _clear():
        st.button("Clear", icon=":material/refresh:", key=f"{prefix}_clr", on_click=_cb_clear, args=(prefix,),
                  width="stretch", disabled=chosen.empty)

    und = chosen[~_open_mask(chosen) & chosen["mgr_decision"].isna() & ~chosen["is_sent"]]   # decided, not yet with a manager call or sent

    def _undo():
        st.button(f"Undo {len(und):,}" if len(und) else "Undo", icon=":material/undo:", key=f"{prefix}_undo", disabled=und.empty,
                  width="stretch", on_click=_cb_undo, args=(rid, und, prefix),
                  help="Puts the selected decided lines back under Needs you")

    acts = {"Needs you": [(1.3, _approve), (1.3, _reject), (1.1, _clear)], "Decided": [(1.3, _undo), (1.1, _clear)]}.get(
        show, [(1.2, _approve), (1.2, _reject), (1.1, _undo), (1.0, _clear)])
    _bulk_bar("wb_bulk", prefix, page["kid"].tolist(),
              f"<b>{len(chosen):,} line{'' if len(chosen) == 1 else 's'} selected</b> · {int(chosen['proposed_qty'].sum()):,} qty",
              acts, all_n=len(v) if len(v) > len(page) else None, allm=allm)

    with st.container(key="wb_rowhdr"):
        hdr = st.columns(ROW_W, vertical_alignment="bottom")
        for c, t in zip(hdr, ["", "", "Article", "From → to", "Qty", "3-wk sales", "Why it needs you", "", "", ""]):
            if t:
                c.markdown(f"<div class='wb-h' style='padding:10px 0 0 0;'>{t}</div>", unsafe_allow_html=True)
    for _, r in page.iterrows():
        _row_transfer(p, r, rid, user, names, prefix, ver)
    _pager_row(prefix, len(v), pg, pages)
    if ss.get("wb_detail"):
        dmt, dkey = ss.pop("wb_detail")
        _detail_dialog(rid, dmt, dkey, names)


ROW_W = [0.3, 0.6, 2.4, 2.1, 1.8, 1.15, 1.9, 1.3, 1.2, 1.25]
DIV_ABBR = {"FOOTWEAR": "FW", "APPAREL": "AP", "ACCESSORIES": "AC", "EQUIPMENT": "EQ"}


def _thumb(url, alt, div=None) -> str:
    alt = html.escape(str(alt or ""), quote=True)   # names like "Air Force 1 '07" broke the quoted attribute
    if isinstance(url, str) and url:
        url = html.escape(url, quote=True)
        return f"<img class='wb-thumb' src='{url}' alt='{alt}'>"
    return f"<div class='wb-thumb-none' role='img' aria-label='No image for {alt}'>{DIV_ABBR.get(str(div or '').upper(), '—')}</div>"


def _hit(col, key, html, label, on_click, args):
    """A cell whose whole area opens the detail view (invisible full-size button over readable content)."""
    with col.container(key=f"wbhit_{key}"):
        st.markdown(html, unsafe_allow_html=True)
        st.button(label, key=f"wbhitbtn_{key}", on_click=on_click, args=args)


def _cb_detail(mt, line_key):
    ss.wb_detail = (mt, line_key)


def _cb_step(key, delta):
    ss[key] = int(min(999, max(0, int(ss.get(key, 0)) + delta)))


def _row_transfer(p, r, rid, user, names, prefix, ver):
    kid = r["kid"]
    mt = r["movement_type"]
    st_, mg = r["status"], r["mgr_decision"]
    pending = pd.isna(st_) or mg == "SENT_BACK"
    base = int(r["decided_qty"]) if pd.notna(r["decided_qty"]) else int(r["proposed_qty"])
    qk = f"qv_{kid}_{ver}"
    ss.setdefault(qk, base)
    qty = int(ss[qk]) if pending else base
    with st.container(key=f"wbrow_{kid}"):
        c = st.columns(ROW_W, vertical_alignment="center")
        _checkbox(c[0], prefix, kid, f"Select {r['article']}")
        lbl = f"How {ENGINE} worked out the qty for {r['article']} size {r['size']}"
        _hit(c[1], f"{kid}_i", _thumb(r.get("img"), str(r["name"]).title()), lbl, _cb_detail, (mt, r["line_key"]))
        _hit(c[2], f"{kid}_n", _item(r["name"], r["article"], r["size"]), lbl, _cb_detail, (mt, r["line_key"]))
        _hit(c[3], f"{kid}_r", _route(r["from_site"], r["to_site"], names), lbl, _cb_detail, (mt, r["line_key"]))
        with c[4].container(key=f"wbstep_{kid}"):
            q3 = st.columns([0.9, 1.1, 0.9], gap="small", vertical_alignment="center")
            changed = pending and qty != int(r["proposed_qty"])
            q3[0].button("−", key=f"qd_{kid}_{ver}", on_click=_cb_step, args=(qk, -1), disabled=not pending or qty <= 0,
                         help="Decrease qty", width="stretch")
            q3[1].markdown(f"<div class='wb-qty wb-num' style='{'color:' + PEACH + ';' if changed else ''}' "
                           f"aria-label='Qty {qty}'>{qty}</div>", unsafe_allow_html=True)
            q3[2].button("+", key=f"qi_{kid}_{ver}", on_click=_cb_step, args=(qk, 1), disabled=not pending,
                         help="Increase qty", width="stretch")
        c[5].markdown(f"<span class='wb-num' style='font-size:14px;' title='Expected sales in the next 3 weeks; sales at risk if not sent'>"
                      f"{'AED ' + _amt(r['exp_aed']) if pd.notna(r.get('exp_aed')) else '—'}</span>{_valtag(r)}",
                      unsafe_allow_html=True)
        if pending:
            chip = _chips(r["review_reason"])
            if mg == "SENT_BACK":
                chip = _chip("Sent back", "bad") + f"<div style='font-size:12px;opacity:.85;'>{r['mgr_note'] or ''}</div>"
        else:
            lab = {"APPROVED": ("Ready to send" if int(r["decided_qty"] or 0) == int(r["proposed_qty"]) else "Changed · ready", "ok"),
                   "CHANGED": ("Changed → manager", "info"), "REJECTED": ("Rejected → manager", "bad")}.get(st_, (st_, "muted"))
            if mg == "APPROVED":
                lab = ("Manager approved", "ok")
            elif mg == "KEPT":
                lab = ("Manager kept proposal", "ok")
            if r.get("is_sent") is True:
                lab = ("Sent to SAP", "muted")
            chip = _chip(*lab)
        c[6].markdown(chip, unsafe_allow_html=True)
        row = pd.DataFrame([r]).assign(new_qty=int(qty))
        if not pending:
            c[8].button("Undo", icon=":material/undo:", key=f"u_{kid}", on_click=_cb_undo, args=(rid, row, prefix),
                        width="stretch", disabled=pd.notna(mg) or r.get("is_sent") is True)
        elif changed:
            with c[7].popover("Save", icon=":material/save:", width="stretch"):
                st.caption(f"{int(r['proposed_qty'])} → {qty} qty · ±{w.TOLERANCE_QTY} goes straight to SAP, more goes to your manager")
                st.selectbox("Reason", REASONS, key=f"rr_{kid}", index=None, placeholder="Pick a reason")
                st.button("Save change", key=f"sv_{kid}", type="primary",
                          on_click=_cb_decide, args=(rid, row, "CHANGED", f"rr_{kid}", user, prefix))
            c[8].button("Reset", key=f"rs_{kid}", on_click=_cb_step, args=(qk, int(r["proposed_qty"]) - qty), width="stretch",
                        help=f"Back to the proposed {int(r['proposed_qty'])}")
        else:
            c[7].button("Approve", icon=":material/check:", key=f"ok_{kid}", type="primary", width="stretch",
                        on_click=_cb_decide, args=(rid, row, "APPROVED", None, user, prefix))
            with c[8].popover("Reject", width="stretch"):
                st.selectbox("Reason", REASONS, key=f"rr_{kid}", index=None, placeholder="Pick a reason")
                st.button("Reject → manager", key=f"rj_{kid}", type="primary",
                          on_click=_cb_decide, args=(rid, row, "REJECTED", f"rr_{kid}", user, prefix))
        c[9].button("Explain", icon=":material/auto_awesome:", key=f"ex_{kid}", width="stretch",
                    on_click=_cb_detail, args=(mt, r["line_key"]),
                    help=f"See how {ENGINE} worked out this qty, step by step, with its AI read")


@st.cache_data(ttl=3600, show_spinner=False)
def _detail(rid, mt, line_key):
    return w.transfer_detail(rid, mt, line_key)


@st.cache_data(ttl=3600, show_spinner=False)
def _ai(rid, mt, line_key, frm, to):
    return w.ai_assess(mt, _detail(rid, mt, line_key), frm, to)


def _n(x, nd=0):
    try:
        v = float(x)
        return f"{v:,.{nd}f}"
    except Exception:
        return "—"


def _step(no, title, formula, value, note="", accent=False) -> str:
    glow = f"border-color:{COPPER};box-shadow:0 0 26px rgba(177,89,64,0.40);" if accent else ""
    note_html = f"<div style='font-size:12px;color:rgba(233,239,239,0.65);margin-top:6px;'>{note}</div>" if note else ""
    return (f"<div class='wb-glass' style='padding:14px 16px;border-radius:20px;height:100%;box-sizing:border-box;{glow}'>"
            f"<div style='display:flex;justify-content:space-between;gap:10px;align-items:baseline;'>"
            f"<span style='font-size:12px;font-weight:800;letter-spacing:.08em;color:{PEACH};'>STEP {no}</span>"
            f"<span class='wb-num' style='font-size:26px;font-weight:800;'>{value}</span></div>"
            f"<div style='font-size:15px;font-weight:700;margin-top:2px;'>{title}</div>"
            f"<div style='font-size:13px;color:rgba(233,239,239,0.85);margin-top:4px;'>{formula}</div>{note_html}</div>")


@st.dialog(f"How {ENGINE} worked out this qty", width="large")
def _detail_dialog(rid, mt, line_key, names):
    d = _detail(rid, mt, line_key)
    if not d:
        st.warning("This transfer is no longer in the run.")
        return
    cfg = d.get("_cfg", {})
    rec = d.get("recommended_qty")
    name = str(d.get("generic_article_name") or d.get("article_name") or d.get("article")).title()
    if mt == "IBT":
        frm, to = d.get("donor_store"), d.get("receiver_store")
    else:
        frm, to = d.get("source"), d.get("receiver_store")
    img = None
    try:
        q = _queue(rid, mt, _ver())
        hit = q[q["line_key"] == line_key]
        img = hit["img"].iloc[0] if len(hit) else None
    except Exception:
        pass
    st.markdown(f"""
<div style="display:flex;gap:18px;align-items:center;margin-bottom:12px;">
  {_thumb(img, name, d.get('division'))}
  <div style="flex:1;"><div style="font-size:20px;font-weight:800;">{name}</div>
    <div style="font-size:13px;color:rgba(233,239,239,0.78);">{d.get('article')} · size <b>{d.get('size')}</b> · {str(d.get('division') or '').title()}
      {(' · ' + str(d.get('article_season'))) if d.get('article_season') else ''}</div>
    <div style="font-size:14px;margin-top:4px;">{_store(frm, names)} → <b>{_store(to, names)}</b></div></div>
  <div style="text-align:right;"><div style="font-size:12px;font-weight:800;letter-spacing:.08em;color:{PEACH};">RECOMMENDED</div>
    <div class="wb-num" style="font-size:44px;font-weight:800;line-height:1;">{_n(rec)}</div><div style="font-size:12px;color:rgba(233,239,239,0.78);">qty</div></div>
</div>""", unsafe_allow_html=True)
    if mt == "DC_TRANSFER":
        rate, win, floor = float(d.get("demand_rate_day") or 0), float(d.get("protection_window") or 0), float(d.get("presentation_floor") or 0)
        have = float(d.get("store_atp") or 0) + float(d.get("store_intransit") or 0)
        cover_t = rate * win
        target = max(cover_t, floor)
        after = float(d.get("store_atp_after") or 0)
        topup = str(d.get("reason")) == "REPLEN_FULL_SIZE"
        steps = [
            ("How fast the store sells", f"Point-of-sale demand, last {cfg.get('REPLEN_ROS_WINDOW_DAYS', '28')} days, adjusted for days it was out of stock",
             f"{_n(rate, 2)}<span style='font-size:13px;'>/day</span>", ""),
            ("What it should hold", f"{_n(rate, 2)}/day × {_n(win)} days of cover = {_n(cover_t, 1)} · display minimum {_n(floor)} · take the larger",
             _n(target, 1), "Cover window and display minimum are set in Rules."),
            ("What it already has", f"{_n(d.get('store_atp'))} on hand + {_n(d.get('store_intransit'))} in transit", _n(have), ""),
            ("What it needs", f"{_n(target, 1)} − {_n(have)} = {_n(d.get('store_need'))} (rounded up)", _n(d.get("store_need")), ""),
            ("What the DC can give", f"{_n(d.get('source_available'))} available at {d.get('source')} · shared fairly when short (flagships first, breadth before depth)",
             _n(d.get("source_available")), ""),
            ("Recommended", ("1 unit to complete the store's key-size run (full-size top-up)" if topup else
                             f"min(needs {_n(d.get('store_need'))}, DC can give) · at least {cfg.get('MIN_LINE_QTY', 2)}, at most 24 per line"),
             _n(rec), f"After the transfer the store holds {_n(after)} = {_n(after / rate, 0) if rate else '—'} days of cover."),
        ]
    else:
        protect, target_d = float(cfg.get("PROTECT_COVER_DAYS", 7)), float(cfg.get("TARGET_COVER_DAYS", 14))
        dr, rr = float(d.get("donor_ros") or 0), float(d.get("receiver_ros") or 0)
        ds, rs = float(d.get("donor_stock") or 0), float(d.get("receiver_stock") or 0)
        ri = float(d.get("receiver_intransit") or 0)
        keep = protect * dr
        can_give = max(0.0, ds - keep)
        need = max(0.0, target_d * rr - rs - ri)
        reshape = str(d.get("reshape_action") or "")
        steps = [
            ("Giving store sells slowly", f"{_store(frm, names)} sells {_n(dr, 2)}/day · {_n(ds)} on hand = "
             f"{_n(d.get('donor_cover_days'), 0) if d.get('donor_cover_days') is not None else 'no sales'} days of cover · class {d.get('reason')}",
             _n(ds), "Slow-moving above 30 days of cover; dead stock when nothing sold."),
            ("What it can give", f"keeps {_n(protect)} days × {_n(dr, 2)}/day = {_n(keep, 1)} · can give {_n(ds)} − {_n(keep, 1)}",
             _n(can_give, 1), ""),
            ("Receiving store sells faster", f"{_store(to, names)} sells {_n(rr, 2)}/day · has {_n(rs)} + {_n(ri)} in transit",
             f"{_n(rr, 2)}<span style='font-size:13px;'>/day</span>", ""),
            ("What it needs", f"{_n(target_d)} days × {_n(rr, 2)}/day − {_n(rs + ri)} = {_n(need, 1)}", _n(need, 1),
             ("" if d.get("dc_available") is None else
              f"DC holds {_n(d.get('dc_available'))} saleable for this country" +
              (" — check DC-first before moving." if float(d.get("dc_available") or 0) > 0 else ""))),
            ("Recommended", (f"Size run rule: {d.get('movement_note')}" if reshape else f"min(can give, needs), whole units"),
             _n(rec), f"After: receiver {_n(d.get('receiver_cover_post_move'), 0)} days cover ({d.get('receiver_size_status_post_move')}, "
                      f"run {_n(d.get('receiver_run_before'))} → {_n(d.get('receiver_run_after'))} sizes) · giver "
                      f"{d.get('donor_size_status_post_move')}"),
        ]
    st.markdown("<div style='display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;align-items:stretch;'>"
                + "".join(_step(i + 1, t, f_, v, n, accent=(i == len(steps) - 1)) for i, (t, f_, v, n) in enumerate(steps))
                + "</div>", unsafe_allow_html=True)
    a = _ai(rid, mt, line_key, str(frm), str(to))
    st.markdown(f"<div class='wb-glass' style='padding:12px 16px;margin-top:12px;border-color:rgba(244,202,166,0.40);'>"
                f"<span style='font-size:12px;font-weight:800;letter-spacing:.08em;color:{PEACH};'>{ENGINE.upper()} · AI READ</span> "
                f"<span style='font-size:15px;'>{a['text']}</span><div style='font-size:11px;color:rgba(233,239,239,0.65);'>{a['source']} · advice only</div></div>",
                unsafe_allow_html=True)
    st.caption(f"Run {rid} · every figure above is the engine's own number for this transfer.")


# --- first allocation ---
def _cb_packs(country, rows, user, prefix):
    n = w.approve_packs(country, rows, user)
    _ver_box()["fa"] = _fver() + 1
    _flash(f"{n:,} opening packs approved · {int(rows['pack_units'].sum()):,} qty. Released when the stock lands at the DC.")
    _cb_clear(prefix)
    _bump()


def _dark(chart):
    """Altair styling for the navy ground (light labels, faint grid, transparent background)."""
    return (chart.configure(background="transparent")
            .configure_axis(labelColor=SILVER, titleColor=SILVER, gridColor="rgba(255,255,255,0.10)",
                            domainColor="rgba(255,255,255,0.25)", tickColor="rgba(255,255,255,0.25)", labelFontSize=12)
            .configure_legend(labelColor=SILVER, titleColor=SILVER)
            .configure_title(color=WHITE, fontSize=14)
            .configure_view(stroke=None))


@st.cache_data(ttl=3600, show_spinner=False)
def _img_cov(_v):
    return w.sp27_image_coverage()


def _cb_focus(parent):
    ss.wb_fa_focus = parent


@st.cache_data(ttl=3600, show_spinner=False)
def _fa_detail(parent):
    return w.fa_detail(parent)


@st.cache_data(ttl=3600, show_spinner=False)
def _dc_name(country):
    return w.dc_name(country)


@_live
def _fa_queue(p, country, user):
    ver = _ver()
    prefix = "wb_fa"
    f = st.columns([2.2, 3], vertical_alignment="center")
    which = f[0].segmented_control("Show", ["Needs you", "Ready", "All"], default="Needs you", key="wb_fa_show",
                                   label_visibility="collapsed", on_change=_cb_reset_page, args=(prefix,)) or "Needs you"
    fa, rows, dcn, cov = _par((_fa_sum, (country,), ver),
                              (_fa_rows, country, {"Needs you": "need", "Ready": "ready", "All": "all"}[which],
                               str(ss.get("wb_search") or "").strip(), ver),
                              (_dc_name, country), (_img_cov, ver))
    rows = _apply(rows).reset_index(drop=True)
    f[1].markdown(f"<div style='font-size:13px;color:rgba(233,239,239,0.78);text-align:right;'>Images for {cov.get('with_image', 0):,} of "
                  f"{cov.get('articles', 0):,} Spring 2027 articles (Men's Run/Train) · {w.CC_NAME.get(country, country)} · "
                  f"Spring 2027 plan · {fa['pack']:,} qty in packs · {fa['reserve']:,} kept at DC {dcn} · buy assumed from the "
                  f"forecast until the buy file loads</div>", unsafe_allow_html=True)
    if rows.empty:
        _note("No opening packs in this view.")
        return
    rows["kid"] = [_kid("FA", country, x) for x in rows["parent"]]
    pg, pages = _pager(prefix, len(rows))
    page = rows.iloc[pg * PAGE_SIZE:(pg + 1) * PAGE_SIZE]
    chosen = rows[rows["kid"].isin(_sel(prefix))]

    def _approve():
        st.button("Approve packs", icon=":material/check:", key=f"{prefix}_ok", disabled=chosen.empty, width="stretch",
                  on_click=_cb_packs, args=(country, chosen, user, prefix))

    def _clear():
        st.button("Clear", icon=":material/refresh:", key=f"{prefix}_clr", on_click=_cb_clear, args=(prefix,),
                  width="stretch", disabled=chosen.empty)

    _bulk_bar("wb_fbulk", prefix, page["kid"].tolist(),
              f"<b>{len(chosen):,} packs selected</b> · {int(chosen['pack_units'].sum()):,} qty",
              [(1.6, _approve), (1.1, _clear)])
    widths = [0.3, 0.62, 3.0, 1.1, 1.0, 2.8, 1.0, 2.0, 2.4]
    with st.container(key="wb_rowhdr"):
        hdr = st.columns(widths)
        for c, t in zip(hdr[2:], ["New article", "Buy", "In DC now", "Opening pack · kept at DC", "Stores", "Status", ""]):
            c.markdown(f"<span class='wb-h'>{t}</span>", unsafe_allow_html=True)
    focus = ss.get("wb_fa_focus")
    for _, r in page.iterrows():
        kid = r["kid"]
        with st.container(key=f"wbrow_{kid}"):
            c = st.columns(widths, vertical_alignment="center")
            _checkbox(c[0], prefix, kid, f"Select {r['parent']}")
            c[1].markdown(_thumb(r.get("img"), str(r["name"]).title(), r.get("division")), unsafe_allow_html=True)
            c = [c[0]] + c[2:]
            c[1].markdown(f"<div style='line-height:1.25;'><b style='font-size:14px;'>{str(r['name']).title()}</b><br>"
                          f"<span style='font-size:12px;opacity:.75;'>{r['parent']} · <b>{r['season'] or 'season n/a'}</b> · "
                          f"{_fmt(r['skus'])} sizes</span></div>", unsafe_allow_html=True)
            c[2].markdown(f"<b>{_fmt(r['buy_qty'])}</b><br><span style='font-size:11px;opacity:.7;'>assumed</span>",
                          unsafe_allow_html=True)
            dcq = int(r["dc_now"] or 0)
            c[3].markdown(f"<b style='color:{WHITE if dcq else PEACH};'>{dcq:,}</b><br><span style='font-size:11px;opacity:.7;'>"
                          f"{'received' if dcq else 'not received'}</span>", unsafe_allow_html=True)
            buy = float(r["buy_qty"] or 0)
            c[4].markdown(_bar([(float(r["pack_units"] or 0) / buy if buy else 0, BLUE),
                                (float(r["reserve_units"] or 0) / buy if buy else 0, SOFTBLUE)], height=10)
                          + f"<div style='display:flex;justify-content:space-between;font-size:12px;opacity:.85;margin-top:3px;'>"
                            f"<span><b style='color:{WHITE};'>{_fmt(r['pack_units'])}</b> to stores</span>"
                            f"<span>{_fmt(r['reserve_units'])} kept at DC</span></div>", unsafe_allow_html=True)
            c[5].markdown(f"<span style='font-size:13px;'>{_fmt(r['stores_ranged'])} of {_fmt(r['stores_eligible'])}</span>",
                          unsafe_allow_html=True)
            ok = r["decision"] == "APPROVED" or not r["review"]
            c[6].markdown(_chip("Approved" if r["decision"] == "APPROVED" else (r["review"] or "Ready"),
                                "ok" if ok else "todo"), unsafe_allow_html=True)
            a = c[7].columns(2)
            if r["decision"] != "APPROVED":
                a[0].button("Approve", key=f"fa_ok_{kid}", type="primary", width="stretch",
                            on_click=_cb_packs, args=(country, pd.DataFrame([r]), user, prefix))
            shown = (focus or page.iloc[0]["parent"]) == r["parent"]
            a[1].button("Showing" if shown else "Details", key=f"fa_pk_{kid}", width="stretch", disabled=shown,
                        on_click=_cb_focus, args=(r["parent"],), help="Image, look-alikes, DC stock and the pack by store and size")
    _pager_row(prefix, len(rows), pg, pages)
    fr = rows[rows["parent"] == focus] if focus else page.head(1)
    if len(fr):
        _fa_details(p, country, fr.iloc[0], dcn)


def _img(url, caption, h=180) -> str:
    if isinstance(url, str) and url:
        return (f"<img src='{url}' style='width:100%;height:{h}px;object-fit:contain;background:#FFFFFF;border-radius:10px;"
                f"border:1px solid rgba(255,255,255,0.18);'><div style='font-size:12px;opacity:.75;margin-top:4px;'>{caption}</div>")
    return (f"<div style='height:{h}px;display:grid;place-items:center;background:rgba(255,255,255,0.06);border:1px dashed rgba(255,255,255,0.22);border-radius:10px;font-size:12px;"
            f"color:rgba(233,239,239,0.78);text-align:center;padding:8px;'>{caption}</div>")


def _fa_details(p, country, r, dcn):
    d = _fa_detail(str(r["parent"]))
    f, ana = d["f"], d["analogues"]
    with st.container(border=True):
        c = st.columns([1.05, 1.5, 2.6], gap="medium")
        with c[0]:
            st.markdown(_img(f.get("img"), f"Image · {f.get('img_source')}" if f.get("img") else
                             "No image yet for this article"), unsafe_allow_html=True)
            sib = int(float(f.get("siblings") or 0))
            t = lambda k: str(f.get(k) or "—").title() if f.get(k) else "—"
            facts = [("Article", "New · never sold in GMG"),
                     ("Season", r["season"] or "—"),
                     ("Division", t("division")), ("Category (ah2)", t("ah2")), ("Gender", t("gender")),
                     ("Sport", t("sport")), ("Silhouette", t("silhouette")),
                     ("Retail price", f"AED {_fmt(f.get('rrp_aed'))} · Nike SP27 catalogue" if f.get("rrp_aed") else "not in Nike's SP27 catalogue"),
                     ("Model", f"Sold before · {sib} colourways" if sib else "New model"),
                     ("Launch", f"{pd.to_datetime(f.get('intro_date')):%-d %b %Y} · Nike SP27 catalogue" if f.get("intro_date")
                      else f"{_season_start(r)} · season start (assumed)"),
                     ("Selling window", f"to {pd.to_datetime(f.get('exit_date')):%-d %b %Y}" if f.get("exit_date") else "—"),
                     ("Franchise", " · ".join(x for x in [f.get("franchise"), f.get("benefit")] if x) or "—"),
                     ("Forecast from", f"{f.get('tier') or '—'} · {f.get('confidence') or ''}")]
            st.markdown("".join(f"<div style='display:flex;justify-content:space-between;gap:8px;font-size:12px;margin:3px 0;'>"
                                f"<span style='opacity:.7;'>{k}</span><b style='text-align:right;'>{v}</b></div>" for k, v in facts),
                        unsafe_allow_html=True)
            if not f.get("intro_date"):
                st.caption("Not in Nike's SP27 catalogue export: launch assumed at season start (Spring Jan, Summer Apr, Fall Jul, "
                           "Holiday Oct).")
        with c[1]:
            buy, pack, keep = float(r["buy_qty"] or 0), float(r["pack_units"] or 0), float(r["reserve_units"] or 0)
            dcq = float(r["dc_now"] or 0)
            st.markdown(f"<div class='wb-h' style='margin-bottom:6px;'>Stock · {w.CC_NAME.get(country, country)} · DC {dcn}</div>",
                        unsafe_allow_html=True)
            steps = [("Planned buy", buy, "#20274C", f"Assumed: 13-week forecast at P80 ({_fmt(r['units_13w'])} expected). "
                                                    "Replaced by the real buy when the buy file loads."),
                     ("In the DC now", dcq, GREEN if dcq else RED,
                      "Received at the DC" if dcq else "Not received yet · nothing to send until it lands"),
                     ("Opening pack → stores", pack, BLUE, f"{_fmt(r['stores_ranged'])} stores · covers the first 3 weeks "
                                                          f"({_fmt(r['demand_3w'])} expected sales)"),
                     ("Kept at the DC", keep, SOFTBLUE, "Feeds DC transfers once the article sells")]
            mx = max(1.0, buy, pack + keep)
            st.markdown("".join(
                f"<div style='margin:8px 0;'><div style='display:flex;justify-content:space-between;font-size:13px;'>"
                f"<span>{lbl}</span><b>{int(v):,}</b></div>{_bar([(v / mx, col)], height=10)}"
                f"<div style='font-size:11px;opacity:.7;margin-top:2px;'>{note}</div></div>" for lbl, v, col, note in steps),
                unsafe_allow_html=True)
        with c[2]:
            st.markdown("<div class='wb-h' style='margin-bottom:6px;'>Look-alikes the forecast learned from</div>",
                        unsafe_allow_html=True)
            if ana.empty:
                st.caption("No look-alikes recorded for this article.")
            else:
                lc = st.columns(len(ana))
                for col, (_, x) in zip(lc, ana.iterrows()):
                    col.markdown(f"<div class='wb-look'>{_img(x['url'], '', h=96) if isinstance(x['url'], str) and x['url'] else _img(None, 'No image', h=96)}"
                                 f"<div style='font-size:12px;font-weight:600;line-height:1.2;margin-top:4px;'>{str(x['analogue_name']).title()}</div>"
                                 f"<div style='font-size:11px;opacity:.7;'>{x['analogue']} · {str(x['ah2'] or '').title()}</div>"
                                 f"<div style='font-size:12px;margin-top:2px;'><b>{_fmt(x['analogue_units_13w'])}</b> sold in 13 wks</div>"
                                 f"<div style='font-size:11px;opacity:.7;'>first sale {str(x['analogue_first_sale'])[:10]}</div></div>",
                                 unsafe_allow_html=True)
                st.caption("Same category (ah2) always; then matched on sport, silhouette, colour family, price band and "
                           "product life cycle where available.")
        _pack_chart(p, country, r)


LETTER_SIZES = ["XXS", "2XS", "XS", "S", "S/M", "M", "M/L", "L", "L/XL", "XL", "XXL", "2XL", "3XL", "4XL"]


def _size_key(sz: str):
    """Shoe and age sizes numerically (7, 7.5, 8 … 1C, 1Y), letter sizes S < M < L < XL < 2XL, anything else last."""
    t = str(sz).strip().upper()
    if t in LETTER_SIZES:
        return (1, LETTER_SIZES.index(t), t)
    m = re.match(r"([\d.]+)", t)
    return (0, float(m.group(1)), t) if m else (2, 0, t)


@st.cache_data(ttl=3600, show_spinner=False)
def _fa_grid(country, parent):
    return w.fa_pack_grid(country, parent)


def _pack_chart(p, country, r):
    g = _fa_grid(country, str(r["parent"]))
    if g.empty:
        st.caption("No stores ranged: the buy is below one full size run, so it is held at the DC.")
        return
    g = g.assign(store_label=g["store"].astype(str) + " " + g["store_name"].str.replace("NIKE-", "").str.replace("NIKE ", "")
                 .str.title(), kind=g["key_size"].map(lambda k: "Key size" if k == 1 else "Other size"))
    stores = g.groupby("store_label")["qty"].sum().sort_values(ascending=False).index.tolist()
    sizes = sorted(g["size"].astype(str).unique().tolist(), key=_size_key)
    pick = alt.selection_point(fields=["store_label"], empty=True, name="store")
    left = alt.Chart(g).mark_bar(color=BLUE, cornerRadiusEnd=3).encode(
        x=alt.X("sum(qty):Q", title="Qty"),
        y=alt.Y("store_label:N", sort=stores, title=None, axis=alt.Axis(labelLimit=260, labelOverlap=False)),
        opacity=alt.condition(pick, alt.value(1.0), alt.value(0.35)),
        tooltip=[alt.Tooltip("store_label:N", title="Store"), alt.Tooltip("grade:N", title="Grade"),
                 alt.Tooltip("sum(qty):Q", title="Qty")]
    ).add_params(pick).properties(width=430, height=max(200, 24 * len(stores)),
                                  title="Opening pack by store · click a store")
    right = alt.Chart(g).transform_filter(pick).mark_bar(cornerRadiusEnd=3).encode(
        x=alt.X("size:N", sort=sizes, title="Size", axis=alt.Axis(labelAngle=0)),
        y=alt.Y("sum(qty):Q", title="Qty"),
        color=alt.Color("kind:N", scale=alt.Scale(domain=["Key size", "Other size"], range=[BLUE, SOFTBLUE]),
                        legend=alt.Legend(orient="bottom", title=None)),
        tooltip=[alt.Tooltip("size:N"), alt.Tooltip("sum(qty):Q", title="Qty"), alt.Tooltip("kind:N")]
    ).properties(width=430, height=300, title="Size curve · all stores, or the store you click")
    st.altair_chart(_dark(alt.hconcat(left, right, spacing=48).resolve_scale(color="independent")))
    st.caption("Click a store bar to see its size curve; click it again (or the empty space) to go back to all stores.")


# ---------- LINE MANAGER · APPROVALS ----------
def _cb_mgr(rid, rows, decision, note_key, user, prefix):
    note = ss.get(note_key) if note_key else None
    if decision == "SENT_BACK" and not note:
        _flash("Add a note for the allocator first.")
        return
    n = w.save_manager(rid, rows, decision, note, user)
    ln = f"{n:,} line{'' if n == 1 else 's'}"
    _flash({"APPROVED": f"<b>Approved: {ln}.</b> The allocator's call stands and goes with their next send to SAP.",
            "KEPT": f"<b>Kept {ENGINE}'s qty: {ln}.</b> The proposed qty goes with the allocator's next send to SAP.",
            "SENT_BACK": f"<b>Sent back: {ln}.</b> Back in the allocator's Needs you list with your note."}[decision])
    _cb_clear(prefix)
    _bump()


def _amt(v) -> str:
    """AED amount without the currency: 450 · 1.2K · 24K · 1.3M."""
    return f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.0f}K" if v >= 1e4 else f"{v / 1e3:.1f}K" if v >= 1e3 else f"{v:.0f}"


def _short(email) -> str:
    return str(email or "").split("@")[0].replace(".", " ").title()


def _engine_why(r) -> str:
    """One line: the engine's view of the receiving store for this line."""
    if pd.isna(r.get("to_ros")):
        return ""
    return f"store has {int(r['to_stock'] or 0)}, sells {float(r['to_ros']):.1f}/day"


FLOW = [("auto", f"Pushed by {ENGINE}", COBALT, True), ("alloc_ok", "Approved by allocators", "#7C9BF7", True),
        ("mgr_ok", "Approved by you", SILVER, True), ("with_alloc", "With allocators", PEACH, False),
        ("wait_mgr", "Waiting for you", COPPER, False), ("rejected", "Rejected", "rgba(233,239,239,0.30)", False)]


def _flow_buckets(fl: pd.DataFrame, rv: pd.DataFrame) -> dict:
    """Proposed qty split by where it stands. Review lines are counted at their proposed qty; the rest is auto-pushed."""
    st_, mg = rv["status"].fillna(""), rv["mgr_decision"].fillna("")
    q = rv["proposed_qty"].fillna(0)
    b = {"auto": float(fl["qty"].sum() - fl["review_qty"].sum()),
         "with_alloc": float(q[(st_ == "") | (mg == "SENT_BACK")].sum()),
         "alloc_ok": float(q[st_ == "APPROVED"].sum()),
         "wait_mgr": float(q[st_.isin(["CHANGED", "REJECTED"]) & (mg == "")].sum()),
         "mgr_ok": float(q[(st_ == "CHANGED") & mg.isin(["APPROVED", "KEPT"]) | (st_ == "REJECTED") & (mg == "KEPT")].sum()),
         "rejected": float(q[(st_ == "REJECTED") & (mg == "APPROVED")].sum())}
    b["total"] = float(fl["qty"].sum())
    b["ready"] = b["auto"] + b["alloc_ok"] + b["mgr_ok"]
    return b


def _kpi_row(p, cards):
    k = st.columns(len(cards), gap="small")
    for c, (lbl, val, sub, col) in zip(k, cards):
        c.markdown(f"<div class='wb-glass' style='padding:14px 16px;margin-top:12px;min-height:136px;'>"
                   f"<div class='wb-eyebrow' style='font-size:11px;color:{PEACH};'>{lbl}</div>"
                   f"<div class='wb-num' style='font-size:26px;font-weight:700;margin-top:6px;'>{val}</div>"
                   f"<div style='height:4px;width:40px;border-radius:2px;background:{col};margin:6px 0;'></div>"
                   f"<div style='font-size:12px;color:{p['muted']};line-height:1.4;'>{sub}</div></div>", unsafe_allow_html=True)


FRESH = [("In season", COBALT), ("Season −1", "#7C9BF7"), ("Season −2", PEACH), ("Season −3", "#D98A6E"),
         ("Older", COPPER), ("Next season", SILVER), ("Core / no season", "rgba(233,239,239,0.30)")]
DIVS = ["FOOTWEAR", "APPAREL", "ACCESSORIES", "EQUIPMENT"]


def _season_now():
    t = pd.Timestamp.today()
    return t.year, (t.month - 1) // 3                    # SPRG Jan-Mar, SUMR Apr-Jun, FALL Jul-Sep, HOLI Oct-Dec


def _fresh_bucket(yr, seas, now) -> str:
    i = w.SEASON_IDX.get(str(seas or "").upper())
    try:
        y = int(float(yr))
    except (TypeError, ValueError):
        return "Core / no season"
    if i is None:
        return "Core / no season"
    d = (now[0] * 4 + now[1]) - (y * 4 + i)
    return "Next season" if d < 0 else "In season" if d == 0 else f"Season −{d}" if d <= 3 else "Older"


def _fresh_panel(p, fr, division):
    now = _season_now()
    cur = f"{['Spring', 'Summer', 'Fall', 'Holiday'][now[1]]} {str(now[0])[2:]}"
    fr = fr.assign(b=[_fresh_bucket(y, sz, now) for y, sz in zip(fr["yr"], fr["seas"])])
    groups = [(d.title(), fr[fr["division"] == d]) for d in DIVS if (fr["division"] == d).any()] if division is None else []
    groups.append(("Total" if division is None else division.title(), fr))
    rows = ""
    for lbl, g in groups:
        t = g.groupby("b")["qty"].sum()
        tot = float(t.sum() or 1)
        segs = "".join(f"<div title='{n}: {_fmt(t.get(n, 0))} qty ({t.get(n, 0) / tot:.0%})' style='width:{t.get(n, 0) / tot * 100:.2f}%;"
                       f"background:{col};display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:700;"
                       f"color:{SAPPHIRE if col in (SILVER, PEACH, '#7C9BF7') else WHITE};'>{f'{t.get(n, 0) / tot:.0%}' if t.get(n, 0) / tot >= 0.07 else ''}</div>"
                       for n, col in FRESH if t.get(n, 0) > 0)
        fresh = (t.get("In season", 0) + t.get("Season −1", 0)) / tot
        bold = "font-weight:700;" if lbl == "Total" or division else ""
        rows += (f"<div style='display:grid;grid-template-columns:110px 90px minmax(0,520px) auto;gap:14px;align-items:center;margin:8px 0;{bold}'>"
                 f"<span style='font-size:14px;'>{lbl}</span><span class='wb-num' style='font-size:14px;text-align:right;'>{_fmt(tot)} qty</span>"
                 f"<div style='display:flex;height:22px;border-radius:7px;overflow:hidden;background:rgba(255,255,255,0.06);'>{segs}</div>"
                 f"<span style='font-size:13px;'>in season or −1 <b>{fresh:.0%}</b></span></div>")
    legend = "".join(f"<span style='margin-right:16px;font-size:12px;white-space:nowrap;'><span style='display:inline-block;width:10px;height:10px;"
                     f"border-radius:2px;background:{col};margin-right:6px;'></span>{n}</span>" for n, col in FRESH)
    st.markdown(f"<div class='wb-glass' style='padding:12px 20px;margin-top:12px;'>"
                f"<div class='wb-eyebrow' style='font-size:11px;color:{PEACH};'>Store freshness · share of store stock qty by season · "
                f"in season = {cur}</div>{rows}<div style='margin-top:6px;'>{legend}</div></div>", unsafe_allow_html=True)


def _flow_panel(p, fl, rv, sent):
    rows = ""
    for mt, lbl in [("DC_TRANSFER", "DC transfer"), ("IBT", "IBT"), (None, "Total")]:
        f_ = fl if mt is None else fl[fl["movement_type"] == mt]
        r_ = rv if mt is None else rv[rv["movement_type"] == mt]
        sn = sent if mt is None or sent.empty else sent[sent["movement_type"] == mt]
        b = _flow_buckets(f_, r_)
        tot = b["total"] or 1
        segs = "".join(
            f"<div title='{html.escape(str(name), quote=True)}: {_fmt(b[k])} qty ({b[k] / tot:.0%})' style='width:{b[k] / tot * 100:.2f}%;background:{col};display:flex;"
            f"align-items:center;justify-content:center;font-size:11px;font-weight:700;color:{SAPPHIRE if col in (SILVER, PEACH, '#7C9BF7') else WHITE};'>"
            f"{f'{b[k] / tot:.0%}' if b[k] / tot >= 0.07 else ''}</div>" for k, name, col, _ in FLOW if b[k] > 0)
        bold = "font-weight:700;" if mt is None else ""
        rows += (f"<div style='display:grid;grid-template-columns:110px 90px minmax(0,520px) auto;gap:14px;align-items:center;margin:8px 0;{bold}'>"
                 f"<span style='font-size:14px;'>{lbl}</span><span class='wb-num' style='font-size:14px;text-align:right;'>{_fmt(b['total'])} qty</span>"
                 f"<div style='display:flex;height:22px;border-radius:7px;overflow:hidden;background:rgba(255,255,255,0.06);'>{segs}</div>"
                 f"<span style='font-size:13px;'>ready <b>{_fmt(b['ready'])}</b> · sent <b>{_fmt(sn['qty'].sum() if len(sn) else 0)}</b></span></div>")
    legend = "".join(f"<span style='margin-right:16px;font-size:12px;white-space:nowrap;'><span style='display:inline-block;width:10px;height:10px;"
                     f"border-radius:2px;background:{col};margin-right:6px;'></span>{name}</span>" for _, name, col, _ in FLOW)
    st.markdown(f"<div class='wb-glass' style='padding:12px 20px;margin-top:12px;'>"
                f"<div class='wb-eyebrow' style='font-size:11px;color:{PEACH};'>Where today's proposed qty stands</div>{rows}"
                f"<div style='margin-top:6px;'>{legend}</div>"
                f"<div style='font-size:12px;color:{p['muted']};margin-top:4px;'>Ready = pushed by {ENGINE} + approved; it goes to SAP "
                f"when the allocator sends (by {w.CUTOFF}). Shares are of {ENGINE}'s proposed qty.</div></div>", unsafe_allow_html=True)


@_live
def _approvals(p, rid, user, country):
    """Line manager: what needs a decision, what it costs, and how the team is doing. Store filter = any store."""
    ver = _ver()
    prefix = "wb_mgr"
    run = _run(ver)
    q, names, scope, q_dc, q_ibt, sent, fl = _par((_mgr, rid, ver), (_names, ver), (_scope, ver), (_queue, rid, "DC_TRANSFER", ver),
                                                  (_queue, rid, "IBT", ver), (_sends, rid, ver), (_flow, rid, ver))
    _par((_pv, rid, ver), (_fresh, ver))
    pv = _pv(rid, ver)
    fr = _fresh(ver)
    rv = pd.concat([q_dc, q_ibt], ignore_index=True)                    # every line that needs a person today
    if country:
        sc = scope["stores"]
        cs = set(sc.loc[sc["country"].map(lambda c: w.country_codes([c])[0]) == country, "store_code"].astype(str))
        inc = lambda df: df[df["to_site"].astype(str).isin(cs)] if len(df) else df
        q, rv, sent, fl, pv = inc(q), inc(rv), inc(sent), inc(fl), inc(pv)

    # store filter: lines into or out of the store
    stores = sorted(set(q["to_site"].astype(str)) | set(q["from_site"].astype(str)) | set(rv["to_site"].astype(str)))
    f = st.columns([2.0, 1.45, 3.9, 2.6], vertical_alignment="center")
    store = f[0].selectbox("Store", ["All stores"] + stores, key="wb_mgr_store", label_visibility="collapsed",
                           format_func=lambda x: x if x == "All stores" else _store(x, names), on_change=_cb_reset_page, args=(prefix,))
    show = f[1].segmented_control("Show", ["To decide", "All"], default="To decide", key="wb_mgr_show",
                                  label_visibility="collapsed", on_change=_cb_reset_page, args=(prefix,)) or "To decide"
    division = f[2].segmented_control("Division", ["All"] + DIVS, default="All", key="wb_mgr_div", label_visibility="collapsed",
                                      format_func=lambda d: "All divisions" if d == "All" else d.title(),
                                      on_change=_cb_reset_page, args=(prefix,)) or "All"
    division = None if division == "All" else division
    f[3].markdown(f"<div style='text-align:right;font-size:12px;color:{p['muted']};'>Run {pd.to_datetime(run.get('run_ts')):%d-%b} · "
                  f"stock {pd.to_datetime(run.get('as_of_date')):%d-%b} · decide by <b style='color:{PEACH};'>{w.MANAGER_BY}</b>"
                  f" · cut-off {w.CUTOFF}</div>", unsafe_allow_html=True)
    if store != "All stores":
        at = lambda df: df[(df["to_site"].astype(str) == store) | (df["from_site"].astype(str) == store)] if len(df) else df
        q, rv, sent, fl, pv = at(q), at(rv), at(sent), at(fl), at(pv)
        fr = fr[fr["store"].astype(str) == store]
    elif country:
        fr = fr[fr["store"].astype(str).isin(cs)]
    if division:
        if len(sent):
            sent = sent.merge(pv[["movement_type", "line_key", "division"]], on=["movement_type", "line_key"], how="left")
        dv = lambda df: df[df["division"].astype(str).str.upper() == division] if len(df) and "division" in df.columns else df
        q, rv, sent, fl, pv, fr = dv(q), dv(rv), dv(sent), dv(fl), dv(pv), dv(fr)
    _howto("mgr")
    _flash_box()

    todo = q[q["mgr_decision"].isna()] if len(q) else q
    loss = float(todo["impact_aed"].clip(upper=0).sum()) if len(todo) else 0.0
    gain = float(todo["impact_aed"].clip(lower=0).sum()) if len(todo) else 0.0
    dec = rv[rv["status"].notna()] if len(rv) else rv
    pct = len(dec) / len(rv) if len(rv) else 0
    n_al = todo["decided_by"].nunique() if len(todo) else 0
    kinds = todo["status"].value_counts() if len(todo) else pd.Series(dtype=int)
    top = todo.loc[todo["impact_aed"].idxmin()] if len(todo) and todo["impact_aed"].min() < 0 else None

    # summary: three lines at most
    lines = [f"<b>{len(todo):,} calls from {n_al} allocator{'' if n_al == 1 else 's'} need you by {w.MANAGER_BY}</b>: "
             + ", ".join(f"{int(kinds.get(k, 0))} {lbl}{'' if kinds.get(k, 0) == 1 else 's'}"
                         for k, lbl in [("CHANGED", "qty change"), ("REJECTED", "rejection"), ("ADDED", "addition")] if kinds.get(k, 0))
             if len(todo) else "<b>Nothing waiting for you.</b>"]
    if len(todo):
        lines.append(f"Approving them as they are gives up <b style='color:{PEACH};'>AED {_amt(abs(loss))}</b> of 3-week sales vs "
                     f"{ENGINE}'s proposal" + (f" and adds {_aed(gain)}" if gain else "")
                     + (f"; the biggest is {str(top['name'] or top['article']).title()} into {_store(top['to_site'], names)} "
                        f"(AED {_amt(-top['impact_aed'])})." if top is not None else "."))
    fb = _flow_buckets(fl, rv)
    tq = fb["total"] or 1
    sh = lambda x: "<1%" if 0 < x / tq < 0.005 else f"{x / tq:.0%}"
    lines.append(f"{ENGINE} pushed <b>{sh(fb['auto'])}</b> of today's {_fmt(fb['total'])} qty without review; "
                 f"<b>{sh(fb['with_alloc'])}</b> is with allocators and <b>{sh(fb['wait_mgr'])}</b> waits for you · "
                 f"<b>{_fmt(sent['qty'].sum() if len(sent) else 0)} qty</b> sent to SAP.")
    st.markdown(f"<div class='wb-glass' style='padding:14px 20px;font-size:15px;line-height:1.7;margin-top:4px;'>"
                + "<br>".join(lines) + "</div>", unsafe_allow_html=True)

    def _context():     # drawn after the decision list: the list is the job, the charts are background
        _flow_panel(p, fl, rv, sent)
        top_, zero_ = pv[pv["top_rank"].notna()], pv[pv["zero_seller"]]
        _kpi_row(p, [
            ("Waiting for you", f"{len(todo):,}", f"{todo['article'].nunique() if len(todo) else 0} SKUs · "
             f"{_fmt(todo['proposed_qty'].sum() if len(todo) else 0)} → {_fmt(todo['qty'].sum() if len(todo) else 0)} qty", PEACH),
            ("Sales given up", f"AED {_amt(abs(loss))}", f"next 3 weeks, if the waiting calls are approved as they are", COPPER),
            ("Top sellers", f"AED {_amt(top_['exp_aed'].sum())}", f"at risk if not actioned · {_fmt(top_['qty'].sum())} qty of the "
             f"receiving store's top {w.TOP_N} styles", COPPER),
            ("Zero sellers", f"AED {_amt(zero_['cost_aed'].sum())}", f"stock at cost leaving stores that sold none · "
             f"AED {_amt(zero_['exp_aed'].sum())} sales where it lands", PEACH),
            ("All proposals", f"AED {_amt(pv['exp_aed'].sum())}", f"expected sales in 3 weeks from {_fmt(pv['qty'].sum())} qty", COBALT)])
        _fresh_panel(p, fr, division)

    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
    v = (todo if show == "To decide" else q).reset_index(drop=True)
    if v.empty:
        _note(f"All {len(q):,} call{'' if len(q) == 1 else 's'} decided. Choose All to see them." if len(q) and show == "To decide"
              else "Nothing has come to you" + (" for this store." if store != "All stores" else " for this run yet."))
    else:
        pg, pages = _pager(prefix, len(v))
        page = v.iloc[pg * PAGE_SIZE:(pg + 1) * PAGE_SIZE]
        selset = _sel(prefix)
        chosen = v[v["kid"].isin(selset)]
        with st.container(key="wb_mbulk"):
            b = st.columns([1.3, 2.6, 1.2, 1.4, 1.3, 0.9], vertical_alignment="center")
            page_kids = page["kid"].tolist()
            all_on = bool(page_kids) and all(k_ in selset for k_ in page_kids)
            b[0].button("Unselect page" if all_on else "Select page", key=f"{prefix}_selpg", width="stretch",
                        on_click=_cb_select, args=(prefix, page_kids, not all_on))
            b[1].markdown(f"**{len(chosen)} selected**" + (f" · {_aed(chosen['impact_aed'].sum())} impact" if len(chosen) else ""))
            b[2].button("Approve", type="primary", key=f"{prefix}_ok", disabled=chosen.empty, width="stretch",
                        on_click=_cb_mgr, args=(rid, chosen, "APPROVED", None, user, prefix))
            b[3].button("Keep proposal", key=f"{prefix}_keep", disabled=chosen.empty, width="stretch",
                        on_click=_cb_mgr, args=(rid, chosen, "KEPT", None, user, prefix))
            with b[4].popover("Send back", disabled=chosen.empty, width="stretch"):
                st.text_input("Note to the allocator", key=f"{prefix}_note")
                st.button("Send back with note", key=f"{prefix}_back", type="primary",
                          on_click=_cb_mgr, args=(rid, chosen, "SENT_BACK", f"{prefix}_note", user, prefix))
            b[5].button("Clear", key=f"{prefix}_clr", on_click=_cb_clear, args=(prefix,), width="stretch", disabled=chosen.empty)
        W = [0.35, 2.4, 2.3, 1.15, 3.0, 0.85, 3.6]
        hdr = st.columns(W)
        for c, t in zip(hdr[1:], ["Article", "From → to", "Qty", "Why", "Impact", ""]):
            c.markdown(f"<span class='wb-h'>{t}</span>", unsafe_allow_html=True)
        for _, r in page.iterrows():
            kid = r["kid"]
            with st.container(key=f"wbrow_{kid}"):
                c = st.columns(W, vertical_alignment="center")
                _checkbox(c[0], prefix, kid, f"Select {r['article']}")
                c[1].markdown(_item(r["name"], r["article"], r["size"]) + _valtag(r), unsafe_allow_html=True)
                c[2].markdown(_route(r["from_site"], r["to_site"], names), unsafe_allow_html=True)
                call = {"CHANGED": f"{int(r['proposed_qty'])} → <b style='color:{PEACH};font-size:16px;'>{int(r['qty'])}</b>",
                        "REJECTED": f"{int(r['proposed_qty'])} → <b style='color:{PEACH};'>0</b>",
                        "ADDED": f"<b style='font-size:16px;'>+{int(r['qty'])}</b>"}.get(r["status"], "")
                c[3].markdown(f"<span style='font-size:13px;'>{call}</span><br><span style='font-size:11px;opacity:.7;'>"
                              f"{ {'CHANGED': 'changed', 'REJECTED': 'rejected', 'ADDED': 'added'}.get(r['status'], '')} · "
                              f"{ {'DC_TRANSFER': 'DC', 'IBT': 'IBT', 'FIRST_ALLOCATION': 'Pack'}.get(r['movement_type'], '')}</span>",
                              unsafe_allow_html=True)
                eng = _engine_why(r)
                c[4].markdown(f"<div style='font-size:13px;line-height:1.35;'><b>{_short(r['decided_by'])}:</b> {r['reason'] or '—'}"
                              + (f"<br><span style='opacity:.7;font-size:12px;'>{ENGINE}: {eng}</span>" if eng else "")
                              + "</div>", unsafe_allow_html=True)
                im = float(r["impact_aed"] or 0)
                c[5].markdown(f"<b class='wb-num' style='font-size:14px;color:{PEACH if im < 0 else WHITE};' title='AED {im:,.0f}'>"
                              f"{'−' if im < 0 else '+' if im > 0 else ''}{_amt(abs(im))}</b>", unsafe_allow_html=True)
                row = pd.DataFrame([r])
                if pd.isna(r["mgr_decision"]):
                    a = c[6].columns(3)
                    a[0].button("Approve", key=f"m_ok_{kid}", type="primary", width="stretch",
                                on_click=_cb_mgr, args=(rid, row, "APPROVED", None, user, prefix))
                    a[1].button("Keep", key=f"m_kp_{kid}", width="stretch", help=f"Send {ENGINE}'s proposed qty",
                                on_click=_cb_mgr, args=(rid, row, "KEPT", None, user, prefix))
                    with a[2].popover("Back", width="stretch"):
                        st.text_input("Note to the allocator", key=f"m_nt_{kid}")
                        st.button("Send back", key=f"m_bk_{kid}", type="primary",
                                  on_click=_cb_mgr, args=(rid, row, "SENT_BACK", f"m_nt_{kid}", user, prefix))
                else:
                    lab = {"APPROVED": ("Approved", "ok"), "KEPT": ("Kept proposal", "info"),
                           "SENT_BACK": ("Sent back", "bad")}.get(r["mgr_decision"], (r["mgr_decision"], "muted"))
                    c[6].markdown(_chip(*lab), unsafe_allow_html=True)
        _pager_row(prefix, len(v), pg, pages)
    _context()

    # team: one row per allocator
    if len(dec):
        st.markdown("<div style='height:12px'></div><div style='font-size:18px;font-weight:700;'>Team</div>", unsafe_allow_html=True)
        g = dec.assign(asis=(dec["status"] == "APPROVED") & (dec["decided_qty"].fillna(dec["proposed_qty"]) == dec["proposed_qty"]))
        tm = g.groupby("decided_by").agg(n=("status", "size"), asis=("asis", "sum"),
                                         chg=("status", lambda x: (x == "CHANGED").sum()),
                                         rej=("status", lambda x: (x == "REJECTED").sum()),
                                         why=("reason", lambda x: x.dropna().value_counts().index[0] if x.notna().any() else "—"))
        tm = tm.sort_values("n", ascending=False)
        rows_html = "".join(
            f"<tr><td><b>{_short(a)}</b></td><td>{int(t['n']):,}</td><td>{t['asis'] / t['n']:.0%}</td><td>{int(t['chg'])}</td>"
            f"<td>{int(t['rej'])}</td><td style='color:{p['muted']};'>{t['why']}</td></tr>" for a, t in tm.iterrows())
        st.markdown(f"<div class='wb-glass' style='padding:8px 18px;'><table class='wb-tm'><thead><tr><th>Allocator</th><th>Decided</th>"
                    f"<th>As proposed</th><th>Changed</th><th>Rejected</th><th>Top reason</th></tr></thead><tbody>{rows_html}"
                    f"</tbody></table></div>", unsafe_allow_html=True)


# ---------- RETURN TO DC (validation point 5) ----------
@st.cache_data(ttl=300, show_spinner=False)
def _ret_lines(rid, ver):
    return w.return_lines(rid)


def _cb_ret(rid, rows, status, user):
    reason = ss.get("wb_ret_reason") if status == "REJECTED" else None
    if status == "REJECTED" and not reason:
        _flash("Pick a reason first.")
        return
    w.save_decisions(rid, rows, status, reason, user)
    _flash(f"{len(rows):,} line{'' if len(rows) == 1 else 's'} · {int(rows['proposed_qty'].sum()):,} qty "
           f"{'approved for return' if status == 'APPROVED' else 'kept in store'}.")
    ss.pop("wb_ret_edit", None)
    _bump()


def _returns(p, rid, user):
    """Stock no store took at a store left with a cut run of a style it no longer sells. Approve -> APO upload file;
    reject -> it stays in store. No manager step: a return is a store-level housekeeping call."""
    ver = _ver()
    df, names = _ret_lines(rid, ver), _names(ver)
    _h1("", "Stock that gave in this run and is left as a cut size run of a style the store no longer sells — what no "
            "other store took. Approve to return it to the country DC (APO file below); reject to keep it in store.")
    if df.empty:
        _note("No return-to-DC lines for this run.")
        return
    open_ = df[df["status"].isna()]
    appr = df[df["status"] == "APPROVED"]
    k = st.columns(3)
    for c, (lab, d) in zip(k, [("To review", open_), ("Approved for return", appr),
                               ("Kept in store", df[df["status"] == "REJECTED"])]):
        c.markdown(f"<div style='background:{p['card']};border:1px solid {p['line']};border-radius:12px;padding:12px 16px;'>"
                   f"<div style='font-size:12px;color:{p['muted']};letter-spacing:.06em;'>{lab.upper()}</div>"
                   f"<div style='font-size:22px;font-weight:700;'>{_fmt(d['proposed_qty'].sum())} qty</div>"
                   f"<div style='font-size:13px;color:{p['muted']};'>{len(d):,} lines · AED {_k(d['value_aed'].sum())} at cost</div>"
                   f"</div>", unsafe_allow_html=True)
    f = st.columns([2, 3], vertical_alignment="bottom")
    stores = sorted(open_["from_site"].unique().tolist())
    pick = f[0].selectbox("Store", ["All stores"] + stores, key="wb_ret_store",
                          format_func=lambda c: c if c == "All stores" else _store(c, names))
    v = open_ if pick == "All stores" else open_[open_["from_site"] == pick]
    if v.empty:
        _note("Nothing left to review here.")
    else:
        show = v[["from_site", "style_name", "parent_article", "article", "size", "proposed_qty", "value_aed",
                  "key_sizes_left", "to_site"]].copy()
        show.insert(0, "pick", False)
        ed = st.data_editor(
            show, key="wb_ret_edit", hide_index=True, width="stretch", height=min(420, 38 + 35 * len(show)),
            disabled=[c for c in show.columns if c != "pick"],
            column_config={"pick": st.column_config.CheckboxColumn("Select"), "from_site": "Store", "style_name": "Style",
                           "parent_article": "Style code", "article": "Article", "size": "Size",
                           "proposed_qty": st.column_config.NumberColumn("Qty", format="%d"),
                           "value_aed": st.column_config.NumberColumn("AED at cost", format="%.0f"),
                           "key_sizes_left": st.column_config.NumberColumn("Key sizes left", format="%d"),
                           "to_site": "Return to DC"})
        sel = v.loc[ed["pick"].values] if len(ed) else v.iloc[0:0]
        rows = sel if len(sel) else v
        lab = f"{len(rows):,} selected" if len(sel) else f"all {len(rows):,} shown"
        b = st.columns([1.4, 1.4, 2], vertical_alignment="bottom")
        b[0].button(f"Approve return · {lab}", type="primary", width="stretch",
                    on_click=_cb_ret, args=(rid, rows, "APPROVED", user))
        b[2].selectbox("Reason to keep", [None] + REASONS, key="wb_ret_reason", placeholder="Reason to keep in store",
                       label_visibility="collapsed")
        b[1].button(f"Keep in store · {lab}", width="stretch", on_click=_cb_ret, args=(rid, rows, "REJECTED", user))
    st.markdown("##### APO file · approved returns")
    apo = w.apo_file(rid) if len(appr) else pd.DataFrame()
    if apo.empty:
        _note("No approved returns yet.", kind="warn")
    else:
        st.download_button(f"Download APO file · {int(apo['qty'].sum()):,} qty · {apo['store'].nunique()} stores",
                           dbio.to_csv_bytes(apo), file_name=f"apo_return_to_dc_{rid}.csv", mime="text/csv", type="primary")


# ---------- SENT TO SAP ----------
def _saplog(p, rid):
    ver = _ver()
    runs, names, _, _ = _par((_sent_runs, ver), (_names, ver), (_sends, rid, ver), (_not_sent, rid, ver))
    opts = [rid] + [r for r in runs["run_id"].tolist() if r != rid] if len(runs) else [rid]
    top = st.columns([3, 2], vertical_alignment="bottom")
    with top[0]:
        _h1("", "Every transfer keeps its run ID, decision and approver. SAP confirmation feed not connected "
                           "yet: status shows Sent until SAP returns order numbers.")
    pick = top[1].selectbox("Run", opts, key="wb_sap_run", format_func=lambda r: f"Run {r}" + (" · latest" if r == rid else ""))
    s = _sends(pick, ver)
    ns = _not_sent(pick, ver)
    if s.empty:
        _note("Nothing sent to SAP for this run yet. The allocator sends from Today.")
    else:
        bt = s.groupby("movement_type").agg(skus=("article", "nunique"), qty=("qty", "sum")).reindex(w.TYPES).fillna(0)
        mx = max(1.0, float(bt["qty"].max()))
        rows = "".join(
            f"<div style='display:grid;grid-template-columns:130px 1fr 190px;gap:8px;align-items:center;font-size:13px;margin:6px 0;'>"
            f"<b>{w.TYPE_LABEL[mt]}</b>{_bar([(r['qty'] / mx, BLUE)], height=12)}"
            f"<span style='text-align:right;color:{p['muted']};'><b style='color:{p['text']};'>{int(r['qty']):,}</b> qty · "
            f"{int(r['skus']):,} SKUs{' (on DC receipt)' if mt == 'FIRST_ALLOCATION' else ''}</span></div>"
            for mt, r in bt.iterrows())
        c = st.columns([1.4, 1])
        c[0].markdown(f"<div style='background:{p['card']};border:1px solid {p['line']};border-radius:12px;padding:14px 18px;'>"
                      f"<div style='font-size:26px;font-weight:700;'>{int(s['qty'].sum()):,} <span style='font-size:13px;"
                      f"font-weight:400;color:{p['muted']};'>qty · {s['article'].nunique():,} SKUs</span></div>{rows}</div>",
                      unsafe_allow_html=True)
        sends = s.groupby("send_id").agg(at=("sent_at", "min"), by=("sent_by", "first"), skus=("article", "nunique"),
                                         qty=("qty", "sum")).reset_index().sort_values("at")
        steps = "".join(f"<div style='font-size:13px;margin:4px 0;'><b>{str(r['at'])[11:16]}</b> · {str(r['by']).split('@')[0]} sent "
                        f"{int(r['qty']):,} qty · {int(r['skus']):,} SKUs · {r['send_id']}</div>"
                        for _, r in sends.iterrows())
        c[1].markdown(f"<div style='background:{p['card']};border:1px solid {p['line']};border-radius:12px;padding:14px 18px;'>"
                      f"<div style='font-size:12px;font-weight:700;letter-spacing:.06em;color:{p['muted']};'>TRACE · RUN {pick}</div>"
                      f"{steps}<div style='font-size:13px;margin:4px 0;color:{p['muted']};'>{len(ns)} not sent (below)</div></div>",
                      unsafe_allow_html=True)
        f = st.columns([1.5, 3, 1.6], vertical_alignment="center")
        typ = f[0].selectbox("Type", ["All types"] + [w.TYPE_LABEL[t] for t in w.TYPES], key="wb_sap_type",
                             label_visibility="collapsed")
        find = f[1].text_input("Find", placeholder="Find article or store", key="wb_sap_find", label_visibility="collapsed")
        v = s if typ == "All types" else s[s["movement_type"].map(w.TYPE_LABEL) == typ]
        if find:
            t = find.upper()
            v = v[v["article"].astype(str).str.upper().str.contains(t) | v["from_site"].astype(str).str.contains(t)
                  | v["to_site"].astype(str).str.contains(t)]
        exp = v.assign(movement_type=v["movement_type"].map(w.TYPE_LABEL))
        f[2].download_button(f"Audit CSV · {exp['qty'].sum():,.0f} qty", dbio.to_csv_bytes(exp),
                             file_name=f"sap_transfers_{pick}.csv", mime="text/csv", width="stretch")
        try:        # every send of this run in the business SAP order upload layout
            su = _sap_upload_run(pick, ver)
            st.download_button(f"Download SAP order upload file · {int(su['Quantity'].sum()):,} qty · {len(su):,} lines",
                               w.sap_upload_xlsx(su), file_name=f"SAP_order_upload_{pick}.xlsx", type="primary",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                               icon=":material/download:", key="wb_sapfile_run")
        except Exception as e:
            st.caption(f"SAP order upload file not available: {e}")
        routes = (v.groupby(["movement_type", "from_site", "to_site"])
                  .agg(skus=("article", "nunique"), qty=("qty", "sum")).reset_index().sort_values("qty", ascending=False))
        st.markdown(f"##### By route · one SAP order per route · top {min(25, len(routes))} of {len(routes):,}")
        rmx = max(1.0, float(routes["qty"].max())) if len(routes) else 1.0
        html = "".join(
            f"<div style='display:grid;grid-template-columns:110px 1.4fr 1.4fr 1fr 150px 160px;gap:10px;align-items:center;"
            f"padding:8px 4px;border-bottom:1px solid {p['row']};font-size:13px;'>"
            f"{_chip(w.TYPE_LABEL[r['movement_type']], 'muted')}<span style='opacity:.8;'>{_store(r['from_site'], names)}</span>"
            f"<b>→ {_store(r['to_site'], names)}</b>{_bar([(r['qty'] / rmx, BLUE)], height=10)}"
            f"<span style='text-align:right;'><b>{int(r['qty']):,}</b> qty · {int(r['skus']):,} SKUs</span>"
            f"<span style='text-align:right;'>{_chip('Sent · awaiting SAP', 'info')}</span></div>"
            for _, r in routes.head(25).iterrows())
        st.markdown(f"<div style='background:{p['card']};border:1px solid {p['line']};border-radius:12px;padding:4px 14px;'>{html}</div>",
                    unsafe_allow_html=True)
    if len(ns):
        st.markdown("##### Not sent")
        html = ""
        for _, r in ns.head(50).iterrows():
            back = r["mgr_decision"] == "SENT_BACK"
            lab = "Sent back" if back else {"REJECTED": "Rejected", "CHANGED": "Waiting for manager",
                                            "ADDED": "Waiting for manager"}.get(r["status"], r["status"])
            kind = "bad" if back or r["status"] == "REJECTED" else "todo"
            html += (f"<div style='display:grid;grid-template-columns:110px 1.6fr 2fr 80px 1.6fr 1.8fr;gap:10px;align-items:center;"
                     f"padding:8px 4px;border-bottom:1px solid {p['row']};font-size:13px;'>"
                     f"{_chip(w.TYPE_LABEL.get(r['movement_type'], r['movement_type']), 'muted')}<span><b>{r['article']}</b> · {r['size']}</span>"
                     f"<span>{_store(r['from_site'], names)} → {_store(r['to_site'], names)}</span><span>{_fmt(r['proposed_qty'])} qty</span>"
                     f"{_chip(lab, kind)}<span style='opacity:.8;'>{r['reason'] or ''} {('· ' + r['mgr_note']) if r['mgr_note'] else ''}</span></div>")
        st.markdown(f"<div style='background:{p['card']};border:1px solid {p['line']};border-radius:12px;padding:4px 14px;'>{html}</div>",
                    unsafe_allow_html=True)


# ---------- EXECUTIVE · IMPACT ----------
@st.cache_data(ttl=3600, show_spinner=False)
def _exec(rid, _v):
    """KPIs, opportunities by idea x hierarchy, re-buy signal, today's moves by lever x hierarchy."""
    return tuple(_par((w.exec_kpis, rid), (w.exec_opportunities,), (w.rebuy_signal,), (w.exec_moves, rid)))


def _aed(v) -> str:
    v = float(v or 0)
    return f"AED {v / 1e6:.1f}M" if abs(v) >= 1e6 else f"AED {v / 1e3:.0f}K"


IDEAS = {
    "MARKDOWN": ("Drop price", "Styles with no sale anywhere in the country for 90 days, sitting in stores",
                 "30% off · 30% sells in 3 weeks", "Merchandising"),
    "ALLOCATE": ("Allocate to stores", "Fresh stock at the DC (received in the last 90 days) that no Nike store holds or has sold yet",
                 "full price · 15% sells in 3 weeks", "Allocation"),
    "LIQUIDATE": ("Liquidate", "DC stock from 2025 or older, or 90+ days at the DC with no sale anywhere: outlets, clearance, off-price",
                  "50% off · 30% sells in 3 weeks", "Merchandising · Off-price"),
    "REPLENISH": ("Replenish", "Sold in Nike stores this half, now out of stock there, still at the DC",
                  "full price · 19% sells in 3 weeks", "Allocation"),
}


@st.cache_data(ttl=3600, show_spinner=False)
def _universe_data(_v):
    return w.exec_universe()


@st.cache_data(ttl=3600, show_spinner=False)
def _alloc(codes, _v):
    return w.exec_allocation(list(codes))


def _launch_txt(a) -> str:
    return " · ".join(f"{_k(r['skus'])} SKUs {r['launch']:%b %Y}" for _, r in a.iterrows()) if len(a) else "none"


def _launch_label(a) -> str:
    """The launch months that carry opening-pack qty (1%+), e.g. 'Jan–Mar 2027'; packs of articles already launched go now."""
    m = a.loc[a["qty"] >= 0.01 * a["qty"].sum(), "launch"] if len(a) else []
    if not len(m):
        return "season start"
    lo, hi = m.min(), m.max()
    return f"{hi:%b %Y}" if lo == hi else f"{lo:%b}–{hi:%b %Y}" if lo.year == hi.year else f"{lo:%b %Y}–{hi:%b %Y}"


def _season_start(r) -> str:
    m = w.SEASON_START.get(str(r.get("seas") or ""))
    return f"1 {pd.Timestamp(int(float(r['yr'])), m, 1):%b %Y}" if m and r.get("yr") else "—"


SEASONS = [("2025 or older", COPPER), ("2026", COBALT), ("Spring 2027 · new", PEACH), ("No season", "rgba(233,239,239,0.35)")]
GRADE_ORDER = ["BEACON", "JORDAN", "A+", "A", "B", "C", "NVS"]


def _universe(p, rid, ver, codes):
    """The chairman's starting view: from every Nike SKU on record to what the engine recommends moving."""
    cov, mf, al = _coverage(rid, ver), _master(ver), _alloc(codes, ver)
    t = cov[["with_stock", "evaluated", "with_transfer"]].sum()
    pack_skus = int(al["skus"].sum())
    steps = [("Nike SKUs in the article master", mf.get("master_articles", 0), "every child article ever set up"),
             ("With stock anywhere in GMG", mf.get("stocked_anywhere", 0), "all banners, all locations, today"),
             ("In the Nike network", t["with_stock"], "Nike stores and the DCs that serve them"),
             (f"Evaluated by {ENGINE}", t["evaluated"], "every morning, store × size"),
             ("Recommended to move", t["with_transfer"] + pack_skus,
              f"{_k(t['with_transfer'])} today (IBT + DC transfer) · {_k(pack_skus)} in opening packs at launch")]
    tiles = ""
    for i, (lbl, v, sub) in enumerate(steps):
        prev = steps[i - 1][1] if i else None
        last = i == len(steps) - 1
        share = f"opening packs land {_launch_label(al)}" if last else f"{v / prev:.0%} of previous" if prev else "&nbsp;"
        tiles += (f"<div class='wb-glass' style='flex:1;min-width:0;padding:16px 18px;"
                  f"{'border-color:' + PEACH + ';box-shadow:0 0 28px rgba(177,89,64,0.35);' if last else ''}'>"
                  f"<div class='wb-num' style='font-size:28px;font-weight:700;line-height:1.1;'>{int(v):,}</div>"
                  f"<div style='font-size:14px;font-weight:600;margin-top:6px;'>{lbl}</div>"
                  f"<div style='font-size:12px;color:{p['muted']};margin-top:2px;'>{sub}</div>"
                  f"<div style='font-size:12px;color:{PEACH};margin-top:8px;'>{share}</div></div>")
        if not last:
            tiles += f"<div aria-hidden='true' style='align-self:center;font-size:22px;color:{PEACH};'>›</div>"
    st.markdown("<div style='font-size:22px;font-weight:700;'>The universe we operate in</div>"
                f"<div style='font-size:14px;color:{p['muted']};margin:4px 0 12px 0;'>From every Nike SKU on record to what {ENGINE} "
                f"recommends moving · SKU = article × size</div>"
                f"<div style='display:flex;gap:8px;align-items:stretch;'>{tiles}</div>", unsafe_allow_html=True)


def _network(p, rid, ver, codes):
    """Where the stock sits: the DCs, the stores by country, and how old it is."""
    u, al = _universe_data(ver), _alloc(codes, ver)
    stock, net, dcs = u["stock"], u["network"], u["dcs"]
    st.markdown("<div style='height:32px'></div><div style='font-size:22px;font-weight:700;'>Where the stock sits</div>"
                f"<div style='font-size:14px;color:{p['muted']};margin:4px 0 12px 0;'>Nike-family stock in the DCs and Nike stores "
                "today, at cost</div>", unsafe_allow_html=True)
    c = st.columns([1, 1.25], gap="medium")
    # DCs
    dcq = stock[stock["loc"] == "DC"].groupby("grp").agg(skus=("skus", "sum"), qty=("qty", "sum"), cost=("cost_aed", "sum"))
    dcmeta = dcs.set_index("pool_id")
    names = {"HUB": "UAE hub", "KSA": "KSA DC", "BAH": "Bahrain DC"}
    cc = {k: w.CC_NAME.get(k, k) for k in w.CC_NAME}
    rows = ""
    mx = float(dcq["qty"].max() or 1)
    for pool in ["HUB", "KSA", "BAH"]:
        if pool not in dcq.index:
            continue
        r = dcq.loc[pool]
        serves = ", ".join(cc.get(x.strip(), x.strip()) for x in str(dcmeta.loc[pool, "serves"]).split(","))
        rows += (f"<div style='margin:12px 0;'><div style='display:flex;justify-content:space-between;gap:8px;font-size:14px;'>"
                 f"<span><b>{names.get(pool, pool)}</b> <span style='color:{p['muted']};'>{dcmeta.loc[pool, 'sites']}</span></span>"
                 f"<span class='wb-num'><b>{int(r['qty']):,}</b> qty</span></div>"
                 f"<div style='margin:6px 0 4px 0;'>{_bar([(r['qty'] / mx, COBALT)], height=10)}</div>"
                 f"<div style='display:flex;justify-content:space-between;font-size:12px;color:{p['muted']};'>"
                 f"<span>serves {serves}</span><span>{int(r['skus']):,} SKUs · {_aed(r['cost'])} at cost</span></div></div>")
    tot_dc = dcq.sum()
    c[0].markdown(f"<div class='wb-glass' style='padding:16px 20px;height:100%;'>"
                  f"<div class='wb-eyebrow' style='font-size:11px;'>Distribution centres · Nike stock</div>"
                  f"<div class='wb-num' style='font-size:26px;font-weight:700;margin-top:4px;'>{int(tot_dc['qty']):,} <span style='font-size:14px;font-weight:500;color:{p['muted']};'>qty · {_aed(tot_dc['cost'])} at cost</span></div>"
                  f"{rows}<div style='font-size:12px;color:{p['muted']};'>The hub is shared with SSS; only Nike-family stock is counted.</div></div>",
                  unsafe_allow_html=True)
    # stores by country
    sq = stock[stock["loc"] == "Stores"].groupby("grp").agg(qty=("qty", "sum"), cost=("cost_aed", "sum"))
    nt = net.assign(code=net["country"].map(lambda x: w.country_codes([x])[0])).groupby("code")[["stores", "with_stock"]].sum()
    mx = float(sq["qty"].max() or 1)
    rows = ""
    for code in sq.sort_values("qty", ascending=False).index:
        r = sq.loc[code]
        n = nt.loc[code] if code in nt.index else pd.Series({"stores": 0, "with_stock": 0})
        extra = f" · {int(n['stores'] - n['with_stock'])} without stock" if n["stores"] > n["with_stock"] else ""
        rows += (f"<div style='display:grid;grid-template-columns:88px 72px 1fr 210px;gap:12px;align-items:center;font-size:13px;margin:8px 0;'>"
                 f"<b>{w.CC_NAME.get(code, code)}</b><span style='color:{p['muted']};'>{int(n['stores'])} store{'' if int(n['stores']) == 1 else 's'}</span>"
                 f"{_bar([(r['qty'] / mx, PEACH)], height=10)}"
                 f"<span class='wb-num' style='text-align:right;'><b>{int(r['qty']):,}</b> qty<span style='color:{p['muted']};font-size:12px;'>{extra}</span></span></div>")
    grades = net.groupby("grade")["stores"].sum()
    gtxt = " · ".join(f"{'Outlets (NVS)' if g == 'NVS' else g.title() if g in ('BEACON', 'JORDAN') else g} {int(grades[g])}"
                      for g in GRADE_ORDER if g in grades.index)
    tot_st = sq.sum()
    c[1].markdown(f"<div class='wb-glass' style='padding:16px 20px;height:100%;'>"
                  f"<div class='wb-eyebrow' style='font-size:11px;'>{int(nt['stores'].sum())} Nike stores · {len(nt)} countries</div>"
                  f"<div class='wb-num' style='font-size:26px;font-weight:700;margin-top:4px;'>{int(tot_st['qty']):,} <span style='font-size:14px;font-weight:500;color:{p['muted']};'>qty · {_aed(tot_st['cost'])} at cost</span></div>"
                  f"{rows}<div style='font-size:12px;color:{p['muted']};margin-top:8px;'>{gtxt}</div></div>", unsafe_allow_html=True)

    # age of stock
    st.markdown("<div style='height:16px'></div>", unsafe_allow_html=True)
    ages = ""
    for loc, lbl in [("Stores", "In stores"), ("DC", "In the DCs")]:
        g = stock[stock["loc"] == loc].groupby("season")[["qty", "cost_aed"]].sum()
        tq = float(g["qty"].sum() or 1)
        segs = ""
        for sname, col in SEASONS:
            if sname not in g.index:
                continue
            share = float(g.loc[sname, "qty"]) / tq
            label = f"{share:.0%}" if share >= 0.06 else ""
            ink = WHITE if col in (COPPER, COBALT) else SAPPHIRE
            segs += (f"<div title='{html.escape(str(sname), quote=True)}: {int(g.loc[sname, 'qty']):,} qty' style='width:{share * 100:.2f}%;background:{col};"
                     f"display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:700;color:{ink};'>{label}</div>")
        old = float(g.loc["2025 or older", "cost_aed"]) if "2025 or older" in g.index else 0
        ages += (f"<div style='display:grid;grid-template-columns:110px 1fr 230px;gap:12px;align-items:center;margin:10px 0;'>"
                 f"<b style='font-size:14px;'>{lbl}</b><div style='display:flex;height:28px;border-radius:8px;overflow:hidden;'>{segs}</div>"
                 f"<span style='font-size:13px;color:{p['muted']};text-align:right;'>{int(tq):,} qty · {_aed(old)} is 2025 or older</span></div>")
    legend = " ".join(f"<span style='margin-right:16px;font-size:12px;'><span style='display:inline-block;width:10px;height:10px;border-radius:2px;"
                      f"background:{col};margin-right:6px;'></span>{sname}</span>" for sname, col in SEASONS)
    old_all = float(stock.loc[stock["season"] == "2025 or older", "cost_aed"].sum())
    st.markdown(f"<div class='wb-glass' style='padding:16px 20px;'>"
                f"<div style='display:flex;justify-content:space-between;gap:12px;align-items:baseline;'>"
                f"<div class='wb-eyebrow' style='font-size:11px;'>How old is our stock · share of qty by season year</div>"
                f"<div style='font-size:13px;'><b style='color:{PEACH};'>{_aed(old_all)}</b> at cost is 2025 or older</div></div>"
                f"{ages}<div style='margin-top:6px;'>{legend}</div>"
                f"<div style='font-size:13px;margin-top:10px;'>New for first allocation: <b>{_k(al['skus'].sum())} SKUs · "
                f"{_k(al['qty'].sum())} qty</b> in opening packs ({_launch_txt(al)}); provisional "
                f"until the buy file and launch dates load.</div></div>", unsafe_allow_html=True)


DRILL_ORDER = ["category", "division", "gender", "sport", "ah2", "season"]     # business category first (business converter)


def _levers() -> dict:
    """Drill-down key -> (title, what the AED is)."""
    return {"IBT": ("IBT · 3-week sales", "sales in the next 3 weeks at the receiving stores"),
            "DC_TRANSFER": ("DC transfer · 3-week sales", "sales in the next 3 weeks from stock sent by the DC"),
            "SLOW_FREED": ("Slow stock freed today", "stock at cost moved out of slow and dead stores"),
            "PIPELINE": ("Opportunity pipeline", "3-week revenue, all four ideas"),
            **{i: (IDEAS[i][0], "3-week revenue") for i in IDEAS}}


def _cb_drill(lever):
    ss.wb_drill = lever
    ss.wb_drill_path = []


def _cb_crumb(n):
    ss.wb_drill_path = ss.get("wb_drill_path", [])[:n]


def _drill_frame(lever, mv, og) -> pd.DataFrame:
    if lever in ("IBT", "DC_TRANSFER", "SLOW_FREED"):
        return mv[mv["lever"] == lever].rename(columns={"value_aed": "value"})
    df = og if lever == "PIPELINE" else og[og["idea"] == lever]
    return df.rename(columns={"est_revenue_aed": "value"})


@st.dialog("Where it is", width="large")
def _drill_dialog(lever, mv, og):
    """Break a tile's AED down division > gender > sport > category > AH2 > season & year; click a bar to go one level deeper."""
    title, unit = _levers()[lever]
    path = ss.setdefault("wb_drill_path", [])
    df = _drill_frame(lever, mv, og)
    for d_, v in path:
        df = df[df[d_] == v]
    tot = df[["value", "skus", "qty"]].sum()
    st.markdown(f"<div class='wb-eyebrow' style='font-size:11px;color:{PEACH};'>{title}</div>"
                f"<div style='display:flex;align-items:baseline;gap:16px;flex-wrap:wrap;margin:4px 0 2px 0;'>"
                f"<span class='wb-num' style='font-size:30px;font-weight:700;'>{_aed(tot['value'])}</span>"
                f"<span style='font-size:14px;'>{_fmt(tot['skus'])} SKUs · {_fmt(tot['qty'])} qty</span></div>"
                f"<div style='font-size:13px;color:rgba(233,239,239,0.78);'>{unit}</div>", unsafe_allow_html=True)
    if path:      # breadcrumb: click a level to go back up
        crumbs = [("All", 0)] + [(_dim_txt(v), i + 1) for i, (_, v) in enumerate(path)]
        cc = st.columns([1] * len(crumbs) + [max(1, 8 - len(crumbs))], vertical_alignment="center")
        for c, (lbl, n) in zip(cc, crumbs):
            c.button(lbl, key=f"wb_crumb_{n}", on_click=_cb_crumb, args=(n,), disabled=n == len(path), width="stretch",
                     icon=":material/chevron_right:" if n else ":material/home:")
    free = [d_ for d_ in DRILL_ORDER if d_ not in {x for x, _ in path}]
    by = st.segmented_control("Break down by", free, default=free[0], key=f"wb_drill_by_{lever}_{len(path)}",
                              format_func=w.DIM_LABEL.get) or free[0]
    g = df.groupby(by)[["value", "skus", "qty"]].sum().sort_values("value", ascending=False).reset_index()
    g = g[g["value"] > 0]
    if g.empty:
        _note("Nothing here.")
        return
    top = g.head(12)
    if len(g) > 12:
        rest = g.iloc[12:]
        top = pd.concat([top, pd.DataFrame([{by: f"Other ({len(rest)})", "value": rest["value"].sum(),
                                              "skus": rest["skus"].sum(), "qty": rest["qty"].sum()}])], ignore_index=True)
    top["name"] = top[by].map(_dim_txt)
    top["label"] = [f"{_aed(v)} · {_fmt(n)} SKUs" for v, n in zip(top["value"], top["skus"])]
    top["share"] = top["value"] / float(tot["value"] or 1)
    sel = alt.selection_point(name="pick", fields=[by])
    base = alt.Chart(top).encode(y=alt.Y("name:N", sort=top["name"].tolist(), title=None,
                                         axis=alt.Axis(labelLimit=200, labelFontSize=13, ticks=False, domain=False, labelPadding=8)))
    bars = base.mark_bar(cornerRadiusEnd=6, height=20, cursor="pointer").encode(
        x=alt.X("value:Q", axis=None, scale=alt.Scale(domain=[0, float(top["value"].max()) * 1.45])),
        color=alt.condition(sel, alt.value(COBALT if lever in ("IBT", "DC_TRANSFER", "SLOW_FREED") else PEACH),
                            alt.value("rgba(233,239,239,0.35)")),
        tooltip=[alt.Tooltip("name:N", title=w.DIM_LABEL[by]), alt.Tooltip("label:N", title="Value"),
                 alt.Tooltip("qty:Q", title="Qty", format=",.0f"), alt.Tooltip("share:Q", title="Share", format=".0%")]
    ).add_params(sel)
    text = base.mark_text(align="left", dx=8, fontSize=12, fontWeight="bold", color=WHITE).encode(x="value:Q", text="label:N")
    ev = st.altair_chart(_dark((bars + text).properties(height=34 * len(top))), width="stretch", on_select="rerun",
                         key=f"wb_drill_chart_{lever}_{len(path)}_{by}")
    lead = top.head(3)
    plural = {"category": "categories", "ah2": "AH2s", "sport": "sports", "gender": "genders", "division": "divisions",
              "season": "seasons"}[by]
    st.caption(f"Top {len(lead)} {plural} hold {lead['value'].sum() / float(tot['value'] or 1):.0%} of this value"
               + (" · click a bar to go one level deeper" if len(free) > 1 else ""))
    picked = ((ev.selection.get("pick") or [{}])[0].get(by) if ev and ev.selection else None)
    if picked and len(free) > 1 and not str(picked).startswith("Other ("):
        path.append((by, picked))
        st.rerun(scope="fragment")


def _impact(p, rid, country):
    ver = _ver()
    codes = tuple(w.country_codes(_scope(ver)["countries"]))
    with st.spinner("Sizing the universe…"):
        _par((_universe_data, ver), (_coverage, rid, ver), (_master, ver), (_exec, rid, ver), (_totals, rid, ver),
             (_alloc, codes, ver))
    _universe(p, rid, ver, codes)
    st.markdown("<div style='height:32px'></div><div style='font-size:22px;font-weight:700;'>Today and the opportunity</div>",
                unsafe_allow_html=True)
    kp, og, rb, mv = _exec(rid, ver)
    tt = _totals(rid, ver)
    tot = tt[tt["country"].isna()].groupby("movement_type")[["skus", "qty"]].sum().reindex(["DC_TRANSFER", "IBT"]).fillna(0)
    opp = og.groupby("idea")[["skus", "qty", "cost_aed", "retail_aed", "est_revenue_aed"]].sum().reindex(list(IDEAS)).fillna(0)
    pipeline = float(opp["est_revenue_aed"].sum())
    st.caption(f"All 6 countries · 71 stores · run {rid} · every value is sales in the next 3 weeks: moves at the receiving "
               f"store's sales rate (capped at the qty moved), ideas at the sell-through shown · ideas use each division's real markup "
               f"(retail ÷ cost) and the assumptions shown on each idea · click any tile, bar or card to see where it is")
    tiles = [("IBT", "IBT · 3-week sales", _aed(kp.get("ibt_uplift")), f"{_fmt(tot.loc['IBT', 'qty'])} qty moved store to store", COBALT),
             ("DC_TRANSFER", "DC transfer · 3-week sales", _aed(kp.get("dc_value")), f"{_fmt(tot.loc['DC_TRANSFER', 'qty'])} qty sent from the DC", COBALT),
             ("PIPELINE", "Opportunity pipeline", _aed(pipeline), "4 ideas below · 3-week revenue", PEACH),
             ("SLOW_FREED", "Slow stock freed today", _aed(kp.get("ibt_unlocked_cost")), "at cost · out of slow and dead stores", COBALT)]
    k = st.columns(4, gap="medium")
    for c, (lever, lbl, val, sub, col) in zip(k, tiles):
        _hit(c, f"drill_{lever}",
             f"<div class='wb-glass' style='padding:16px 20px;min-height:160px;'>"
             f"<div class='wb-eyebrow' style='font-size:11px;color:{PEACH};'>{lbl}</div>"
             f"<div class='wb-num' style='font-size:32px;font-weight:700;line-height:1.15;margin-top:8px;'>{val}</div>"
             f"<div style='height:4px;width:48px;border-radius:2px;background:{col};margin:8px 0;'></div>"
             f"<div style='font-size:13px;color:{p['muted']};'>{sub}</div>"
             f"<div class='wb-drill-hint'>See where ›</div></div>", f"See where: {lbl}", _cb_drill, (lever,))

    st.markdown("<div style='height:16px'></div>", unsafe_allow_html=True)
    c = st.columns([1.15, 1], gap="large")
    with c[0]:
        st.markdown("<div style='font-size:20px;font-weight:700;'>Where the money is</div>"
                    f"<div style='font-size:13px;color:{p['muted']};margin-bottom:8px;'>AED, next 3 weeks · today's moves (Cobalt) and the "
                    "opportunities still open (Peach)</div>", unsafe_allow_html=True)
        d = pd.DataFrame([("IBT · today", kp.get("ibt_uplift", 0), "In motion"),
                          ("DC transfer · today", kp.get("dc_value", 0), "In motion")]
                         + [(IDEAS[i][0], opp.loc[i, "est_revenue_aed"], "Opportunity") for i in IDEAS],
                         columns=["lever", "aed", "kind"]).sort_values("aed", ascending=False)
        d["label"] = d["aed"].map(_aed)
        base = alt.Chart(d).encode(y=alt.Y("lever:N", sort=d["lever"].tolist(), title=None,
                                           axis=alt.Axis(labelLimit=220, labelFontSize=13, ticks=False, domain=False, labelPadding=10)))
        bars = base.mark_bar(cornerRadiusEnd=6, height=22, cursor="pointer").encode(
            x=alt.X("aed:Q", axis=None, scale=alt.Scale(domain=[0, float(d["aed"].max()) * 1.25])),
            color=alt.Color("kind:N", scale=alt.Scale(domain=["In motion", "Opportunity"], range=[COBALT, PEACH]),
                            legend=None),
            tooltip=[alt.Tooltip("lever:N", title="Lever"), alt.Tooltip("label:N", title="Value")])
        text = base.mark_text(align="left", dx=8, fontSize=13, fontWeight="bold", color=WHITE).encode(
            x=alt.X("aed:Q"), text="label:N")
        sel = alt.selection_point(name="pick", fields=["lever"])
        mk = ss.setdefault("wb_money_k", 0)
        ev = st.altair_chart(_dark((bars.add_params(sel) + text).properties(height=46 * len(d))),
                             width="stretch", on_select="rerun", key=f"wb_money_{mk}")
        picked = (ev.selection.get("pick") or [{}])[0].get("lever") if ev and ev.selection else None
        if picked:
            key = {"IBT · today": "IBT", "DC transfer · today": "DC_TRANSFER", **{IDEAS[i][0]: i for i in IDEAS}}.get(picked)
            ss.wb_money_k = mk + 1        # fresh chart next run, so the pick does not reopen the drill-down
            if key:
                _cb_drill(key)
    with c[1]:
        st.markdown("<div style='font-size:20px;font-weight:700;'>The point</div>", unsafe_allow_html=True)
        top = opp["est_revenue_aed"].idxmax() if len(opp) else None
        st.markdown(
            f"<div class='wb-glass' style='padding:16px 20px;border-left:4px solid {PEACH};font-size:15px;line-height:1.6;margin-top:8px;'>"
            f"Today's moves put <b>{_aed(kp.get('ibt_uplift', 0) + kp.get('dc_value', 0))}</b> of sales in the next 3 weeks where the stock sells. "
            f"A further <b>{_aed(pipeline)}</b> is estimated from four decisions it cannot take alone — the largest is "
            f"<b>{IDEAS[top][0].lower()}</b> ({_aed(opp.loc[top, 'est_revenue_aed'])}).<br><br>"
            f"<span style='color:{p['muted']};font-size:13px;'>Re-buy signal: {_fmt(rb.get('skus'))} SKUs ({_fmt(rb.get('qty'))} qty) "
            f"are needed in stores while the DC has none. Value not estimated: the need includes display minimums.</span></div>",
            unsafe_allow_html=True)

    st.markdown("<div style='height:16px'></div><div style='font-size:20px;font-weight:700;'>Opportunities</div>"
                f"<div style='font-size:13px;color:{p['muted']};margin-bottom:8px;'>Estimates to size the decision, not forecasts. "
                "Each one names the action, who owns it and what it assumes.</div>", unsafe_allow_html=True)
    oc = st.columns(4, gap="medium")
    for col, i in zip(oc, IDEAS):
        title, what, assume, owner = IDEAS[i]
        r = opp.loc[i]
        _hit(col, f"drill_{i}",
            f"<div class='wb-glass' style='padding:16px 20px;min-height:330px;'>"
            f"<div class='wb-eyebrow' style='font-size:11px;'>{owner}</div>"
            f"<div style='font-size:18px;font-weight:700;margin-top:4px;'>{title}</div>"
            f"<div class='wb-num' style='font-size:30px;font-weight:700;color:{PEACH};margin:8px 0 0 0;'>{_aed(r['est_revenue_aed'])}</div>"
            f"<div style='font-size:12px;color:{p['muted']};'>revenue in the next 3 weeks</div>"
            f"<div style='font-size:13px;line-height:1.5;margin:12px 0;'>{what}</div>"
            f"<div style='display:flex;justify-content:space-between;font-size:13px;border-top:1px solid rgba(255,255,255,0.12);padding-top:8px;'>"
            f"<span>{_fmt(r['skus'])} SKUs</span><span>{_fmt(r['qty'])} qty</span><span>{_aed(r['cost_aed'])} at cost</span></div>"
            f"<div style='font-size:12px;color:{p['muted']};margin-top:8px;'>Assumes {assume}</div>"
            f"<div class='wb-drill-hint'>See where ›</div></div>", f"See where: {title}", _cb_drill, (i,))
    st.markdown("<div style='height:16px'></div>", unsafe_allow_html=True)
    st.caption("Measured from go-live: sell-through of moved qty in 4 weeks, sizes kept in stock, changes that beat the proposal, "
               "opening-pack sell-through in 3 weeks.")
    _network(p, rid, ver, codes)
    lever = ss.pop("wb_drill", None)
    if lever:
        _drill_dialog(lever, mv, og)


def _coverage_section(p, rid, ver):
    st.markdown("##### SKUs evaluated")
    with st.spinner("Counting SKUs…"):
        cov, mf, gap = _par((_coverage, rid, ver), (_master, ver), (_gap, ver))
    if cov.empty:
        st.caption("No coverage data for this run.")
        return
    num = ["with_stock", "in_stores", "at_dc", "evaluated", "dc_evaluated", "with_ibt", "with_dc", "with_transfer",
           "dc_only_not_evaluated"]
    t = cov[num].sum()
    steps = [("Nike-family SKUs in the article master", mf.get("master_articles", 0), BLUE),
             ("With stock anywhere in GMG today", mf.get("stocked_anywhere", 0), BLUE),
             ("With stock in the run's stores or DCs", t["with_stock"], BLUE),
             ("Evaluated by the engine", t["evaluated"], GREEN),
             ("Got a transfer today", t["with_transfer"], ORANGE)]
    top = max(1, steps[0][1])
    rows = "".join(
        f"<div style='display:grid;grid-template-columns:300px 1fr 110px;gap:10px;align-items:center;font-size:13px;margin:6px 0;'>"
        f"<span>{lbl}</span>{_bar([(max(v / top, 0.004), col)], height=12)}"
        f"<b style='text-align:right;font-variant-numeric:tabular-nums;'>{int(v):,}</b></div>"
        for lbl, v, col in steps)
    st.markdown(f"<div style='background:{p['card']};border:1px solid {p['line']};border-radius:12px;padding:12px 18px;'>"
                f"{rows}</div>", unsafe_allow_html=True)

    # why evaluated < with stock
    gap_n = int(t["with_stock"] - t["evaluated"])
    st.markdown(f"##### Why {gap_n:,} SKUs with stock are not evaluated")
    st.caption("The engine moves stock to stores that hold or sell the article. These SKUs sit only at the DC: no stock and "
               "no sales in any Nike store in the run. The DC is shared with SSS.")
    if len(gap):
        order = ["2026: no sales anywhere in 180 days", "2026: sold in Nike stores, now out of stock",
                 "2026: sells only in SSS and other banners", "2025 or older", "Spring 2027: in the opening packs"]
        what = {"2026: no sales anywhere in 180 days": ("Gap · never allocated: first-allocation candidates", RED),
                "2026: sold in Nike stores, now out of stock": ("Gap · fell out of the 90-day demand window: replenish", RED),
                "2026: sells only in SSS and other banners": ("By design · SSS range", GREEN),
                "2025 or older": ("Aged DC stock · clearance decision", ORANGE),
                "Spring 2027: in the opening packs": ("Covered by first allocation", GREEN)}
        g = gap.set_index("reason").reindex([x for x in order if x in set(gap["reason"])]).reset_index()
        gm = max(1.0, float(g["skus"].max()))
        html = "".join(
            f"<div style='display:grid;grid-template-columns:330px 1fr 190px 330px;gap:10px;align-items:center;font-size:13px;margin:7px 0;'>"
            f"<span>{r['reason']}</span>{_bar([(r['skus'] / gm, what[r['reason']][1])], height=12)}"
            f"<span style='text-align:right;'><b>{int(r['skus']):,}</b> SKUs · {int(r['qty']):,} qty</span>"
            f"<span style='color:{what[r['reason']][1]};font-weight:600;'>{what[r['reason']][0]}</span></div>"
            for _, r in g.iterrows())
        st.markdown(f"<div style='background:{p['card']};border:1px solid {p['line']};border-radius:12px;padding:10px 18px;'>"
                    f"{html}</div>", unsafe_allow_html=True)

    dim = st.segmented_control("Group by", ["Category", "Brand", "Gender", "Division"], default="Category",
                               key="wb_cov_dim", label_visibility="collapsed") or "Category"
    col = dim.lower()
    gg = cov.groupby(col)[num].sum().sort_values("with_stock", ascending=False).head(15).reset_index()
    gg["Got a transfer"] = gg["with_transfer"]
    gg["Evaluated · nothing to move"] = gg["evaluated"] - gg["with_transfer"]
    gg["Not evaluated · DC only"] = gg["with_stock"] - gg["evaluated"]
    d = gg.melt(id_vars=[col], value_vars=["Got a transfer", "Evaluated · nothing to move", "Not evaluated · DC only"],
                var_name="status", value_name="skus")
    st.altair_chart(_dark(alt.Chart(d).mark_bar().encode(
        y=alt.Y(f"{col}:N", sort=gg[col].tolist(), title=None),
        x=alt.X("skus:Q", title="SKUs with stock", stack="zero"),
        color=alt.Color("status:N", scale=alt.Scale(domain=["Got a transfer", "Evaluated · nothing to move",
                                                           "Not evaluated · DC only"], range=[PEACH, COBALT, "rgba(233,239,239,0.30)"]),
                        legend=alt.Legend(orient="top", title=None)),
        order=alt.Order("status:N", sort="ascending"),
        tooltip=[col, "status", alt.Tooltip("skus:Q", format=",")]).properties(height=max(220, 26 * len(gg)),
                                                                              title=f"SKUs by {col} (top 15)")),
        width="stretch")


# ---------- LINE MANAGER · RULES ----------
def _rules_page(p, rid):
    ver = _ver()
    _h1("", "Read-only in this preview. Changes apply from the next run and are logged below.")
    scope = _scope(ver)
    _par((_fa_sum, tuple(w.country_codes(scope["countries"])), ver), (_rules, ver))
    t = st.tabs(["Opening pack", "Size rules", "DC transfer and IBT", "What needs a person", "Stores", "Change log"])
    with t[0]:
        st.dataframe(pd.DataFrame(w.PACK_SETTINGS, columns=["Setting", "Value", "Unit", "What it does"]),
                     hide_index=True, width="stretch")
        fa = _fa_sum(tuple(w.country_codes(scope["countries"])), ver)
        st.caption(f"Spring 2027, {len(scope['countries'])} countries: {fa['all_skus']:,} SKUs · {fa['pack']:,} qty to "
                   f"stores · {fa['reserve']:,} kept at the DC · {fa['held']:,} packs held · {fa.get('buy_source') or ''}")
    sizes, settings, log = _rules(ver)
    with t[1]:
        flagged = int((sizes["check"] != "").sum())
        st.caption(f"{len(sizes)} size groups · {flagged} flagged. A store shows a style full-size when it holds more key "
                   f"sizes than the threshold.")
        st.dataframe(sizes.rename(columns={"division": "Division", "category": "Category", "gender": "Gender",
                                           "key_sizes": "Key sizes", "full_size_when_more_than": "Full-size when more than",
                                           "sizes": "Sizes", "check": "Check"}),
                     hide_index=True, width="stretch", height=420)
    with t[2]:
        st.dataframe(settings.rename(columns={"param_name": "Setting", "value": "Value", "notes": "What it does"}),
                     hide_index=True, width="stretch", height=520)
    with t[3]:
        st.dataframe(pd.DataFrame([
            ("First allocation: low-confidence look-alikes or buy below one size run", "always", "Allocator"),
        ] + ([
            ("Transfer that takes the store above its tier size max (Tier 1: 5, Tier 2 / NFS: 3 a size)", "always", "Allocator"),
            ("Every other transfer (business rule 8 Dec: size only)", "inside the size max", "Nobody: auto-approved"),
        ] if w.REVIEW_RULE == "SIZE_MAX" else [
            ("Transfer worth AED 1,000 or more", f"AED {int(dbio.REVIEW_MIN_AED):,}", "Allocator"),
            ("Transfer of 6 qty or more", f"{int(dbio.REVIEW_MIN_QTY)} qty", "Allocator"),
            (f"DC transfer: full-size top-up of more than {w.TOPUP_ROUTINE_QTY} qty", "always", "Allocator"),
            (f"DC transfer: full-size top-up of {w.TOPUP_ROUTINE_QTY} qty, under AED {int(dbio.REVIEW_MIN_AED):,} and inside the tier size max",
             "routine (trial)", "Nobody: auto-approved"),
            ("Store ends above its tier size max (Tier 1: 5, Tier 2 / NFS: 3 a size)", "always", "Allocator"),
        ]) + [
            ("Allocator changes qty by more than", f"±{w.TOLERANCE_QTY} qty (proposed)", "Line manager"),
            ("Allocator rejects or adds a transfer", "always", "Line manager"),
            ("Store list change", "always (proposed)", "Second approver"),
        ], columns=["Rule", "Threshold", "Goes to"]), hide_index=True, width="stretch")
    with t[4]:
        by = scope["by_country"].rename(columns={"country": "Country", "baseline": "Stores in baseline", "in_run": "In the run"})
        st.markdown(f"**{scope['in_run']} of {scope['baseline']} stores are in the run.** The engine only uses stores on this "
                    f"list (cfg_store_grade).")
        st.dataframe(by, hide_index=True, width="stretch")
        miss = scope["stores"][~scope["stores"]["in_run"]]
        if len(miss):
            st.markdown(f"##### Not in the run · {len(miss)}")
            st.dataframe(miss.drop(columns="in_run").rename(columns={"country": "Country", "store_code": "Store",
                                                                      "store_name": "Name", "grade": "Grade"}),
                         hide_index=True, width="stretch", height=300)
    with t[5]:
        if log.empty:
            st.caption("No change history available.")
        else:
            st.dataframe(log.rename(columns={"timestamp": "When", "operation": "Change", "userName": "By",
                                             "rows_written": "Rows", "table": "Table"}),
                         hide_index=True, width="stretch", height=420)


def role_picker(_col=None) -> str:
    return current_role()
