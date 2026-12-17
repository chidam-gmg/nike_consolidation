"""Load the TRASIX season files (business, 17 Dec 2026) into cfg_article_launch_trasix: one row per Nike article number
PER SEASON it is listed in, with that season's Retail Intro Date. A carry-over gets a new life each season (rulebook
A-18), so every listing is kept. Stop-gap until the launch date is kept in the SAP article master (TECH_DEBT TD-17).

Folder: business_inputs_11_dec/launch_dates_nike_26_27/*.xlsx (SP26 ... FA27, 'Retail Intro Date' column, day first).
An article listed twice in one season file keeps that season's earliest date.
The workbooks carry a style sheet openpyxl cannot read, so the sheet XML is read directly.

    python load_launch_dates.py            # read and summarise only
    python load_launch_dates.py --apply    # (re)write the table
"""
import os, sys, glob, re, zipfile, datetime, collections
import xml.etree.ElementTree as ET
import sq

FQ = "sports_analytics_test.nike_consolidation_dev"
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC = os.path.join(ROOT, "business_inputs_11_dec", "launch_dates_nike_26_27")
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def rows(path):
    with zipfile.ZipFile(path) as z, z.open("xl/worksheets/sheet0.xml") as f:
        for _, el in ET.iterparse(f, events=("end",)):
            if el.tag == NS + "row":
                r = {}
                for c in el:
                    if c.get("t") == "inlineStr":
                        v = "".join(x.text or "" for x in c.iter(NS + "t"))
                    else:
                        ve = c.find(NS + "v"); v = ve.text if ve is not None else None
                    r[re.match(r"[A-Z]+", c.get("r")).group(0)] = v
                yield r
                el.clear()


def day_first(v):
    m = re.match(r"^(\d{2})[-/](\d{2})[-/](\d{4})$", (v or "").strip())
    try:
        return datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else None
    except ValueError:
        return None


best = {}          # (article number, season) -> intro date
bad = collections.Counter()
for p in sorted(glob.glob(os.path.join(SRC, "*.xlsx"))):
    season = os.path.basename(p)[:4]
    it = rows(p); hdr = {v: k for k, v in next(it).items()}
    for r in it:
        art = (r.get(hdr["Article Number"]) or "").strip().upper()
        d = day_first(r.get(hdr["Retail Intro Date"]))
        if not art or d is None or "'" in art:
            bad[season] += 1
            continue
        best[(art, season)] = min(best.get((art, season), d), d)
arts = collections.Counter(a for a, _ in best)
print(f"rows {len(best)}, articles {len(arts)}; rows with no usable intro date {dict(bad)}; "
      f"intro dates {min(best.values())} .. {max(best.values())}; in more than one season {sum(n > 1 for n in arts.values())}")

if "--apply" in sys.argv:
    sq.sql(f"""CREATE OR REPLACE TABLE {FQ}.cfg_article_launch_trasix (article_number STRING, season STRING, retail_intro_date DATE,
               source STRING, loaded_on DATE)
               COMMENT 'Nike TRASIX season files: Retail Intro Date per article number and season listed. Stop-gap until the SAP article master holds the launch date.'""")
    items = sorted(best.items())
    for i in range(0, len(items), 4000):
        vals = ",\n".join(f"('{a}', '{s}', DATE'{d}', 'TRASIX ALL CATG (17 Dec 2026)', current_date())" for (a, s), d in items[i:i + 4000])
        sq.sql(f"INSERT INTO {FQ}.cfg_article_launch_trasix VALUES {vals}")
    print("written:", sq.sql(f"""SELECT COUNT(*), COUNT(DISTINCT article_number), MIN(retail_intro_date), MAX(retail_intro_date),
                                        (SELECT COUNT(*) FROM (SELECT article_number, season FROM {FQ}.cfg_article_launch_trasix GROUP BY 1, 2 HAVING COUNT(*) > 1))
                                 FROM {FQ}.cfg_article_launch_trasix""")[1])
