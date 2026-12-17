"""Load 'NIKE FALL27 Capacity File_v4.xlsx' into cfg_store_capacity (R-18), 17 Dec 2026.

Store x division totals from the MASTER FILE sheet replace the rows of the stores the file lists. Stores the file
does not list keep what they had (Nike Capacity Summary.xlsx). The four 'NEW n' stores have no site code and are
skipped. HOLD = stores left on their old values on purpose (see below). A backup of the table is taken first:
cfg_store_capacity_bak_20261217. cfg_store_capacity_detail is not touched.

    python load_capacity_v4.py            # show what would change
    python load_capacity_v4.py --apply    # back up and write
"""
import os, sys, collections
import openpyxl
import sq

FQ = "sports_analytics_test.nike_consolidation_dev"
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
FILE = "NIKE FALL27 Capacity File_v4.xlsx"
PATH = os.path.join(ROOT, "business_inputs_11_dec", FILE)
# Beacon 1172 and Jordan Dubai Mall 1122 were held on 17 Dec and released the same day (Chida): nothing is held now.
# Beacon stops at 150% instead of 130% (cfg_business_rules CAPACITY_STOP_PCT_BY_STORE, business 16 Dec).
HOLD = set()
BAK = f"{FQ}.cfg_store_capacity_bak_20261217"

ws = openpyxl.load_workbook(PATH, data_only=True, read_only=True)["MASTER FILE"]
rows = list(ws.iter_rows(values_only=True))
assert [str(c).strip() for c in rows[4][:14]][9:14] == ["Division", "Option Count", "Total Quantity",
                                                        "Shop Floor Quantity", "Back Store Quantity"], rows[4]
new = collections.defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])
for r in rows[5:]:
    if r[0] is None:
        continue
    key = (str(r[0]).strip(), str(r[9]).strip().upper())
    for j in range(4):
        new[key][j] += float(r[10 + j] or 0)

_, cur = sq.sql(f"SELECT store_code, division, options, units FROM {FQ}.cfg_store_capacity")
cur = {(x[0], x[1]): (float(x[2] or 0), float(x[3] or 0)) for x in cur}
todo = {k: v for k, v in new.items() if k in cur and k[0] not in HOLD}
skipped = sorted({k[0] for k in new if k not in cur})
changed = [k for k, v in todo.items() if abs(cur[k][1] - v[1]) > 0.5 or abs(cur[k][0] - v[0]) > 0.5]
print(f"file rows {len(new)}, to load {len(todo)} ({len({k[0] for k in todo})} stores), units or options differ on "
      f"{len(changed)}; held {sorted(HOLD)}; not in the table (skipped) {skipped}")

if "--apply" in sys.argv:
    sq.sql(f"CREATE TABLE IF NOT EXISTS {BAK} AS SELECT * FROM {FQ}.cfg_store_capacity")
    vals = ",\n".join(f"('{k[0]}','{k[1]}',{v[0]},{v[1]},{v[2]},{v[3]})" for k, v in sorted(todo.items()))
    sq.sql(f"""MERGE INTO {FQ}.cfg_store_capacity t
               USING (SELECT * FROM VALUES {vals} AS v(store_code, division, options, units, floor_units, back_units)) s
               ON t.store_code = s.store_code AND t.division = s.division
               WHEN MATCHED THEN UPDATE SET t.options = s.options, t.units = s.units, t.floor_units = s.floor_units,
                                            t.back_units = s.back_units, t.source = '{FILE}'""")
    _, r = sq.sql(f"SELECT source, COUNT(*), COUNT(DISTINCT store_code), ROUND(SUM(units)) FROM {FQ}.cfg_store_capacity GROUP BY 1")
    print("written:", r)
    _, r = sq.sql(f"SELECT COUNT(*) FROM {BAK}")
    print("backup rows:", r)
