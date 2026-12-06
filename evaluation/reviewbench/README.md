# Finding-level evaluation

This evaluator measures actual findings on real, pinned pull requests. It is independent of
`evaluation/run_eval.py`: the original 180-case split and Brick 2 metric formulas remain unchanged.
No model-quality results are bundled or inferred from software tests.

## Dataset and scope

The imported ReviewBench corpus is pinned to commit
`86b8fd643e7bbcf41d1cdddd54cc450a420075d1`. It contains 219 real PRs from 187 repositories:
203 multi-file changes and 140 changes larger than 300 lines. The selected reference set has
831 high/medium findings in security, correctness, reliability, performance, and API architecture,
restricted to upstream labels of `introduced-by-pr`. Low-severity and style feedback is excluded.
This is a scoped local evaluation, not the official ReviewBench scoring protocol or leaderboard.

The imported files live in `evaluation/benchmarks/reviewbench/v1/`. Every repository is assigned
to exactly one split using a versioned hash policy: 127 development PRs, 49 calibration PRs,
and 43 final-test PRs. Reference counts are 497, 147, and 187 respectively. Do not train on this
corpus: it is evaluation-only. Deduplicate any future training corpus against repository,
commit, CVE where available, and normalized function identities. Forks and semantic duplicates
need additional auditing; repository grouping alone does not eliminate all contamination.

Sources and limitations:

- [ReviewBench source and license](https://github.com/review-bench/ReviewBench).
- [Upstream methodology](https://github.com/review-bench/ReviewBench/blob/main/docs/METHODOLOGY.md).
- References inherit upstream judgments, including model-produced findings and classifier
  labels. They are not an independently revalidated, exhaustive list of bugs.
- Zero references does not mean a clean PR. No imported case is marked `reviewed_clean`.
  Noise on independently reviewed clean PRs is unavailable until a separately curated corpus exists.
- Public code can have appeared in model pretraining. A held-out split cannot rule that out.
- Upstream source repositories retain their own licenses. The importer preserves the benchmark's
  MIT notice; it does not relicense source snapshots.
- Current pipeline context contains changed head files and their existing AST slices. Of the
  references, 575 require related-file context and 57 require broader project context. Scores
  must disclose this context limitation. Future retrieval experiments should version the policy.

Inspect or reproduce the dataset from the repository root:

```bash
export PYTHONPATH=backend:.
backend/.venv/bin/python -m evaluation.reviewbench inspect \
  --dataset evaluation/benchmarks/reviewbench/v1

curl -fL 'https://codeload.github.com/review-bench/ReviewBench/tar.gz/86b8fd643e7bbcf41d1cdddd54cc450a420075d1' \
  -o /tmp/reviewbench.tar.gz
backend/.venv/bin/python -m evaluation.reviewbench import \
  --archive /tmp/reviewbench.tar.gz --out evaluation/work/reviewbench-rebuilt
```

The importer checks the archive SHA-256 before reading it and never extracts or runs archive
contents. It records source hashes, case/reference hashes, selection policy, and attribution.

## Prepare real code

```bash
backend/.venv/bin/python -m evaluation.reviewbench prepare \
  --dataset evaluation/benchmarks/reviewbench/v1 --split development \
  --case-id brianc_node-postgres_3650-b922f0dd \
  --cache evaluation/work/git --out evaluation/work/prepared

backend/.venv/bin/python -m evaluation.reviewbench prepare \
  --dataset evaluation/benchmarks/reviewbench/v1 --split development \
  --case-id nipoppy_nipoppy_964-9421a714 \
  --cache evaluation/work/git --out evaluation/work/prepared
```

Omit `--case-id` to prepare a complete split. Network access to the benchmark mirrors is required.
Preparation reads exact base/head Git objects without checkout, hooks, submodules, installing
dependencies, or executing repository code. Large files, unsupported special files, inaccessible
commits, and budget violations fail visibly. Existing prepared cases are skipped; the runner
rechecks identity and diff checksum. No silent truncation is allowed during preparation.

The reviewer consumes only the prepared PR source, never private reference files. This adapter
only invokes the existing HTTP inference pipeline; it does not give a shell agent access to the
dataset directory. If adding an external agent adapter, isolate it in a separate sandbox with
read-only source and no labels, host credentials, metadata access, or outbound access to benchmark
answers. Do not execute benchmark code on the OCI runner that owns the artifact-writing identity.

## Run experiments

The four example configs use the same two real development PRs as a cheap smoke roster. One
has 568 changed lines across six files. This roster validates operation; it is not a quality benchmark.
Set `case_ids` to an empty list to run the complete configured split. Set the actual model revision
before model runs. The endpoint's `/models` response is saved, but an alias alone cannot attest
which weights are deployed. Preserve deployment model and container hashes separately.

The Node.js case is also a context-budget stress test. When a PR's finder prompt exceeds the
configured prompt character guard, the evaluator greedily partitions hunks (with matching AST
chunks and SAST hints) into multiple finder batches before verifying and deduplicating candidates;
only an individual hunk that exceeds the budget on its own records an incomplete review. To check
model connectivity cheaply, first use only the smaller `nipoppy` case. Improving context selection
is a reviewer experiment to measure separately; increasing declared context length without matching
the inference server's actual capacity is not a valid fix.

```bash
backend/.venv/bin/python -m evaluation.reviewbench run \
  --dataset evaluation/benchmarks/reviewbench/v1 --prepared evaluation/work/prepared \
  --config evaluation/reviewbench/configs/sast.json --out evaluation/runs/sast-001

export VLLM_BASE_URL='http://127.0.0.1:8001/v1'
# Supply VLLM_API_KEY through the process environment if the endpoint requires it.
backend/.venv/bin/python -m evaluation.reviewbench run \
  --dataset evaluation/benchmarks/reviewbench/v1 --prepared evaluation/work/prepared \
  --config evaluation/reviewbench/configs/single_verified.json \
  --out evaluation/runs/single-verified-001
```

Modes are `sast`, `single`, `single_verified`, and `multi_verified`. Verified modes run the real
dedupe/rank stage. Traces preserve finder candidates, individual verifier outputs, ranked findings,
exact prompts, responses, context, errors, and endpoint token usage. No GitHub publishing,
application persistence, sandbox execution, or LoRA routing is enabled by this evaluator.

Each run has an exclusive output directory, deterministic per-repeat shuffle, code/rules/dependency
fingerprint, effective pipeline settings, case roster, dataset fingerprint, and completion marker.
Model runs check endpoint model availability before beginning. Missing preparation and case failures
are saved as errors and remain in evaluation denominators. Interrupted runs lack a completion marker
and cannot be scored. Start a new run directory after fixing a failure. Runs are sequential at case
level; internal finder/verifier concurrency still applies. Cache state is not reset or assumed cold.

Never put API keys in experiment JSON, Terraform, source control, or result names. Traces contain
source code and model outputs and belong in private artifact storage.

## Adjudicate and score

```bash
backend/.venv/bin/python -m evaluation.reviewbench queue \
  --dataset evaluation/benchmarks/reviewbench/v1 --run evaluation/runs/single-verified-001 \
  --out evaluation/work/adjudication-001
```

Review `queue.json` against pinned source. The display omits model names and confidence. Reference
producer metadata is retained for auditing, so this is only partial blinding. Copy
`judgments.template.jsonl` to `judgments.jsonl`, then complete every entry, including retained
findings below the publication threshold and refuted findings. Use independent human adjudicators
for ambiguous cases and record disagreement resolution outside the final ledger.

Allowed labels:

- `match`: same root cause, affected code and failure mechanism as `reference_id`.
- `duplicate`: repeats an existing primary match in the same case/repeat; cite its reference ID.
- `valid_unlisted`: independently verified, in-scope defect missing from the reference set.
- `false_positive`: incorrect defect claim, even when another real bug exists in that PR.
- `out_of_scope`: style, pre-existing, or other feedback below the declared review scope.

Every entry needs an adjudicator and an evidence-based rationale. Matching is never inferred from
line overlap or CWE alone. An empty ledger is valid only when the run retained no findings.
The scorer refuses missing judgments, duplicate ledger keys, cross-case matches, double credit,
changed outcome artifacts, incomplete rosters, and dataset mismatches.

```bash
backend/.venv/bin/python -m evaluation.reviewbench score \
  --dataset evaluation/benchmarks/reviewbench/v1 --run evaluation/runs/single-verified-001 \
  --adjudication evaluation/work/adjudication-001 --out evaluation/runs/report-001.json
```

Reference precision is unique matched reference bugs / emitted comments. Adjudicated precision
also credits valid unlisted findings. Duplicates count as comment burden and earn no second credit.
Recall is matched references / all selected references, including cases with review errors.
Pre-existing and refuted findings are excluded from publication. Empty-output precision is null,
not 100%. Reports include per-repeat metrics, reference recall by severity/category/context,
completion rate, P50/P95 latency, tokens, and repository-clustered bootstrap intervals. A single
repository has no bootstrap interval. Missing completion usage is null, never an invented zero.
Prompt-token totals are also null when any call lacks endpoint-reported usage.
No monetary, GPU-memory, energy, or model-training contamination claim is inferred.

## Calibrate and compare

Development/calibration reports include a threshold curve at 0/40/60/80/90/100. Final-test reports
do not expose a tuning curve. Choose the threshold on calibration data, save its artifact, and copy
the chosen value into the final-test experiment config before running with `--allow-test`.

```bash
backend/.venv/bin/python -m evaluation.reviewbench calibrate \
  --report evaluation/runs/calibration-report.json --minimum-precision 0.9 \
  --minimum-findings 20 --out evaluation/runs/publication-threshold.json

backend/.venv/bin/python -m evaluation.reviewbench compare \
  --reports evaluation/runs/report-single.json evaluation/runs/report-multi.json \
  --out evaluation/runs/comparison.json
```

Calibration uses observed precision and a minimum comment count, not a correctness guarantee.
Comparison rejects mismatched datasets, scoring versions, thresholds, splits, and case/repeat
rosters. Compare models and pipelines at equal inputs; also run budget-matched experiments before
attributing gains to architecture. Bootstrap intervals are descriptive, not a paired significance test.

Do not inspect final-test errors while continuing to claim it is untouched. New tuning requires
a new independent test set. Public benchmark results should be supplemented with privately held,
independently reviewed PRs and clean controls before making production or state-of-the-art claims.

## Verification

```bash
backend/.venv/bin/pytest tests/evaluation tests/brick2 -q
PYTHONPATH=backend backend/.venv/bin/mypy --config-file backend/pyproject.toml backend/app evaluation
backend/.venv/bin/ruff check --config backend/pyproject.toml evaluation/reviewbench tests/evaluation
```

Integrity tests use synthetic contracts to exercise known scoring outcomes. They do not contribute
samples or accuracy measurements to the real benchmark.
