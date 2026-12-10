#!/usr/bin/env bash
# ABOUTME: Runs agent_mbpp on several MBPP tasks of the moulinette and prints a summary.
# ABOUTME: Each task is dumped, solved under a hard timeout, then validated (correctness + metrics).
set -uo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The moulinette project root, NOT the inner package directory: uv run puts
# the cwd on sys.path, and from the inner dir moulinette/swebench/ shadows the
# installed swebench package, which breaks every import with a circular one.
MOULINETTE="${MOULINETTE:-$AGENT_DIR/../moulinette}"
COUNT=10
SEED=""
IDS=""
TIME_LIMIT=120
OUT_DIR="$AGENT_DIR/evaluations"
MODEL_ARGS=()

usage() {
	cat <<'USAGE'
Usage: scripts/eval_mbpp.sh [options]

  -n COUNT       number of tasks to run (default: 10)
  -i "ID ..."    explicit task ids, instead of a random draw
  -s SEED        seed of the random draw (reproducible)
  -t SECONDS     hard time limit per task (default: 120)
  -o DIR         output directory (default: evaluations/)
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

LOG_DIR="$OUT_DIR/logs"
mkdir -p "$LOG_DIR"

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
' "$COUNT" "$SEED" 2>"$LOG_DIR/list_tasks.log" | tail -n 1)"
	if [ -z "$POOL_JSON" ]; then
		echo "Error: cannot list the MBPP tasks of the moulinette." >&2
		# Without this the real cause (a bad path, a missing dataset, a
		# broken moulinette env) stays invisible.
		sed 's/^/  | /' "$LOG_DIR/list_tasks.log" >&2
		exit 1
	fi
	# shellcheck disable=SC2207
	TASK_IDS=($(printf '%s' "$POOL_JSON" | tr -d '[]"' | tr ',' ' '))
fi

echo "Tasks: ${TASK_IDS[*]}"
echo "Time limit: ${TIME_LIMIT}s per task — logs in $LOG_DIR"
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

declare -a ROWS=()
PASSED=0
FAILED=0

for id in "${TASK_IDS[@]}"; do
	task_file="$OUT_DIR/task_${id}.json"
	solution_file="$OUT_DIR/solution_${id}.json"
	log_file="$LOG_DIR/task_${id}.log"
	rm -f "$solution_file"
	: > "$log_file"

	printf 'Task %-5s ' "$id"

	if ! moulinette dump mbpp --task-id "$id" --output "$task_file" >> "$log_file" 2>&1; then
		echo "DUMP ERROR"
		ROWS+=("$id|DUMP ERROR|-|-|-|-|-")
		FAILED=$((FAILED + 1))
		continue
	fi

	start=$(date +%s.%N)
	moulinette run_agent --time-limit "$TIME_LIMIT" \
		--cmd "uv run --directory $AGENT_DIR python -m agent_mbpp --task-file $task_file --output $solution_file ${MODEL_ARGS[*]-}" \
		>> "$log_file" 2>&1
	agent_status=$?
	elapsed=$(python3 -I -c "print(f'{$(date +%s.%N) - $start:.1f}')")

	if [ ! -s "$solution_file" ]; then
		if [ "$agent_status" -eq 124 ]; then
			verdict="TIMEOUT"
		else
			verdict="AGENT ERROR ($agent_status)"
		fi
		printf '%s\n' "$verdict"
		ROWS+=("$id|$verdict|-|-|-|${elapsed}s|-")
		FAILED=$((FAILED + 1))
		continue
	fi

	validate_out="$(moulinette validate mbpp "$task_file" "$solution_file" 2>&1)"
	printf '%s\n' "$validate_out" | sed 's/\x1b\[[0-9;]*m//g' >> "$log_file"
	clean_out="$(printf '%s' "$validate_out" | sed 's/\x1b\[[0-9;]*m//g')"

	correctness=$(printf '%s\n' "$clean_out" | grep -m1 '^Correctness:' | awk '{print $2}')
	metrics=$(printf '%s\n' "$clean_out" | grep -m1 '^Metrics:' | awk '{print $2}')
	overall=$(printf '%s\n' "$clean_out" | grep -m1 '^Overall:' | awk '{print $2}')
	[ -z "$correctness" ] && correctness="?"
	[ -z "$metrics" ] && metrics="?"
	[ -z "$overall" ] && overall="?"

	iterations=$(field "$solution_file" iterations)
	in_tok=$(field "$solution_file" total_input_tokens)
	out_tok=$(field "$solution_file" total_output_tokens)
	sol_time=$(field "$solution_file" total_time_seconds)
	[ "$sol_time" != "-" ] && sol_time=$(python3 -I -c "print(f'{float('$sol_time'):.1f}')")

	if [ "$overall" = "PASSED" ]; then
		PASSED=$((PASSED + 1))
	else
		FAILED=$((FAILED + 1))
	fi

	printf '  -> correctness=%s metrics=%s overall=%s (%s iters, %ss)\n' \
		"$correctness" "$metrics" "$overall" "$iterations" "$sol_time"
	ROWS+=("$id|$overall|$correctness|$metrics|$iterations|${sol_time}s|${in_tok}/${out_tok}")
done

echo
printf '%-8s %-18s %-12s %-9s %-6s %-8s %s\n' \
	TASK OVERALL CORRECTNESS METRICS ITERS TIME "TOKENS IN/OUT"
printf '%.0s-' {1..75}; echo
for row in "${ROWS[@]}"; do
	IFS='|' read -r c1 c2 c3 c4 c5 c6 c7 <<< "$row"
	printf '%-8s %-18s %-12s %-9s %-6s %-8s %s\n' "$c1" "$c2" "$c3" "$c4" "$c5" "$c6" "$c7"
done
printf '%.0s-' {1..75}; echo

total=$((PASSED + FAILED))
rate="0.0"
[ "$total" -gt 0 ] && rate=$(python3 -I -c "print(f'{100 * $PASSED / $total:.1f}')")
echo "Passed: $PASSED/$total (${rate}%)"

[ "$FAILED" -eq 0 ]
