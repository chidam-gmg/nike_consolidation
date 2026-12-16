"""Load the business team's category converter (NIKE Business Converter.xlsx, sheet 'Converter') into
<schema>.cfg_category_converter. Key = Brand + Category Description + Gender + Division (SAP RF_BNDID + /BIC/ZRWGH3_T +
/BIC/ZCHWGH5 + /BIC/ZRWGH2_T), the same join the engine uses (01_effective_stock, 06_score_output).
Fix applied: 'MENS TRAINING' -> 'TRAINING MENS' (one row, NIKE FITNESS MENS FOOTWEAR; every other row uses TRAINING MENS).
Run from build/app:  NIKE_SCHEMA=nike_consolidation_dev PYTHONPATH=. python ../../pipeline/dev/load_business_converter.py"""
import sys
import pandas as pd
import databricks_io as d

SRC = sys.argv[1] if len(sys.argv) > 1 else "../../NIKE Business Converter.xlsx"
T = f"{d.FQ}.cfg_category_converter"
COLS = {"ConverterKey": "converter_key", "Brand": "brand", "Category Description": "category_description",
        "S.Category Description": "sub_category_description", "Gender": "gender", "Division Description": "division_description",
        "AH1 Text": "ah1_text", "AH2 Text": "ah2_text", "AH3 Text": "ah3_text", "Business Category": "business_category",
        "Business Brand": "business_brand", "BU Business Category": "bu_business_category", "BU": "bu"}
FIX = {"MENS TRAINING": "TRAINING MENS"}

cv = pd.read_excel(SRC, sheet_name="Converter").rename(columns=COLS)[list(COLS.values())]
cv["business_category"] = cv["business_category"].replace(FIX)
cv["bu_business_category"] = cv["bu_business_category"].replace({f"NIKE {k}": f"NIKE {v}" for k, v in FIX.items()})
assert cv["converter_key"].is_unique, "duplicate converter keys"
lit = lambda v: "NULL" if pd.isna(v) else "'" + str(v).strip().replace("'", "''") + "'"
vals = ",\n".join("(" + ", ".join(lit(r[c]) for c in COLS.values()) + ")" for _, r in cv.iterrows())
d.run_sql(f"CREATE OR REPLACE TABLE {T} AS SELECT * FROM VALUES {vals} AS v({', '.join(COLS.values())})")
print(d.run_sql(f"SELECT COUNT(*) AS rows, COUNT(DISTINCT business_category) AS categories FROM {T}"))
