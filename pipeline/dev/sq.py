"""Ad-hoc SQL against the warehouse: statements on stdin separated by ';;'. Prints pipe-separated rows."""
import os, sys
os.environ["PATH"] = os.path.expanduser("~/.local/bin") + ":" + os.environ["PATH"]
from databricks.sdk import WorkspaceClient
w = WorkspaceClient(profile="gmg-sso")
def sql(q):
    r = w.statement_execution.execute_statement(warehouse_id="1c9706d9594f1f2f", statement=q, wait_timeout="50s")
    while r.status.state.value in ("PENDING", "RUNNING"):
        r = w.statement_execution.get_statement(r.statement_id)
    if r.status.state.value != "SUCCEEDED":
        raise RuntimeError(f"{q[:90]}: {r.status.error.message if r.status.error else r.status.state}")
    cols = [c.name for c in r.manifest.schema.columns]
    return cols, (r.result.data_array if r.result and r.result.data_array else [])
if __name__ == "__main__":
    for stmt in [s for s in sys.stdin.read().split(';;') if s.strip()]:
        cols, rows = sql(stmt); print(" | ".join(cols))
        for x in rows[:300]: print(" | ".join("" if v is None else str(v) for v in x))
        print('---')
