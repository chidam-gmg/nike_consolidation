# COMMAND ----------
# MAGIC %md ### Run: launch history -> back-test (last spring) -> forecast the target season -> nl_ tables

# COMMAND ----------
import uuid
from datetime import datetime, timezone
RUN_ID = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
L = spark.sql(LAUNCH).toPandas()
A0 = spark.sql(ATTRS).toPandas()
C = spark.sql(COLOUR).toPandas()
try:
    TG = spark.sql(IMAGE_TAGS_SQL).toPandas()
except Exception as e:                       # no image tags yet: every style uses the attribute fallback
    print("no image tags:", e); TG = None
try:
    EM = spark.sql(EMBEDDINGS_SQL).toPandas()
except Exception as e:
    print("no image embeddings:", e); EM = None
EV = spark.sql(EVER_SOLD).toPandas()
try:
    LS = spark.sql(LINE_SHEET).toPandas()
except Exception as e:                       # no Nike catalogue loaded: launch week + 13 weeks from last year's pattern
    print("no line sheet:", str(e)[:120]); LS = None
try:
    RV = spark.sql(REVIEW).toPandas()
    EXCLUDE = RV.groupby("parent")["analogue"].agg(set).to_dict()
except Exception as e:                       # no buyer review yet
    print("no analogue review:", str(e)[:120]); EXCLUDE = {}
print("buyer-rejected look-alikes:", sum(len(v) for v in EXCLUDE.values()), "on", len(EXCLUDE), "styles")
SEASONS_RUN = target_seasons(A0, TARGET_FROM_YEAR)
print("target seasons:", SEASONS_RUN, "· schema:", FQ)
o = run(L, A0, C, SEASONS_RUN, TG, EM, ever=EV, line_sheet=LS, exclude=EXCLUDE)
print(o["classes"].pivot_table(index=["season_key", "division"], columns="history_class", values="styles", fill_value=0))


def save(pdf, table):
    pdf = pdf.copy()
    for c in pdf.columns:
        if pdf[c].dtype == object:
            pdf[c] = pdf[c].astype(str).replace({"nan": None, "None": None})
    pdf["run_id"] = RUN_ID
    spark.createDataFrame(pdf).write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{FQ}.{table}")
    print(table, len(pdf))


for name, table in (("styles", "nl_forecast"), ("country", "nl_forecast_country"), ("weekly", "nl_forecast_weekly"),
                    ("analogues", "nl_analogues"), ("backtest", "nl_backtest"),
                    ("weights", "nl_weights"), ("classes", "nl_class_counts")):
    save(o[name], table)
