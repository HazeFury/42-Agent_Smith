#!/usr/bin/env bash
# ABOUTME: Runs agent_mbpp on several MBPP tasks of the moulinette and prints a summary.
# ABOUTME: Each task is dumped, solved under a hard timeout, then validated (correctness + metrics).
# ABOUTME: Files go to evaluations/mbpp/YYYY-MM-DD_HH-MM-SS/<task_id>/, the layout imposed by the subject (VI.5).
# ABOUTME: Each run also has a summary.csv and a run_info.txt, next to its task directories.
set -uo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The moulinette project root, NOT the inner package directory: uv run puts
# the cwd on sys.path, and from the inner dir moulinette/swebench/ shadows the
# installed swebench package, which breaks every import with a circular one.
MOULINETTE="${MOULINETTE:-$AGENT_DIR/../moulinette}"
COUNT=10
SEED=""
IDS=""
# Doit rester egal a TIME_LIMIT_SECONDS de agent_mbpp.py.
TIME_LIMIT=120
OUT_DIR="$AGENT_DIR/evaluations"
MODEL_ARGS=()

usage() {
	cat <<'USAGE'
Usage: scripts/eval_mbpp.sh [options]

  -n COUNT       number of tasks to run (default: 10)
  -i "ID ..."    explicit task ids, instead of a random draw
  -s SEED        seed of the random draw (drawn and recorded if omitted)
  -t SECONDS     hard time limit per task (default: 120)
  -o DIR         base output directory (default: evaluations/); each run
                 writes to its own DIR/mbpp/<date>/ subdirectory
  -m NAME        model name passed to agent_mbpp
  -u URL         provider url passed to agent_mbpp
  -h             this help

Environment:
  MOULINETTE     path to the moulinette project root (default: ../moulinette)
USAGE
}

while getopts "n:i:s:t:o:m:u:h" opt; do
	case "$opt" in
		n) COUNT="$OPTARG" ;;
		i) IDS="$OPTARG" ;;
		s) SEED="$OPTARG" ;;
		t) TIME_LIMIT="$OPTARG" ;;
		o) OUT_DIR="$OPTARG" ;;
		m) MODEL_ARGS+=(--model-name "$OPTARG") ;;
		u) MODEL_ARGS+=(--provider-url "$OPTARG") ;;
		h) usage; exit 0 ;;
		*) usage; exit 2 ;;
	esac
done

if [ ! -d "$MOULINETTE" ]; then
	echo "Error: moulinette not found in $MOULINETTE." >&2
	exit 1
fi

# Catch the inner-package directory, whose imports all fail (see above).
if [ ! -f "$MOULINETTE/pyproject.toml" ]; then
	echo "Error: $MOULINETTE is not the moulinette project root" \
		"(no pyproject.toml). Point MOULINETTE at the project root, not" \
		"at the inner moulinette/ package directory." >&2
	exit 1
fi

# A directory per run: two runs can then be compared instead of overwriting
# each other. The commit goes to run_info.txt, the subject leaving no room for
# it in the path. "-dirty" marks uncommitted changes, so that a result is
# never credited to a commit that did not run.
COMMIT="$(git -C "$AGENT_DIR" rev-parse --short HEAD 2>/dev/null || echo nogit)"
[ -n "$(git -C "$AGENT_DIR" status --porcelain 2>/dev/null)" ] && COMMIT="$COMMIT-dirty"
STARTED="$(date +%Y-%m-%d_%H-%M-%S)"

# Absolute, because the moulinette runs from its own directory.
mkdir -p "$OUT_DIR" || exit 1
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
RUN_DIR="$OUT_DIR/mbpp/$STARTED"
mkdir -p "$OUT_DIR/mbpp" || exit 1
# No -p: an existing run directory must not be reused.
mkdir "$RUN_DIR" || exit 1
SUMMARY="$RUN_DIR/summary.csv"

# The moulinette runs in its own project; VIRTUAL_ENV is unset so that uv
# does not reuse the virtualenv of agent_smith.
moulinette() {
	(cd "$MOULINETTE" && env -u VIRTUAL_ENV uv run python -m moulinette "$@")
}

# Task ids: either given with -i, or drawn from the MBPP test split.
if [ -n "$IDS" ]; then
	# shellcheck disable=SC2206
	TASK_IDS=($IDS)
	COUNT="${#TASK_IDS[@]}"
else
	[ -z "$SEED" ] && SEED="$RANDOM"
	echo "Drawing $COUNT task(s) from the MBPP test split..."
	POOL_JSON="$(cd "$MOULINETTE" && env -u VIRTUAL_ENV uv run python -c '
import json, random, sys
from moulinette.mbpp import InteractMBPP
count, seed = int(sys.argv[1]), sys.argv[2]
pool = InteractMBPP().list_tasks(split="test")
if seed:
    random.seed(int(seed))
count = min(count, len(pool))
print(json.dumps(random.sample(pool, count)))
' "$COUNT" "$SEED" 2>"$RUN_DIR/list_tasks.log" | tail -n 1)"
	if [ -z "$POOL_JSON" ]; then
		echo "Error: cannot list the MBPP tasks of the moulinette." >&2
		# Without this the real cause (a bad path, a missing dataset, a
		# broken moulinette env) stays invisible.
		sed 's/^/  | /' "$RUN_DIR/list_tasks.log" >&2
		exit 1
	fi
	# shellcheck disable=SC2207
	TASK_IDS=($(printf '%s' "$POOL_JSON" | tr -d '[]"' | tr ',' ' '))
fi

cat > "$RUN_DIR/run_info.txt" <<INFO
date: $STARTED
commit: $COMMIT
seed: ${SEED:--}
tasks: ${TASK_IDS[*]}
time_limit: $TIME_LIMIT
model_args: ${MODEL_ARGS[*]-}
INFO

echo "Tasks: ${TASK_IDS[*]}"
echo "Commit: $COMMIT — seed: ${SEED:--} — time limit: ${TIME_LIMIT}s per task"
echo "Results in $RUN_DIR"
echo

# Reads one field of a solution.json, "-" if missing.
field() {
	python3 -I -c '
import json, sys
try:
    with open(sys.argv[1]) as f:
        data = json.load(f)
except Exception:
    print("-"); raise SystemExit
value = data.get(sys.argv[2])
print("-" if value is None else value)
' "$1" "$2" 2>/dev/null || echo "-"
}

# Appends one task to summary.csv, as soon as it is over, so that an
# interrupted run keeps what it measured. The "cause" column separates an
# agent that gave up from one that submitted a wrong solution.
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

	printf 'Task %-5s ' "$id"

	if ! moulinette dump mbpp --task-id "$id" --output "$task_file" >> "$stdout_log" 2>> "$stderr_log"; then
		echo "DUMP ERROR"
		record "$id" "DUMP ERROR" - - -
		FAILED=$((FAILED + 1))
		continue
	fi

	start=$(date +%s.%N)
	moulinette run_agent --time-limit "$TIME_LIMIT" \
		--cmd "uv run --directory $AGENT_DIR python -m agent_mbpp --task-file $task_file --output $solution_file ${MODEL_ARGS[*]-}" \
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

	validate_out="$(moulinette validate mbpp "$task_file" "$solution_file" 2>> "$stderr_log")"
	printf '%s\n' "$validate_out" | sed 's/\x1b\[[0-9;]*m//g' >> "$stdout_log"
	clean_out="$(printf '%s' "$validate_out" | sed 's/\x1b\[[0-9;]*m//g')"

	correctness=$(printf '%s\n' "$clean_out" | grep -m1 '^Correctness:' | awk '{print $2}')
	metrics=$(printf '%s\n' "$clean_out" | grep -m1 '^Metrics:' | awk '{print $2}')
	overall=$(printf '%s\n' "$clean_out" | grep -m1 '^Overall:' | awk '{print $2}')
	[ -z "$correctness" ] && correctness="?"
	[ -z "$metrics" ] && metrics="?"
	[ -z "$overall" ] && overall="?"

	iterations=$(field "$solution_file" iterations)
	sol_time=$(field "$solution_file" total_time_seconds)
	[ "$sol_time" != "-" ] && sol_time=$(python3 -I -c "print(f'{$sol_time:.1f}')")

	if [ "$overall" = "PASSED" ]; then
		PASSED=$((PASSED + 1))
	else
		FAILED=$((FAILED + 1))
	fi

	printf '  -> correctness=%s metrics=%s overall=%s (%s iters, %ss)\n' \
		"$correctness" "$metrics" "$overall" "$iterations" "$sol_time"
	record "$id" "$overall" "$correctness" "$metrics" "$elapsed"
done

echo
python3 -I - "$SUMMARY" <<'PY'
import collections, csv, sys

with open(sys.argv[1], newline="") as f:
    rows = list(csv.DictReader(f))

line = "{:<8} {:<18} {:<12} {:<9} {:<6} {:<8} {:<14} {}"
print(line.format("TASK", "OVERALL", "CORRECTNESS", "METRICS", "ITERS",
                  "TIME", "TOKENS IN/OUT", "CAUSE"))
print("-" * 100)
for r in rows:
    print(line.format(
        r["task_id"], r["overall"], r["correctness"], r["metrics"],
        r["iterations"], r["time_s"] + ("" if r["time_s"] == "-" else "s"),
        f"{r['tokens_in']}/{r['tokens_out']}", r["cause"]))
print("-" * 100)

causes = collections.Counter(r["cause"] for r in rows if r["cause"])
if causes:
    print("Failures by cause:")
    for cause, count in causes.most_common():
        ids = " ".join(r["task_id"] for r in rows if r["cause"] == cause)
        print(f"  {count:>3}  {cause}: {ids}")
PY

total=$((PASSED + FAILED))
rate="0.0"
[ "$total" -gt 0 ] && rate=$(python3 -I -c "print(f'{100 * $PASSED / $total:.1f}')")
echo "Passed: $PASSED/$total (${rate}%)"
echo "Summary: $SUMMARY"

[ "$FAILED" -eq 0 ]
