NAME = agent_smith
VERSION = 0.1.0
VENV = .venv
PYTHON_VERSION = 3.10
TASK ?= task.json
OUTPUT ?= solution.json
ID ?= 2
N ?= 10
ARGS ?=
# Tasks that already failed once: run them first after changing the agent.
REGRESSION_IDS ?= 137 229 306 398 438 448 452 468
# The project root holding pyproject.toml, not the inner package: the
# grader cd's here and `python -m` puts the current directory first on
# sys.path, where moulinette/swebench/ shadows the installed swebench.
MOULINETTE ?= ../moulinette
EVAL_DIR = $(CURDIR)/evaluations
# Layout imposed by the subject (VI.5). := so that the date is read once.
RUN_DATE := $(shell date +%Y-%m-%d_%H-%M-%S)
TASK_DIR = $(EVAL_DIR)/mbpp/$(RUN_DATE)/$(ID)
TASK_FILE = $(TASK_DIR)/task.json
SOLUTION_FILE = $(TASK_DIR)/solution.json
GRADER = cd $(MOULINETTE) && env -u VIRTUAL_ENV uv run python -m moulinette


all: install

install: setup
	@uv sync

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

# bash, for the process substitutions: the agent output is shown live and
# kept in the two log files.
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

run-agent:
	@uv run python -m agent_mbpp --task-file $(TASK) --output $(OUTPUT)

debug:
	@uv run python -m pdb -m agent_mbpp --task-file $(TASK) --output $(OUTPUT)

clean:
	@echo "Removing temporary files or caches"
	@rm -rf .mypy_cache .pytest_cache .pytest_cache src/*.egg-info
	@find . -type d -name "__pycache__" -exec rm -rf {} +

fclean: clean
	@echo "Removing virtual environment and distribution files"
	@rm -rf $(VENV)
	@rm -rf dist/
	@echo "Removing the files of $(EVAL_DIR) that git ignores"
	@# The runs behind BENCHMARK_REPORT.md are versioned: they must stay.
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

test-file:
	@uv run pytest $(ARGS) -v


.PHONY: all install setup run eval eval-regression eval-swe run-agent build debug clean fclean re lint lint-strict test test-file
