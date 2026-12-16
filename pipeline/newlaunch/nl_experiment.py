"""Experiment harness for the new-article forecast: score a variant of the engine on past seasons, as if each were new.

A variant is a dict of engine settings (empty = v1). Each back-test season is forecast from the launch history fully
observed one month before it started (nl_engine.backtest_split) and scored against its actual 13-week units, overall
and per division x gender. Results go to nl_experiments (one row per variant x season x group); a change ships only if
it beats v1 on every season (new_launch_v2_spec.md §9).
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

import nl_engine as NE

SEASONS = [("SPRG", "2026"), ("FALL", "2025"), ("SUMR", "2026")]
VARIANTS = {"v1": {"k": 10, "estimator": "mean"}, "current": {}}
# step 3 (spec §3.4): name family in the fallback weights, how many look-alikes, how to average them
VARIANTS.update({f"fam{x}": {"w": {**NE.MASTER_W, "family": float(x)}} for x in (1, 2, 3)})
VARIANTS.update({f"k{x}": {"k": x} for x in (15, 20)})
VARIANTS.update({"wmean": {"estimator": "wmean"}, "trim": {"estimator": "trim"}})
VARIANTS.update({f"k{x}": {"k": x} for x in (25, 30)})
VARIANTS.update({f"k{x}_trim": {"k": x, "estimator": "trim"} for x in (20, 25, 30)})
# step 5 (spec §3.4): look-alike demand grossed up after sell-outs; rate per selling store x typical stores
VARIANTS.update({"demand": {"use_demand": True}, "per_store": {"per_store": True},
                 "demand_ps": {"use_demand": True, "per_store": True}})
# step 4 (spec §3.3): candidates narrowed AH2 x price band first, relaxed until min_pool remain
VARIANTS.update({f"casc{x}": {"use_cascade": True, "min_pool": x} for x in (30, 60, 100)})


def metrics(p: np.ndarray, y: np.ndarray) -> dict:
    return {"styles": len(y), "wape": float(np.abs(p - y).sum() / max(y.sum(), 1)), "bias": float(p.sum() / max(y.sum(), 1) - 1),
            "within_2x": float(np.mean((np.maximum(p, 1) / np.maximum(y, 1) <= 2) & (np.maximum(y, 1) / np.maximum(p, 1) <= 2))),
            "rank": float(pd.Series(p).rank().corr(pd.Series(y).rank())) if len(y) > 2 else np.nan}


def evaluate(D: dict, name: str, variant: dict, seasons=SEASONS) -> pd.DataFrame:
    """D = nl_engine.prepare(...). One row per season x group (all styles, then each division x gender)."""
    A, tot, emb = D["A"], D["tot"], D["emb"]
    rows = []
    for season, year in seasons:
        H, T, cut = NE.backtest_split(tot, season, year)
        bt = NE.forecast(A[A["parent"].isin(T["parent"])], H, emb=emb, **variant)
        m = bt.merge(T[["parent", "units", "division", "gender"]], on="parent")
        base = {"variant": name, "season": f"{season} {year}", "cutoff": str(cut.date()), "history_styles": len(H)}
        rows.append({**base, "grp": "all", **metrics(m["units_13w"].values, m["units"].values)})
        for (d, g), s in m.groupby(["division", "gender"]):
            if len(s) >= 30:
                rows.append({**base, "grp": f"{d} · {g}", **metrics(s["units_13w"].values, s["units"].values)})
    return pd.DataFrame(rows).assign(config_json=json.dumps(variant, sort_keys=True))


def compare(res: pd.DataFrame, base: str = "v1") -> pd.DataFrame:
    """Overall rows side by side, with each variant's change against the base."""
    a = res[res["grp"] == "all"].set_index(["season", "variant"])[["wape", "within_2x", "bias", "rank"]]
    b = a.xs(base, level="variant")
    d = a.sub(b, level="season").add_prefix("d_")
    return a.join(d).round(3)


def ships(res: pd.DataFrame, name: str, base: str = "v1") -> bool:
    """Ship gate: on every season, error not worse, within-2x better, bias within +-15% or no further from 0 than the base."""
    a = res[res["grp"] == "all"].set_index(["season", "variant"])
    ok = [(a.loc[(s, name), "wape"] <= a.loc[(s, base), "wape"] + 1e-9
           and a.loc[(s, name), "within_2x"] > a.loc[(s, base), "within_2x"]
           and abs(a.loc[(s, name), "bias"]) <= max(0.15, abs(a.loc[(s, base), "bias"])))
          for s in a.index.get_level_values("season").unique()]
    return all(ok)


if __name__ == "__main__":
    import sys, time
    C = sys.argv[1]
    names = sys.argv[2:] or list(VARIANTS)
    rd = lambda n: pd.read_parquet(f"{C}/{n}.parquet")
    t = time.time()
    import os
    D = NE.prepare(rd("LAUNCH"), rd("ATTRS"), rd("COLOUR"), rd("TAGS"), rd("EMB"),
                   avail=rd("AVAIL") if os.path.exists(f"{C}/AVAIL.parquet") else None)
    res = pd.concat([evaluate(D, n, VARIANTS[n]) for n in names], ignore_index=True)
    res.to_parquet(f"{C}/experiments.parquet")
    pd.set_option("display.width", 220)
    print(compare(res, names[0]).to_string())
    print({n: ships(res, n, names[0]) for n in names[1:]})
    print(f"{time.time() - t:.0f}s")
