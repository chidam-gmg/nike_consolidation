"""Download history images (pool.parquet: parent, url) as 256 px thumbnails; resumable.
Usage: python fetch_pool.py <dir>   (writes <dir>/thumbs/<parent>.jpg and <dir>/fetched.parquet)"""
import io, os, sys, time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from PIL import Image

D = sys.argv[1]
pool = pd.read_parquet(f"{D}/pool.parquet")
os.makedirs(f"{D}/thumbs", exist_ok=True)
http = requests.Session()
http.mount("https://", HTTPAdapter(max_retries=Retry(total=2, backoff_factor=0.5, status_forcelist=[429, 500, 502, 503, 504])))


def fetch(row):
    out = f"{D}/thumbs/{row.parent}.jpg"
    if os.path.exists(out):
        return row.parent, True
    try:
        r = http.get(row.url, timeout=20)
        if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image"):
            return row.parent, False
        im = Image.open(io.BytesIO(r.content))
        im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
        if im.mode == "RGBA":
            bg = Image.new("RGB", im.size, (255, 255, 255)); bg.paste(im, mask=im.getchannel("A")); im = bg
        im.thumbnail((256, 256)); im.save(out, quality=88)
        return row.parent, True
    except Exception:
        return row.parent, False


t = time.time()
with ThreadPoolExecutor(16) as ex:
    ok = dict(ex.map(fetch, pool.itertuples()))
pd.DataFrame({"parent": list(ok), "ok": list(ok.values())}).to_parquet(f"{D}/fetched.parquet")
print(f"downloaded {sum(ok.values()):,} of {len(pool):,} in {time.time() - t:.0f}s", flush=True)
