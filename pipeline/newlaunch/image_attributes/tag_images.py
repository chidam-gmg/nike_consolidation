"""Tag prepared images with the vision endpoint (footwear vocabulary by default); resumable, saves every 200.
Usage: python tag_images.py <out.parquet> <vocab> <img_dir> [<img_dir> ...]   (file name = parent + .jpg/.png)"""
import glob, os, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import prep as P
import tagger as T

OUT, VOCAB, DIRS = sys.argv[1], sys.argv[2], sys.argv[3:]
EP = "databricks-claude-sonnet-5-5"
files = {os.path.splitext(os.path.basename(f))[0]: f for d in DIRS for f in glob.glob(f"{d}/*") if f.endswith((".jpg", ".png"))}
done = pd.read_parquet(OUT) if os.path.exists(OUT) else pd.DataFrame(columns=["parent"])
todo = [p for p in files if p not in set(done["parent"])]
print(f"{len(done)} already tagged, {len(todo)} to go", flush=True)
tok, t_tok, t0, rows = T.token(), time.time(), time.time(), []


def one(p):
    return {"parent": p, **T.tag(P.prepare(Image.open(files[p]), size=384), tok, EP, vocab=VOCAB)}


with ThreadPoolExecutor(12) as ex:
    futs = {ex.submit(one, p): p for p in todo}
    for i, f in enumerate(as_completed(futs), 1):
        try:
            rows.append(f.result())
        except Exception as e:
            print("fail", futs[f], str(e)[:80], flush=True)
        if i % 200 == 0 or i == len(todo):
            done = pd.concat([done, pd.DataFrame(rows)], ignore_index=True); rows = []
            done.to_parquet(OUT)
            print(f"{i}/{len(todo)} · {(time.time() - t0) / i:.2f}s per image", flush=True)
        if time.time() - t_tok > 2400:
            tok, t_tok = T.token(), time.time()
