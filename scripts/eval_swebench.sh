#!/usr/bin/env bash
# ABOUTME: Runs agent_swebench on the SWE-bench tasks of the moulinette exam pool and prints a summary.
# ABOUTME: Each task is dumped, solved under a hard timeout, then validated (correctness + metrics).
# ABOUTME: Files go to evaluations/swebench/YYYY-MM-DD_HH-MM-SS/<task_id>/, the layout imposed by the subject (VI.5).
# ABOUTME: Each run also has a summary.csv and a run_info.txt, next to its task directories.
set -uo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The moulinette project root, NOT the inner package directory (see eval_mbpp.sh).
MOULINETTE="${MOULINETTE:-$AGENT_DIR/../moulinette}"
# The 6 tasks of the moulinette EXAM_POOL (SEED_POOL + sympy__sympy-14711).
DEFAULT_IDS="django__django-11066 pydata__xarray-4629 scikit-learn__scikit-learn-13439 sympy__sympy-13480 sympy__sympy-18189 sympy__sympy-14711"
IDS="$DEFAULT_IDS"
# Doit rester egal a TIME_LIMIT_SECONDS de agent_swebench.py.
TIME_LIMIT=900
OUT_DIR="$AGENT_DIR/evaluations"
MODEL_ARGS=()

usage() {
	cat <<'USAGE'
Usage: scripts/eval_swebench.sh [options]

  -i "ID ..."    instance ids (default: the 6 tasks of the exam pool)
  -t SECONDS     hard time limit per task (default: 900)
  -o DIR         base output directory (default: evaluations/); each run
                 writes to its own DIR/swebench/<date>/ subdirectory
  -m NAME        model name passed to agent_swebench
  -u URL         provider url passed to agent_swebench
  -h             this help

Environment:
  MOULINETTE     path to the moulinette project root (default: ../moulinette)
USAGE
}

while getopts "i:t:o:m:u:h" opt; do
	case "$opt" in
		i) IDS="$OPTARG" ;;
		t) TIME_LIMIT="$OPTARG" ;;
		o) OUT_DIR="$OPTARG" ;;
		m) MODEL_ARGS+=(--model-name "$OPTARG") ;;
		u) MODEL_ARGS+=(--provider-url "$OPTARG") ;;
		h) usage; exit 0 ;;
		*) usage; exit 2 ;;
	esac
done

if [ ! -f "$MOULINETTE/pyproject.toml" ]; then
	echo "Error: $MOULINETTE is not the moulinette project root" \
		"(no pyproject.toml)." >&2
	exit 1
fi

COMMIT="$(git -C "$AGENT_DIR" rev-parse --short HEAD 2>/dev/null || echo nogit)"
[ -n "$(git -C "$AGENT_DIR" status --porcelain 2>/dev/null)" ] && COMMIT="$COMMIT-dirty"
STARTED="$(date +%Y-%m-%d_%H-%M-%S)"

mkdir -p "$OUT_DIR" || exit 1
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
RUN_DIR="$OUT_DIR/swebench/$STARTED"
mkdir -p "$OUT_DIR/swebench" || exit 1
# No -p: an existing run directory must not be reused.
mkdir "$RUN_DIR" || exit 1
SUMMARY="$RUN_DIR/summary.csv"

moulinette() {
	(cd "$MOULINETTE" && env -u VIRTUAL_ENV uv run python -m moulinette "$@")
}

# shellcheck disable=SC2206
TASK_IDS=($IDS)

cat > "$RUN_DIR/run_info.txt" <<INFO
date: $STARTED
commit: $COMMIT
tasks: ${TASK_IDS[*]}
time_limit: $TIME_LIMIT
model_args: ${MODEL_ARGS[*]-}
INFO

echo "Tasks: ${TASK_IDS[*]}"
echo "Commit: $COMMIT — time limit: ${TIME_LIMIT}s per task"
echo "Results in $RUN_DIR"
echo

# Appends one task to summary.csv as soon as it is over.
# Arguments: task id, overall, correctness, metrics, elapsed seconds.
record() {
	python3 -I - "$SUMMARY" "$RUN_DIR/$1/solution.json" "$@" <<'PY'
import csv, json, re, sys

summary, solution, task_id, overall, correctness, metrics, elapsed = sys.argv[1:]
try:
    with open(solution) as f:
        data = json.load(f)
except Exception:
    data = {}

error = " ".join(str(data.get("error") or "").split())
if overall == "PASSED":
    cause = ""
elif not data:
    cause = overall
elif not data.get("success"):
    tag = re.match(r"\[(\w+)\]", error)
    cause = tag.group(1) if tag else error.split(":")[0] or "no final answer"
elif correctness == "FAILED":
    cause = "wrong solution"
elif metrics != "VALID":
    cause = "invalid metrics"
else:
    cause = "unknown"

seconds = data.get("total_time_seconds", elapsed)
models = sorted({step["model_name"] for step in data.get("steps", [])})
with open(summary, "a", newline="") as f:
    csv.writer(f).writerow([
        task_id, overall, correctness, metrics,
        data.get("iterations", "-"),
        "-" if seconds == "-" else f"{float(seconds):.1f}",
        data.get("total_input_tokens", "-"),
        data.get("total_output_tokens", "-"),
        " ".join(models), cause, error,
    ])
PY
}

echo "task_id,overall,correctness,metrics,iterations,time_s,tokens_in,tokens_out,models,cause,error" > "$SUMMARY"
PASSED=0
FAILED=0

for id in "${TASK_IDS[@]}"; do
	task_dir="$RUN_DIR/$id"
	task_file="$task_dir/task.json"
	solution_file="$task_dir/solution.json"
	# Both logs cover the whole task: dump, agent, then validation.
	stdout_log="$task_dir/stdout.log"
	stderr_log="$task_dir/stderr.log"
	mkdir -p "$task_dir"
	rm -f "$solution_file"
	: > "$stdout_log"
	: > "$stderr_log"

	printf 'Task %-36s ' "$id"

	if ! moulinette dump swebench --task-id "$id" --output "$task_file" >> "$stdout_log" 2>> "$stderr_log"; then
		echo "DUMP ERROR"
		record "$id" "DUMP ERROR" - - -
		FAILED=$((FAILED + 1))
		continue
	fi

	start=$(date +%s.%N)
	moulinette run_agent --time-limit "$TIME_LIMIT" \
		--cmd "uv run --directory $AGENT_DIR python -m agent_swebench --task-file $task_file --output $solution_file ${MODEL_ARGS[*]-}" \
		>> "$stdout_log" 2>> "$stderr_log"
	agent_status=$?
	elapsed=$(python3 -I -c "print(f'{$(date +%s.%N) - $start:.1f}')")

	if [ ! -s "$solution_file" ]; then
		if [ "$agent_status" -eq 124 ]; then
			verdict="TIMEOUT"
		else
			verdict="AGENT ERROR ($agent_status)"
		fi
		printf '%s\n' "$verdict"
		record "$id" "$verdict" - - "$elapsed"
		FAILED=$((FAILED + 1))
		continue
	fi

	validate_out="$(moulinette validate swebench "$task_file" "$solution_file" 2>> "$stderr_log")"
	clean_out="$(printf '%s' "$validate_out" | sed 's/\x1b\[[0-9;]*m//g')"
	printf '%s\n' "$clean_out" >> "$stdout_log"

	correctness=$(printf '%s\n' "$clean_out" | grep -m1 '^Correctness:' | awk '{print $2}')
	metrics=$(printf '%s\n' "$clean_out" | grep -m1 '^Metrics:' | awk '{print $2}')
	overall=$(printf '%s\n' "$clean_out" | grep -m1 '^Overall:' | awk '{print $2}')
	[ -z "$correctness" ] && correctness="?"
	[ -z "$metrics" ] && metrics="?"
	[ -z "$overall" ] && overall="?"

	if [ "$overall" = "PASSED" ]; then
		PASSED=$((PASSED + 1))
	else
		FAILED=$((FAILED + 1))
	fi

	printf '  -> correctness=%s metrics=%s overall=%s (%ss)\n' \
		"$correctness" "$metrics" "$overall" "$elapsed"
	record "$id" "$overall" "$correctness" "$metrics" "$elapsed"
done

echo
python3 -I - "$SUMMARY" <<'PY'
import collections, csv, sys

with open(sys.argv[1], newline="") as f:
    rows = list(csv.DictReader(f))

line = "{:<36} {:<14} {:<12} {:<9} {:<6} {:<8} {:<14} {}"
print(line.format("TASK", "OVERALL", "CORRECTNESS", "METRICS", "ITERS",
                  "TIME", "TOKENS IN/OUT", "CAUSE"))
print("-" * 120)
for r in rows:
    print(line.format(
        r["task_id"], r["overall"], r["correctness"], r["metrics"],
        r["iterations"], r["time_s"] + ("" if r["time_s"] == "-" else "s"),
        f"{r['tokens_in']}/{r['tokens_out']}", r["cause"]))
print("-" * 120)

causes = collections.Counter(r["cause"] for r in rows if r["cause"])
if causes:
    print("Failures by cause:")
    for cause, count in causes.most_common():
        ids = " ".join(r["task_id"] for r in rows if r["cause"] == cause)
        print(f"  {count:>3}  {cause}: {ids}")
PY

total=$((PASSED + FAILED))
echo "Passed: $PASSED/$total (exam threshold: 2 out of 3)"
echo "Summary: $SUMMARY"

[ "$FAILED" -eq 0 ]
