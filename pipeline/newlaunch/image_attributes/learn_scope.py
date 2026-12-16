"""Learn image + attribute look-alike weights for one scope (division x gender x AH2) and check them out of sample.

Same rules as the engine (nl_engine.forecast, v2): candidates = launches in the scope with an image read, fully observed
a month before the season (backtest_split); score = sum(weight x feature); estimate = mean of the K best without the
highest and lowest. Train on TRAIN seasons, validate on the held-out season; compared with the engine's attribute-only
forecast for the same styles. Feature matrices are built once, so the weight search is matrix arithmetic.
Usage: python learn_scope.py <cache_dir> <tags.parquet> <emb.parquet> FOOTWEAR MENS "LACED SHOES"
"""
import json, os, sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import nl_engine as NE

C, TAGS, EMB, DIV, GEN, AH2 = sys.argv[1:7]
TRAIN, VALID = [("FALL", "2025"), ("SPRG", "2026")], [("SUMR", "2026")]
MASTER = ["sport", "silhouette", "plc", "colour_family", "family"]
SHOE = NE.SHOE_TAGS + ["base_colour"]
FEATS = MASTER + ["price"] + SHOE + ["look"]
rd = lambda n: pd.read_parquet(f"{C}/{n}.parquet")
tags = pd.read_parquet(TAGS).drop_duplicates("parent").assign(source="image")
emb_df = pd.read_parquet(EMB)
D = NE.prepare(rd("LAUNCH"), rd("ATTRS"), rd("COLOUR"), tags, emb_df)
A, tot, E = D["A"], D["tot"], D["emb"]
in_scope = lambda df: df[(df["division"] == DIV) & (df["gender"] == GEN) & (df["ah2"] == AH2)]


def cases(seasons):
    """Per back-test style with an image: (actual, feature matrix, candidate units, recency) + engine fallback forecast."""
    out, fb = [], []
    for s, y in seasons:
        H, T, _ = NE.backtest_split(tot, s, y)
        T = in_scope(T)
        T = T[T["image_source"].notna() & T["parent"].isin(E)]
        Hs = in_scope(H)
        Hs = Hs[Hs["image_source"].notna() & Hs["parent"].isin(E)].reset_index(drop=True)
        if len(T) == 0 or len(Hs) < 5 * NE.K:
            continue
        HE = np.vstack([E[p] for p in Hs["parent"]])
        for t in T.itertuples():
            rows = [((Hs[f].values == getattr(t, f)) & pd.notna(getattr(t, f))).astype(float) for f in MASTER]
            rows.append(NE._price(t, Hs))
            rows += [((Hs[f].values == getattr(t, f)) & pd.notna(getattr(t, f))).astype(float) for f in SHOE]
            rows.append(HE @ E[t.parent])
            out.append((s + " " + y, t.units, np.nan_to_num(np.vstack(rows)), Hs["units"].values,
                        Hs["first_sale"].values.astype("int64")))
        f = NE.forecast(A[A["parent"].isin(T["parent"])], H, emb=None).merge(T[["parent", "units"]], on="parent")
        fb.append(f.assign(season=s + " " + y))
    return out, pd.concat(fb, ignore_index=True)


def predict(cs, w):
    p, y, ss = [], [], []
    for season, act, F, u, fs in cs:
        sc = w @ F
        order = np.lexsort((-fs, -sc))[:NE.K]
        p.append(NE._estimate(u[order], sc[order], NE.ESTIMATOR)); y.append(act); ss.append(season)
    return np.array(p), np.array(y), np.array(ss)


def metrics(p, y):
    return {"styles": len(y), "wape": float(np.abs(p - y).sum() / max(y.sum(), 1)), "bias": float(p.sum() / max(y.sum(), 1) - 1),
            "within_2x": float(np.mean((np.maximum(p, 1) / np.maximum(y, 1) <= 2) & (np.maximum(y, 1) / np.maximum(p, 1) <= 2))),
            "rank": float(pd.Series(p).rank().corr(pd.Series(y).rank()))}


def objective(cs, w):
    p, y, _ = predict(cs, w)
    m = metrics(p, y)
    return m["wape"] - m["within_2x"]                  # lower error and more styles within 2x, equally


tr, fb_tr = cases(TRAIN)
va, fb_va = cases(VALID)
print(f"train {len(tr)} styles, validate {len(va)}", flush=True)
# start from the engine's fallback weights (image features off), then coordinate search
w = np.array([NE.MASTER_W.get(f, 0.0) for f in MASTER] + [NE.MASTER_W["price"]] + [0.0] * len(SHOE) + [0.0])
grid = [0.0, 0.5, 1.0, 2.0, 3.0, 5.0, 8.0, 12.0, 20.0]
best = objective(tr, w)
for it in range(3):
    moved = False
    for i, f in enumerate(FEATS):
        for v in grid:
            w2 = w.copy(); w2[i] = v
            o = objective(tr, w2)
            if o < best - 1e-4:
                best, w, moved = o, w2, True
    print(f"pass {it + 1}: objective {best:.4f}", dict(zip(FEATS, w)), flush=True)
    if not moved:
        break
res = {}
for name, cs, fb in (("train", tr, fb_tr), ("validate", va, fb_va)):
    p, y, _ = predict(cs, w)
    res[name] = {"image + attributes": metrics(p, y), "attributes (engine)": metrics(fb["units_13w"].values, fb["units"].values)}
    p0, _, _ = predict(cs, np.array([NE.MASTER_W.get(f, 0.0) for f in MASTER] + [NE.MASTER_W["price"]] + [0.0] * (len(SHOE) + 1)))
    res[name]["attributes (same pool)"] = metrics(p0, y)
print(json.dumps(res, indent=1))
json.dump({"scope": [DIV, GEN, AH2], "weights": dict(zip(FEATS, map(float, w))), "results": res},
          open(os.path.join(os.path.dirname(TAGS), f"weights_{DIV}_{GEN}_{AH2}.json".replace(" ", "_")), "w"), indent=1)
