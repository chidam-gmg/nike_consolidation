#!/usr/bin/env bash
# Rebuilds claude_project_pack/ — the files business leaders' Claude Project answers from.
# Run from the repo root after any logic change:   bash build_claude_pack.sh
# Then in the Claude Project: remove the old files from Project knowledge and upload everything in claude_project_pack/.
set -euo pipefail
cd "$(dirname "$0")"
OUT="claude_project_pack"
mkdir -p "$OUT"

FILES=(
  Engine_Rulebook.md
  Business_Overview.md
  TECH_DEBT.md
  pipeline/job/nike_stock_movement_pipeline.json
  pipeline/notebooks/00_config_validation.py
  pipeline/notebooks/01_effective_stock.py
  pipeline/notebooks/01b_business_inputs.py
  pipeline/notebooks/02_ros_cover_classify.py
  pipeline/notebooks/03_pools_guards.py
  pipeline/notebooks/04_match_size.py
  pipeline/notebooks/05_size_curve.py
  pipeline/notebooks/06_score_output.py
  pipeline/notebooks/07_history_archive.py
  pipeline/notebooks/08_receiver_guard.py
  pipeline/notebooks/09_apo.py
  pipeline/notebooks/09b_lm_views.py
  pipeline/notebooks/10_replen_demand.py
  pipeline/notebooks/11_replen_ration.py
  pipeline/notebooks/12_replen_output.py
  pipeline/notebooks/13_replen_history.py
  pipeline/notebooks/20_plc_scorecard.py
)
for f in "${FILES[@]}"; do cp -f "$f" "$OUT/$(basename "$f")"; done
cp -f databricks_table_dictionary "$OUT/databricks_table_dictionary.md"

# Refuse to ship anything that looks like a credential
if grep -n -i -E "dapi[0-9a-f]{8}|client_secret|password\s*=|token\s*=\s*['\"]" "$OUT"/* ; then
  echo "STOP: possible credential found above — remove it before uploading." >&2; exit 1
fi

BRANCH=$(git --no-optional-locks rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)
COMMIT=$(git --no-optional-locks rev-parse --short HEAD 2>/dev/null || echo unknown)
DIRTY=$(git --no-optional-locks status --porcelain -- pipeline/notebooks Engine_Rulebook.md 2>/dev/null | wc -l | tr -d ' ')
cat > "$OUT/PACK_INFO.md" <<EOF
# Pack info
- Built: $(date '+%Y-%m-%d %H:%M %Z')
- Source: local working copy, branch \`$BRANCH\`, commit \`$COMMIT\`, $DIRTY uncommitted engine/rulebook file change(s) included
- The live job (07:15 GST daily, the engine called "dev" before 17 Dec 2026) runs these notebooks in the Databricks workspace; this pack is a copy of the local code on the date above.
EOF
echo "Pack ready: $OUT/ ($(ls "$OUT" | wc -l | tr -d ' ') files). Upload all of them to the Claude Project."
