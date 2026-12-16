"""Cache the new-launch engine inputs locally as parquet (same SQL as the notebook), for the experiment harness.
Run from the repo root:  .venv/bin/python pipeline/newlaunch/fetch_inputs.py <out_dir> [NAME ...]
Uses the databricks CLI (profile gmg-sso) and the SQL statement API with Arrow external links."""
import io, json, os, subprocess, sys, time

import pandas as pd
import pyarrow as pa
import requests

sys.path.insert(0, os.path.dirname(__file__))
import nl_sql as Q

DB = os.environ.get("DATABRICKS_CLI", os.path.expanduser("~/.local/bin/databricks"))
WAREHOUSE = "1c9706d9594f1f2f"
INPUTS = {"LAUNCH": Q.LAUNCH, "ATTRS": Q.ATTRS, "COLOUR": Q.COLOUR, "TAGS": Q.IMAGE_TAGS_SQL, "EMB": Q.EMBEDDINGS_SQL,
          "EVER_SOLD": getattr(Q, "EVER_SOLD", None), "AVAIL": getattr(Q, "LAUNCH_AVAIL", None),
          "LINE_SHEET": getattr(Q, "LINE_SHEET", None)}


def api(method, path, body=None):
    cmd = [DB, "-p", "gmg-sso", "api", method, path] + (["--json", json.dumps(body)] if body else [])
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(out.stderr[:500])
    return json.loads(out.stdout)


def query(sql: str) -> pd.DataFrame:
    r = api("post", "/api/2.0/sql/statements", {"warehouse_id": WAREHOUSE, "statement": sql, "wait_timeout": "50s",
                                                "format": "ARROW_STREAM", "disposition": "EXTERNAL_LINKS"})
    while r["status"]["state"] in ("PENDING", "RUNNING"):
        time.sleep(5)
        r = api("get", f"/api/2.0/sql/statements/{r['statement_id']}")
    if r["status"]["state"] != "SUCCEEDED":
        raise RuntimeError(r["status"])
    tables = []
    for i in range(r["manifest"].get("total_chunk_count", 0)):
        chunk = api("get", f"/api/2.0/sql/statements/{r['statement_id']}/result/chunks/{i}")
        for link in chunk.get("external_links", []):
            data = requests.get(link["external_link"], timeout=300).content
            tables.append(pa.ipc.open_stream(io.BytesIO(data)).read_all())
    if not tables:
        return pd.DataFrame(columns=[c["name"] for c in r["manifest"]["schema"]["columns"]])
    return pa.concat_tables(tables).to_pandas()


if __name__ == "__main__":
    out = sys.argv[1]
    names = sys.argv[2:] or [n for n, s in INPUTS.items() if s]
    os.makedirs(out, exist_ok=True)
    for n in names:
        t = time.time()
        df = query(INPUTS[n])
        df.to_parquet(f"{out}/{n}.parquet")
        print(f"{n}: {len(df):,} rows in {time.time() - t:.0f}s", flush=True)
