"""Export the latest engine run's moves list to Excel (same workbook as the app's sidebar export).

Usage: python export_moves.py <out.xlsx>     (NIKE_SCHEMA defaults to nike_consolidation_dev)
"""
import os
import sys

os.environ.setdefault("NIKE_SCHEMA", "nike_consolidation_dev")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "build", "app"))
import moves_export
import wb_io

run = wb_io.latest_run()
open(sys.argv[1], "wb").write(moves_export.build(run))
print(f"run {run['run_id']} · stock as at {run['as_of_date']} -> {sys.argv[1]}")
