#!/usr/bin/env bash
set -euo pipefail
umask 077

: "${EVAL_DATASET:?Set an absolute dataset directory}"
: "${EVAL_PREPARED:?Set an absolute prepared-case directory}"
: "${EVAL_CONFIG:?Set an absolute experiment JSON path}"
: "${EVAL_RUNS:=/opt/triagelens/runs}"
repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
python_bin="${repo_root}/backend/.venv/bin/python"
export PYTHONPATH="${repo_root}/backend:${repo_root}"

# Scheduled work must never consume the final test split.
"${python_bin}" -c 'import json,sys; c=json.load(open(sys.argv[1])); assert c["split"] == "development", "Scheduled runs require development split"' "${EVAL_CONFIG}"
mkdir -p -- "${EVAL_RUNS}"
run_id="$(date -u +%Y%m%dT%H%M%SZ)-$("${python_bin}" -c 'import uuid; print(uuid.uuid4().hex[:12])')"
run_dir="${EVAL_RUNS}/${run_id}"
"${python_bin}" -m evaluation.reviewbench run \
  --dataset "${EVAL_DATASET}" --prepared "${EVAL_PREPARED}" \
  --config "${EVAL_CONFIG}" --out "${run_dir}"
printf 'Run evidence: %s\n' "${run_dir}"

# Upload is explicit and independent of scoring. No model-derived verdict is auto-approved.
if [[ -n "${EVAL_BUCKET:-}" && -n "${EVAL_NAMESPACE:-}" ]]; then
  : "${OCI_BIN:?Set the absolute OCI CLI executable path to enable upload}"
  while IFS= read -r -d '' artifact; do
    object_name="runs/${run_id}/${artifact#"${run_dir}/"}"
    "${OCI_BIN}" os object put --auth instance_principal \
      --namespace-name "${EVAL_NAMESPACE}" --bucket-name "${EVAL_BUCKET}" \
      --name "${object_name}" --file "${artifact}" --if-none-match '*' --force
  done < <(find "${run_dir}" -type f -print0)
fi
