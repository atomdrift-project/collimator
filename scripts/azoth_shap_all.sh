#!/usr/bin/env bash
# Regenerate per-route SHAP importance for every route in a bundle, several at a time.
#
#   azoth_shap_all.sh ROOT DB SCAN_LIMIT [PARALLEL] [PYTHON]
#
# Each route is an independent `collimator explain` over its own booster, so they run in
# parallel (the 2026-12-02 serial loop took 77 min with the host mostly idle). Stops
# launching new routes after the first failure and exits non-zero, like the loop it replaces.
set -uo pipefail
root=$1 db=$2 limit=$3 parallel=${4:-6} python=${5:-.venv/bin/python}
[[ $parallel =~ ^[1-9][0-9]*$ ]] || { echo "azoth-shap: PARALLEL must be a positive integer" >&2; exit 2; }

explain_one() {
    local d=$1 m
    m="$d/models/seed_42.txt"; [[ -f $m ]] || m="$d/model.txt"
    if [[ ! -f $m ]]; then echo "azoth-shap: skip $d (no .txt booster)"; return 0; fi
    echo "azoth-shap: $d"
    "$python" -m collimator explain --db "$db" --model "$m" --spec "$d/feature_spec.json" \
        --output "$d" --scan-limit "$limit" || { echo "azoth-shap: FAILED $d" >&2; return 255; }
}
export -f explain_one
export db limit python

for d in "$root"/general "$root"/filegroups/* "$root"/filetypes/*; do
    [[ -d $d && -f $d/feature_spec.json ]] && printf '%s\0' "$d"
done | xargs -0 -n1 -P "$parallel" bash -c 'explain_one "$1"' _
status=$?
(( status == 0 )) || { echo "azoth-shap: a route failed (xargs status $status)" >&2; exit 1; }
