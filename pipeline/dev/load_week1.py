"""Week 1 (2026-12-12): load the 8 Dec business inputs into the DEV schema as config tables.

  cfg_store_tier         store tier file (business_inputs_11_dec/STORE TIER 3.xlsx): tier, grade, city, approver   (R-17)
  cfg_store_grade        REBUILT from the tier file: the active store list = every store with a tier            (R-17, R-25)
                         (adds 3630, 3213 and the 6 Egypt stores; drops stores with no tier). Backup kept.
  cfg_store_capacity     Nike Capacity Summary.xlsx, per store x division (units total / floor / back, options)    (R-18)
  cfg_store_capacity_detail   the same file at store x category x AH1 (reference for later category rules)
  cfg_business_rules     parameters P-24..P-30 of the rulebook                                                      (R-18..R-24)

Usage: python load_week1.py [schema]      (schema defaults to nike_consolidation_dev; never run against prod)
"""
import os
import sys
from datetime import date

import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
from sq import sql  # noqa: E402

SCHEMA = sys.argv[1] if len(sys.argv) > 1 else "nike_consolidation_dev"
assert SCHEMA.endswith("_dev"), "week-1 loads are dev-only"
FQ = f"sports_analytics_test.{SCHEMA}"
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TIER_FILE = os.path.join(ROOT, "business_inputs_11_dec", "STORE TIER 3.xlsx")
CAP_FILE = os.path.join(ROOT, "Nike Capacity Summary.xlsx")

ISO = {"UAE": "AE", "KSA": "SA", "KWT": "KW", "BAH": "BH", "QTR": "QA", "OMN": "OM", "EGY": "EG"}
GRADE_RANK = {"BEACON": 0, "JORDAN": 0, "A+": 1, "A": 2, "B": 3, "C": 4, "NVS": 5}
APPROVER = {1: "Sonam, Taki", 2: "Ajaya, Toufail", 3: "TBC"}        # tiering mandate, pillar allocators


def q(v):
    """SQL literal."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "NULL"
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def load(table, df, ddl):
    rows = ",\n".join("(" + ", ".join(q(v) for v in r) + ")" for r in df.itertuples(index=False))
    sql(f"CREATE OR REPLACE TABLE {FQ}.{table} ({ddl})")
    for i in range(0, len(df), 500):      # keep statements small
        chunk = df.iloc[i:i + 500]
        rows = ",\n".join("(" + ", ".join(q(v) for v in r) + ")" for r in chunk.itertuples(index=False))
        sql(f"INSERT INTO {FQ}.{table} VALUES {rows}")
    n = sql(f"SELECT COUNT(*) FROM {FQ}.{table}")[1][0][0]
    print(f"{table}: {n} rows")
    assert int(n) == len(df), f"{table}: loaded {n}, expected {len(df)}"


# ---------- tiers + active store list ----------
raw = pd.read_excel(TIER_FILE, header=None)
h = raw.index[raw.iloc[:, 0].astype(str).str.strip() == "Site"][0]
t = raw.iloc[h + 1:].copy()
t.columns = [str(x).strip() for x in raw.iloc[h]]
t = t.dropna(how="all")
t["Site"] = t["Site"].astype(str).str.strip()
t = t[(t["TYPE"].astype(str).str.strip() == "ST") & t["TIER"].notna()].copy()
t["tier"] = t["TIER"].astype(str).str.extract(r"(\d)")[0].astype(int)
t["grade"] = t["GRADE"].astype(str).str.strip().str.upper()
t["country"] = t["Country"].astype(str).str.strip().str.upper()
assert set(t["grade"]) <= set(GRADE_RANK), f"unknown grade {set(t['grade']) - set(GRADE_RANK)}"
assert set(t["country"]) <= set(ISO), f"unknown country {set(t['country']) - set(ISO)}"
assert t["Site"].is_unique

tier = pd.DataFrame({
    "store_code": t["Site"], "store_name": t["Site Name"].astype(str).str.strip(), "city": t["CITY"].astype(str).str.strip(),
    "country": t["country"], "country_iso": t["country"].map(ISO), "grade": t["grade"], "tier": t["tier"],
    "tier_label": t["tier"].map({1: "Tier 1", 2: "Tier 2", 3: "Tier 3 (NFS)"}), "approver": t["tier"].map(APPROVER),
    "source": "STORE TIER 3.xlsx (11 Dec 2026)",
})
load("cfg_store_tier", tier, "store_code STRING, store_name STRING, city STRING, country STRING, country_iso STRING, "
     "grade STRING, tier INT, tier_label STRING, approver STRING, source STRING")

bak = f"cfg_store_grade_bak_{date.today():%Y%m%d}"
if not sql(f"SHOW TABLES IN {FQ} LIKE '{bak}'")[1]:
    sql(f"CREATE TABLE {FQ}.{bak} AS SELECT * FROM {FQ}.cfg_store_grade")
    print(f"backup: {bak}")
grade = pd.DataFrame({"store_code": tier["store_code"], "country": tier["country"], "grade": tier["grade"],
                      "grade_rank": tier["grade"].map(GRADE_RANK), "store_name": tier["store_name"]})
load("cfg_store_grade", grade, "store_code STRING, country STRING, grade STRING, grade_rank INT, store_name STRING")

# ---------- capacity ----------
cap = pd.read_excel(CAP_FILE, sheet_name="MASTER FILE").iloc[:, :14]
cap.columns = [str(c).strip() for c in cap.columns]
cap["Code"] = cap["Code"].astype(str).str.strip()
for c in ["Option Count", "Total Quantity", "Shop Floor Quantity", "Back Store Quantity"]:
    cap[c] = pd.to_numeric(cap[c], errors="coerce").fillna(0)
for c in ["Division", "Category", "AH1", "Sub Category", "Store Concept", "Region", "Loc Name"]:
    cap[c] = cap[c].astype(str).str.strip()

detail = cap[["Code", "Loc Name", "Store Concept", "Region", "Division", "Category", "Sub Category", "AH1",
              "Option Count", "Total Quantity", "Shop Floor Quantity", "Back Store Quantity"]].copy()
detail.columns = ["store_code", "store_name", "concept", "region", "division", "category", "sub_category", "ah1",
                  "options", "units", "floor_units", "back_units"]
# Capacity is LOCKED since 17 Dec 2026 (NIKE FALL27 Capacity File_v4.xlsx, loaded by load_capacity_v4.py). This script
# would put the earlier file back, so it leaves both capacity tables alone unless --capacity is passed after the schema.
RELOAD_CAP = "--capacity" in sys.argv[2:]
if not RELOAD_CAP:
    print("capacity tables left as they are (locked 17 Dec; pass --capacity after the schema name to reload the old file)")
if RELOAD_CAP:
    load("cfg_store_capacity_detail", detail,
         "store_code STRING, store_name STRING, concept STRING, region STRING, division STRING, category STRING, "
         "sub_category STRING, ah1 STRING, options DOUBLE, units DOUBLE, floor_units DOUBLE, back_units DOUBLE")

agg = (detail.groupby(["store_code", "division"], as_index=False)
       .agg(store_name=("store_name", "first"), concept=("concept", "first"), options=("options", "sum"),
            units=("units", "sum"), floor_units=("floor_units", "sum"), back_units=("back_units", "sum")))
agg["source"] = "Nike Capacity Summary.xlsx"
agg = agg[["store_code", "store_name", "concept", "division", "options", "units", "floor_units", "back_units", "source"]]
if RELOAD_CAP:
    load("cfg_store_capacity", agg, "store_code STRING, store_name STRING, concept STRING, division STRING, options DOUBLE, "
         "units DOUBLE, floor_units DOUBLE, back_units DOUBLE, source STRING")
missing = sorted(set(tier["store_code"]) - set(agg["store_code"]))
print("tier stores with no capacity rows:", missing or "none")

# ---------- business-rule parameters (rulebook P-24..P-30) ----------
params = pd.DataFrame([
    ("CAPACITY_SOFT_PCT", "120", "R-18", "P-24", "Above this % of division unit capacity: no new styles (sizes of held styles allowed)"),
    ("CAPACITY_HARD_PCT", "130", "R-18", "P-24", "Above this %: store receives nothing in the division and gives first. 120 vs 130 open (Q3)"),
    ("SLOW_SELLER_WEEKS", "3", "R-19", "P-25", "Weeks since first arrival in store before a style can be called slow / zero"),
    ("SLOW_SELLER_ST_PCT", "3", "R-19", "P-25", "Style x store sell-through below this % (or no sale) = slow / zero seller"),
    ("SLOW_SELLER_KEEP_UNITS", "2", "R-19", "P-25", "Units a store keeps of a style that sells well there (business: 2-3)"),
    ("DC_SENDS_ABOVE_UNITS", "50", "R-20", "P-26", "Per size: DC holds more than this -> DC sends; else region (country) stores first"),
    ("TIER1_SIZE_MIN", "2", "R-21", "P-27", "Size min, Tier 1"),
    ("TIER1_SIZE_MAX", "5", "R-21", "P-27", "Size max, Tier 1 (above -> approval)"),
    ("TIER2_SIZE_MIN", "1", "R-21", "P-27", "Size min, Tier 2"),
    ("TIER2_SIZE_MAX", "3", "R-21", "P-27", "Size max, Tier 2"),
    ("TIER3_SIZE_MIN", "1", "R-21", "P-27", "Size min, Tier 3 / NFS (assumed = Tier 2, A-17)"),
    ("TIER3_SIZE_MAX", "3", "R-21", "P-27", "Size max, Tier 3 / NFS (assumed = Tier 2, A-17)"),
    ("TIER1_MAX_AGE_MONTHS", "6", "R-22", "P-28", "Non-core stock older than this leaves Tier 1"),
    ("TIER2_MAX_AGE_MONTHS", "9", "R-22", "P-28", "Non-core stock older than this leaves Tier 2"),
    ("TIER3_MIN_AGE_MONTHS", "9", "R-22", "P-28", "NFS holds stock aged 9-18 months"),
    ("TIER3_MAX_AGE_MONTHS", "18", "R-22", "P-28", "Older than this leaves all doors for the DC"),
    ("CORE_SEASON_TAGS", "CORE,YEAR", "R-22", "A-14", "Season tags exempt from the age ladder. Carry-forward (xxCF) open (Q1)"),
    ("INSEASON_ST_TARGET_PCT", "65", "R-23", "P-29", "Sell-through target per style over its PLC"),
    ("STOCK_HEALTH_CORE_PCT", "95", "R-24", "P-30", "Size availability target, core (Release 2)"),
    ("STOCK_HEALTH_INSEASON_PCT", "90", "R-24", "P-30", "Size availability target, in-season (Release 2)"),
    ("BUSINESS_RULES_ON", "Y", "R-17", "P-31", "Master switch for the business rules of 8 Dec (dev)"),
    ("NIKE_BRANDS_ONLY", "Y", "R-26", "P-31", "Engine universe = Nike brands only (12 Dec); other banners later"),
    ("APO_CAPACITY_TARGET_PCT", "120", "R-26", "P-31", "APO pulls a store division back to this % of capacity"),
    ("AGE_BASIS", "LAST_GRN", "R-22", "A-14", "LAST_GRN = months since the store last received the style (14 Dec, for now; "
                                              "business to confirm). SEASON_FIRST_SALE = earlier of season start and first sale"),
], columns=["param_name", "param_value", "rule_id", "rulebook_id", "notes"])
params["set_on"] = "2026-12-12"
params["source"] = "Business comments 8 Dec (Gagan) / tiering mandate"
load("cfg_business_rules", params, "param_name STRING, param_value STRING, rule_id STRING, rulebook_id STRING, notes STRING, "
     "set_on STRING, source STRING")
print("done")
