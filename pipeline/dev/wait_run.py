"""Wait for a Databricks job run and print each task's result (and errors). Usage: python wait_run.py <run_id>"""
import os
import sys
import time

os.environ["PATH"] = os.path.expanduser("~/.local/bin") + ":" + os.environ["PATH"]
from databricks.sdk import WorkspaceClient

w = WorkspaceClient(profile="gmg-sso")
rid = int(sys.argv[1])
while True:
    r = w.jobs.get_run(rid)
    if r.state.life_cycle_state.value in ("TERMINATED", "INTERNAL_ERROR", "SKIPPED"):
        break
    time.sleep(30)
print(r.state.result_state, r.state.state_message)
for t in r.tasks:
    print(t.task_key, t.state.result_state, (t.state.state_message or "")[:300])
    if t.state.result_state and t.state.result_state.value != "SUCCESS":
        try:
            o = w.jobs.get_run_output(t.run_id)
            print("ERR", (o.error or "")[:1500])
        except Exception as e:
            print(e)
