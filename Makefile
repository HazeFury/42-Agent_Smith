VENV = .venv
PYTHON_VERSION = 3.10
TASK ?= task.json
OUTPUT ?= solution.json
ID ?= 2
N ?= 10
ARGS ?=
# Tasks that failed before: run them first after a change in the agent.
REGRESSION_IDS ?= 137 229 306 398 438 448 452 468
# The root of the moulinette project, not its inner moulinette/ directory:
# from there, the imports fail.
MOULINETTE ?= ../moulinette
EVAL_DIR = $(CURDIR)/evaluations
# Layout of the subject (VI.5). With :=, the date is read only once.
RUN_DATE := $(shell date +%Y-%m-%d_%H-%M-%S)
TASK_DIR = $(EVAL_DIR)/mbpp/$(RUN_DATE)/$(ID)
TASK_FILE = $(TASK_DIR)/task.json
SOLUTION_FILE = $(TASK_DIR)/solution.json
GRADER = cd $(MOULINETTE) && env -u VIRTUAL_ENV uv run python -m moulinette


all: install

install: setup
	@uv sync

# Check that uv is installed (command -v looks for it in the PATH), then that
# Python $(PYTHON_VERSION) is available. If not, print some help and stop.
setup:
	@if ! command -v uv > /dev/null 2>&1; then \
		echo "uv is not installed on this computer."; \
		echo "Please install the uv package manager..."; \
		echo "Visit https://docs.astral.sh/uv/getting-started/installation/"; \
		exit 1; \
	fi
	@uv --version
	@uv python find $(PYTHON_VERSION) > /dev/null 2>&1 || \
	(echo "Error: Python $(PYTHON_VERSION) is required."; \
	echo "Install it with: uv python install $(PYTHON_VERSION)"; exit 1)

build: install
	@uv build

# tee copies what it receives to two places: the terminal and a file.
# Here, it shows the agent's output live AND saves it in log files.
# The >(...) syntax needs bash: the default shell of make is sh.
run: SHELL := /bin/bash
run:
	@test -d $(MOULINETTE) || \
	(echo "Error: moulinette not found in $(MOULINETTE)."; exit 1)
	@mkdir -p $(TASK_DIR)
	@$(GRADER) dump mbpp --task-id $(ID) --output $(TASK_FILE)
	@uv run python -m agent_mbpp --task-file $(TASK_FILE) \
		--output $(SOLUTION_FILE) \
		> >(tee $(TASK_DIR)/stdout.log) 2> >(tee $(TASK_DIR)/stderr.log >&2)
	@$(GRADER) validate mbpp $(TASK_FILE) $(SOLUTION_FILE)

eval:
	@MOULINETTE=$(MOULINETTE) ./scripts/eval_mbpp.sh -n $(N) $(ARGS)

eval-regression:
	@MOULINETTE=$(MOULINETTE) ./scripts/eval_mbpp.sh -i "$(REGRESSION_IDS)" $(ARGS)

eval-swe:
	@MOULINETTE=$(MOULINETTE) ./scripts/eval_swebench.sh $(if $(IDS),-i "$(IDS)") $(ARGS)

debug:
	@uv run python -m pdb -m agent_mbpp --task-file $(TASK) --output $(OUTPUT)

clean:
	@echo "Removing temporary files or caches"
	@rm -rf .mypy_cache .pytest_cache src/*.egg-info
	@find . -type d -name "__pycache__" -exec rm -rf {} +

fclean: clean
	@echo "Removing virtual environment and distribution files"
	@rm -rf $(VENV)
	@rm -rf dist/
	@echo "Removing the files of $(EVAL_DIR) that git ignores"
	@# The runs used in BENCHMARK_REPORT.md are in git: they must stay.
	@# -f: force (git refuses to delete without it), -d: include directories,
	@# -X: only the files ignored by git, -q: quiet (do not list the files).
	@git clean -fdXq $(EVAL_DIR)

re: fclean all

lint:
	@echo "running linter..."
	@uv run flake8 . --exclude=$(VENV)
	@uv run mypy .

lint-strict:
	@echo "running strict linter..."
	@uv run flake8 . --exclude=$(VENV)
	@uv run mypy . --strict

test:
	@echo "Running test suite..."
	@uv run pytest $(ARGS) -v

<<<<<<< HEAD
.PHONY: all install setup run eval eval-regression eval-swe build debug clean fclean re lint lint-strict test
=======
.PHONY: all install setup run eval eval-regression eval-swe run-agent build debug clean fclean re lint lint-strict test
>>>>>>> dev
