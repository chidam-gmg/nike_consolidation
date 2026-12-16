"""Load Nike's SP27 full catalogue export (nike_full_export_sp27.xlsx) into <schema>.nl_line_sheet_export (staging).
The export's styles.xml is malformed (openpyxl fails), so the sheet XML is read directly.
Run from build/app:  NIKE_SCHEMA=nike_consolidation_dev PYTHONPATH=. python ../../pipeline/dev/load_sp27_catalogue.py
Then merge into nl_line_sheet (keeps the earlier line sheet's images): see pipeline/dev/README.md."""
import re
import sys
import zipfile
from xml.etree.ElementTree import iterparse

import pandas as pd
import databricks_io as d

SRC = sys.argv[1] if len(sys.argv) > 1 else "../../nike_full_export_sp27.xlsx"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _col(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_export(path) -> pd.DataFrame:
    rows, cur = [], {}
    with zipfile.ZipFile(path).open("xl/worksheets/sheet0.xml") as f:
        for _, el in iterparse(f):
            if el.tag == NS + "c":
                if el.get("t") == "inlineStr":
                    v = "".join(x.text or "" for x in el.iter(NS + "t"))
                else:
                    ve = el.find(NS + "v")
                    v = ve.text if ve is not None else None
                cur[_col(el.get("r"))] = v
            elif el.tag == NS + "row":
                rows.append(cur)
                cur = {}
                el.clear()
    n = max(max(r) for r in rows if r) + 1
    df = pd.DataFrame([[r.get(i) for i in range(n)] for r in rows])
    df.columns = df.iloc[0]
    return df.iloc[1:].reset_index(drop=True)


x = read_export(SRC).replace("", None)
t = pd.DataFrame({
    "parent": "NK" + x["Article Number"].str.strip(),
    "article_number": x["Article Number"].str.strip(),
    "name": x["Article Name"], "model": x["Model Number"], "collection": x["Collection Name"],
    "category": x["Theme"].str.upper(), "subcategory": x["Theme2"], "colors": x["Colors"], "composition": x["Composition"],
    "gender": x["Gender"].str.title(), "breakout": x["Breakout"], "catalogue_division": x["Division"],
    "rrp_aed": pd.to_numeric(x["Retail Price 1"], errors="coerce"),
    "intro_date": pd.to_datetime(x["Retail Intro Date"], format="%d-%m-%Y", errors="coerce").dt.date,
    "first_delivery": pd.to_datetime(x["First Delivery Date"], format="%d %b %Y", errors="coerce").dt.date,
    "exit_date": pd.to_datetime(x["Retail Exit Date"], format="%d-%m-%Y", errors="coerce").dt.date,
    "sizes": x["Sizes"], "is_new": x["New"], "carry_over": x["CO"]})
print(t.isna().mean().round(3).to_dict())
def lit(v):
    if v is None or (isinstance(v, float) and v != v) or v is pd.NaT: return "NULL"
    if isinstance(v, (int, float)): return repr(float(v))
    if hasattr(v, "isoformat"): return f"DATE'{v.isoformat()}'"
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"
T = f"{d.FQ}.nl_line_sheet_export"
d.run_sql(f"""CREATE OR REPLACE TABLE {T} (parent STRING, article_number STRING, name STRING, model STRING, collection STRING,
  category STRING, subcategory STRING, colors STRING, composition STRING, gender STRING, breakout STRING, catalogue_division STRING,
  rrp_aed DOUBLE, intro_date DATE, first_delivery DATE, exit_date DATE, sizes STRING, is_new STRING, carry_over STRING)
  COMMENT 'Nike SP27 full catalogue export (nike_full_export_sp27.xlsx), loaded 2026-11-12'""")
cols = list(t.columns)
for i in range(0, len(t), 800):
    vals = ",\n".join("(" + ", ".join(lit(r[c]) for c in cols) + ")" for _, r in t.iloc[i:i + 800].iterrows())
    d.run_sql(f"INSERT INTO {T} ({', '.join(cols)}) VALUES {vals}")
print(d.run_sql(f"SELECT COUNT(*) n, COUNT(DISTINCT parent) p, MIN(intro_date), MAX(intro_date), ROUND(AVG(rrp_aed)) FROM {T}"))
