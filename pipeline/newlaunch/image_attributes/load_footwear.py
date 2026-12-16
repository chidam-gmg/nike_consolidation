"""Load footwear image tags, image fingerprints and the SP27 line-sheet images into <schema> (default dev).
Usage: python load_footwear.py <dir> <emb_model>   (dir holds tags_pool/tags_targets/emb_<model>.parquet, sp27_real/)
Idempotent: replaces this script's own rows (footwear vocabulary, the given model, the Excel source) before inserting."""
import base64, io, json, os, subprocess, sys

import pandas as pd
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import prep as P

D, MODEL = sys.argv[1], sys.argv[2]
FQ = "sports_analytics_test." + os.environ.get("NIKE_SCHEMA", "nike_consolidation_dev")
DB = os.environ.get("DATABRICKS_CLI", os.path.expanduser("~/.local/bin/databricks"))
SHOE = ["cut", "upper", "midsole", "closure", "colour_blocking", "shoe_style"]
XLSX = "SP27 line sheet (Excel)"


def q(sql):
    body = json.dumps({"warehouse_id": "1c9706d9594f1f2f", "wait_timeout": "50s", "statement": sql})
    r = json.loads(subprocess.run([DB, "-p", "gmg-sso", "api", "post", "/api/2.0/sql/statements", "--json", body],
                                  capture_output=True, text=True).stdout)
    if r["status"]["state"] != "SUCCEEDED":
        raise RuntimeError(r["status"])


lit = lambda v: "NULL" if v is None or (isinstance(v, float) and v != v) else "'" + str(v).replace("'", "''") + "'"

# tags: footwear columns on the shared table (tee rows keep NULLs there)
for c in SHOE + ["product_type", "vocab_version"]:
    try:
        q(f"ALTER TABLE {FQ}.nl_image_tags ADD COLUMNS ({c} STRING)")
    except RuntimeError as e:
        if "already exists" not in str(e) and "FIELDS_ALREADY_EXISTS" not in str(e):
            raise
pool = pd.read_parquet(f"{D}/tags_pool.parquet").assign(source="Akeneo product image")
tgt = pd.read_parquet(f"{D}/tags_targets.parquet").assign(source=XLSX)
tags = pd.concat([pool, tgt]).drop_duplicates("parent", keep="last")
q(f"DELETE FROM {FQ}.nl_image_tags WHERE vocab_version = 'footwear-v1'")
names = ["parent", "source", "base_colour"] + SHOE
for i in range(0, len(tags), 400):
    vals = ", ".join("(" + ", ".join(lit(r[c]) for c in names) + ", 'footwear', 'footwear-v1', 'databricks-claude-sonnet-5-5', current_timestamp())"
                     for _, r in tags.iloc[i:i + 400].iterrows())
    q(f"INSERT INTO {FQ}.nl_image_tags ({', '.join(names)}, product_type, vocab_version, tagged_by, tagged_at) VALUES {vals}")
print("nl_image_tags footwear rows:", len(tags))

# fingerprints for the chosen model; one row per style (tee styles keep theirs)
E = pd.read_parquet(f"{D}/emb_{MODEL}.parquet")
q(f"DELETE FROM {FQ}.nl_image_embeddings WHERE parent IN (SELECT parent FROM {FQ}.nl_image_tags WHERE vocab_version = 'footwear-v1')")
for i in range(0, len(E), 100):
    vals = ", ".join(f"({lit(r.parent)}, array({','.join(f'{x:.4f}' for x in r.embedding)}), {lit(MODEL)})" for r in E.iloc[i:i + 100].itertuples())
    q(f"INSERT INTO {FQ}.nl_image_embeddings VALUES {vals}")
print("nl_image_embeddings rows:", len(E), MODEL)

# SP27 line-sheet images for the app (small JPEG data URIs, same as the deck images)
q(f"DELETE FROM {FQ}.nl_target_images WHERE source = '{XLSX}'")
rows = []
for f in sorted(os.listdir(f"{D}/../sp27_real")):
    im = P.prepare(Image.open(f"{D}/../sp27_real/{f}"), size=160, lowres=None)
    buf = io.BytesIO(); im.save(buf, format="JPEG", quality=85)
    rows.append((os.path.splitext(f)[0], "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()))
for i in range(0, len(rows), 25):
    q(f"INSERT INTO {FQ}.nl_target_images VALUES " + ", ".join(f"({lit(p)}, {lit(u)}, {lit(XLSX)})" for p, u in rows[i:i + 25]))
print("nl_target_images rows:", len(rows))
