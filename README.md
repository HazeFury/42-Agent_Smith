_This project has been created as part of the 42 curriculum by marberge, stmaire._

# Agent Smith

An autonomous agent that solves programming tasks by writing and running Python code.

**Contents:** [Description](#description) · [Instructions](#instructions) · [System architecture](#system-architecture) · [Agent loop explanation](#agent-loop-explanation) · [Sandbox design](#sandbox-design) · [Tools](#tool-implementation-details) · [Benchmark](#benchmark-results-and-analysis) · [Resources](#resources)

## Description

Agent Smith receives a task, asks a Large Language Model (LLM) for Python code, runs this code in a secure sandbox, and sends the result back to the LLM. It repeats this cycle until the task is solved or a limit is reached.

The same framework solves two benchmarks:

| Benchmark | Task | Answer |
|---|---|---|
| **MBPP** | Write a short Python function | The code of the function |
| **SWE-bench** | Fix a real bug in an open-source project | A git patch |

The goal is not only to solve the tasks. The agent must also be **safe** (the generated code is isolated), **controlled** (strict limits on time, tokens and iterations) and **measurable** (every step is recorded).

Main features:

- Our own agent loop, without any agent framework.
- A sandbox built only with the Python standard library.
- Tools served through the Model Context Protocol (MCP). The sandbox can use any MCP server.
- Several LLM providers, with several API keys each and automatic fallback.
- A benchmark of 10 models on 7 SWE-bench tasks: see [BENCHMARK_REPORT.md](BENCHMARK_REPORT.md).

## Instructions

### Requirements

- Linux (the sandbox uses Linux system calls)
- Python 3.10
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- [Docker](https://docs.docker.com/get-started/get-docker/), used by the SWE-bench agent and by the moulinette
- The `moulinette` project, placed next to this repository (`../moulinette`). Run `uv sync --python 3.12` in it once: it does not work with Python 3.10 or 3.11

### Installation

```bash
make install            # create the virtual environment and install the dependencies
cp -n .env.example .env    # then add your API keys to .env
```

`uv sync` also installs the dependencies, without `make`.

One key from one provider is enough to start. To use several keys, separate them with commas: `GEMINI_API_KEYS="key1,key2"`. The agent can also read the keys from environment variables.

Create your keys on the dashboard of each provider. A free account is enough:

| Provider | Dashboard | Variable in `.env` |
|---|---|---|
| Google Gemini (used first) | [aistudio.google.com](https://aistudio.google.com/api-keys) | `GEMINI_API_KEYS` |
| Groq | [console.groq.com](https://console.groq.com/keys) | `GROQ_API_KEYS` |
| NVIDIA | [build.nvidia.com](https://build.nvidia.com/settings/api-keys) | `NVIDIA_API_KEYS` |
| Cohere | [dashboard.cohere.com](https://dashboard.cohere.com/api-keys) | `COHERE_API_KEYS` |

To check that your keys are valid, run `uv run python -m scripts.check_keys`. It does not check the quota or the plan of the account. A variable that is already set in the terminal is used instead of the one in `.env`.

### Solve an MBPP task

The quick way runs the three steps (get the task, solve it, check the answer):

```bash
make run ID=2
```

The same steps by hand:

```bash
# 1. Get a task
cd ../moulinette
uv run moulinette_eval dump mbpp --task-id 2 --output /tmp/task.json

# 2. Run the agent
cd ../agent_smith    # this repository
uv run python -m agent_mbpp --task-file /tmp/task.json --output /tmp/solution.json

# 3. Check the solution
cd ../moulinette
uv run moulinette_eval validate mbpp /tmp/task.json /tmp/solution.json
```

### Solve a SWE-bench task

```bash
make eval-swe IDS="sympy__sympy-14711"
```

The exam pool of the moulinette has 6 tasks (`EXAM_POOL` in `moulinette/swebench/interact.py`, in the moulinette directory):

- `django__django-11066`
- `pydata__xarray-4629`
- `scikit-learn__scikit-learn-13439`
- `sympy__sympy-13480`
- `sympy__sympy-14711`
- `sympy__sympy-18189`

To run several tasks, separate the ids with spaces. Without `IDS`, `make eval-swe` runs all 6.

To do it by hand, follow the steps above with `swebench` instead of `mbpp`, and `agent_swebench` instead of `agent_mbpp`.

### Choose a model

By default, the agent uses our list of models and changes provider when one fails. These two options select one model and turn the fallback off:

```bash
uv run python -m agent_mbpp --task-file task.json --output solution.json \
    --model-name "gemini-3.1-flash-lite" \
    --provider-url "https://generativelanguage.googleapis.com/v1beta/openai"
```

Give both options together: without `--provider-url`, the model is requested from Google. These are the models of our default lists:

| `--model-name` | `--provider-url` | Used for |
|---|---|---|
| `gemini-3.1-flash-lite` | `https://generativelanguage.googleapis.com/v1beta/openai` | MBPP, SWE-bench |
| `gemini-3.5-flash-lite` | `https://generativelanguage.googleapis.com/v1beta/openai` | SWE-bench |
| `poolside/laguna-xs-2.1` | `https://integrate.api.nvidia.com/v1` | MBPP, SWE-bench |
| `qwen/qwen3.8-27b` | `https://api.groq.com/openai/v1` | MBPP |
| `command-a-03-2025` | `https://api.cohere.ai/compatibility/v1` | SWE-bench |

You need an API key for the provider you choose.

### Use the sandbox alone

```bash
uv run sandbox                                                              # default settings
uv run sandbox sandbox_template.json                                        # custom settings
uv run sandbox --mcp-stdio "python mcp_tools_mbpp.py" sandbox_template.json # with the MBPP tool
uv run sandbox --mcp-stdio "python mcp_tools_swebench.py"                   # with the SWE-bench tools
```

With `--mcp-stdio`, the sandbox starts the MCP server itself. With `--mcp-server <URL>`, it connects to a server that is already running, so use two terminals:

```bash
uv run python mcp_tools_mbpp.py --transport http         # terminal 1: start the server
uv run sandbox --mcp-server http://127.0.0.1:8000/mcp    # terminal 2: connect the sandbox
```

The SWE-bench tools work on the repository given by `TESTBED_PATH` (`/testbed` by default). To try them on a local directory, add `TESTBED_PATH=/path/to/repository` before the command.

Type Python code at the prompt. Type `exit` or press Ctrl+D to quit.

### Run the exam scripts

The exam scripts are provided with the subject. Put these four items in the same directory, and run the commands from there:

```text
.
├── student/       # this repository
├── moulinette/
├── exams/
└── .env           # your API keys
```

If your files are in other places, change the paths in the options.

The moulinette needs Python 3.12 or later. With 3.10 or 3.11, it stops with the error `'ResourceTracker' has no attribute '__del__'`. Choose the version once, before the exam (the agent keeps its own Python 3.10):

```bash
(cd moulinette && uv sync --python 3.12)
```

Each SWE-bench task uses a Docker image of several gigabytes. Download the images before the exam, because a download during a task can use its 900 seconds:

```bash
(cd moulinette && uv run moulinette_eval warmup)
```

Then run the exam:

```bash
./exams/exam_mbpp.sh --student-path ./student --moulinette-path ./moulinette --env-file .env
```

`exam_swebench.sh` and `exam_sandbox.sh` take the same options.

### Other commands

| Command | Action |
|---|---|
| `make eval N=10` | Run 10 random MBPP tasks and print a summary |
| `make eval-swe` | Run the 6 SWE-bench exam tasks and print a summary |
| `make test` | Run the test suite |
| `make lint` / `make lint-strict` | Check the style (flake8) and the types (mypy) |
| `make debug TASK=task.json` | Run the MBPP agent in the Python debugger |
| `make clean` | Remove the cache files |
| `make fclean` | Also remove the virtual environment and the evaluation files that git ignores |
| `make re` | Run `fclean`, then install again |

Evaluation files are saved in `evaluations/<benchmark>/<date>/<task_id>/`.

## System architecture

![The agent process calls the LLM providers, the sandbox worker and the MCP server. For SWE-bench, the MCP server works in a Docker container](documentation/architecture.svg)

- **The agent process** controls everything. It is the only one that uses the API keys and calls the LLM.
- **The sandbox worker** runs the generated code in a separate process. It has no network access and no API key. When the code calls a tool, the worker asks the agent process to do it.
- **The MCP server** runs the tools, outside the sandbox. It can be replaced by another server without any change in the agent.
- **The task container** holds the repository to fix. The agent creates it for one task, then deletes it.

Three diagrams give more details:

- [Processes and threads](documentation/processes_and_threads.svg): the path of one call to `run_tests()`, step by step.
- [SWE-bench architecture](documentation/swebench_architecture.svg): who controls the task container, and how it is removed.
- [Time limits](documentation/time_limits.svg): the deadline of the task, and the limit of each operation.

### Main design choices

As the subject requires, the LLM calls the tools with Python code, not JSON. For the rest, these are our main choices:

| Choice | Reason |
|---|---|
| The code runs in a separate process | If the code blocks or crashes, we can stop it without stopping the agent |
| The worker starts with `spawn`, not `fork` | `fork` would copy the memory of the agent, API keys included. `spawn` starts with a clean memory |
| The sandbox and the tools run outside the task container | There is nothing to install in the Docker images, and both benchmarks use the same architecture |

### Project structure

```text
agent_mbpp.py, agent_swebench.py           Command line of the two agents
mcp_tools_mbpp.py, mcp_tools_swebench.py   The two MCP servers
sandbox_template.json                      Example of sandbox settings
src/core/       Agent loop, prompts, code extraction, clean shutdown
src/llm/        LLM client, list of models, API keys, retries
src/mcp/        MCP client, link with the sandbox, tool manual
src/sandbox/    Isolated execution, protections, interactive mode
src/tools/      The tools and the Docker container
src/models/     Data models (Pydantic)
tests/          Automated tests
scripts/        Evaluation scripts and API key check
evaluations/    Results used in the benchmark report
```

### Where to change what

| To change | Go to |
|---|---|
| The limits of an agent (iterations, tokens, time) | Constants at the top of [agent_mbpp.py](agent_mbpp.py) and [agent_swebench.py](agent_swebench.py) |
| The prompt | `SYSTEM_PROMPT` in [src/core/prompt.py](src/core/prompt.py), and the instructions of each benchmark in its agent file |
| The code sent to the sandbox, and the data saved for each step | `_run_step` in [src/core/loop.py](src/core/loop.py) |
| How the sandbox runs the code | `_execute_code_in_worker` in [src/sandbox/core.py](src/sandbox/core.py) |
| The models and their order | [src/llm/providers.py](src/llm/providers.py) |
| The tools given to the LLM | [mcp_tools_mbpp.py](mcp_tools_mbpp.py) and [mcp_tools_swebench.py](mcp_tools_swebench.py) |
| The default sandbox settings | `SandboxConfig` in [src/models/models_public.py](src/models/models_public.py) |

## Agent loop explanation

The loop is in [src/core/loop.py](src/core/loop.py). Both agents use it. Each iteration has four steps:

1. **Thought.** The LLM receives the task and the previous results. It answers with a short explanation and one block of code.
2. **Code.** The agent extracts the code from the answer.
3. **Execution.** The sandbox runs the code. Variables are kept from one step to the next.
4. **Observation.** The agent sends the output, or the error, back to the LLM.

The loop ends when the code calls `final_answer(...)`. The result and all the steps are then written to `solution.json`.

### Limits

The loop also stops before it breaks a limit. Before each call to the LLM, it checks the time and the tokens that are left.

| | MBPP | SWE-bench |
|---|---:|---:|
| Iterations | 10 | 30 |
| Input tokens | 6,000 | 300,000 |
| Output tokens | 1,500 | 10,000 |
| Time | 120 s | 900 s |

If a SWE-bench run stops without a final answer, the agent still saves the changes made in the container: they may be correct.

### Code extraction

Not all models write tool calls in the same way. The agent accepts four formats and converts them all to Python:

| Format | Example |
|---|---|
| Python block | ` ```python ... ``` ` |
| XML | `<invoke name="read_file">...</invoke>` |
| JSON (Hermes) | `<tool_call>{"name": "read_file", ...}</tool_call>` |
| ReAct | `Action: read_file` / `Action Input: {...}` |

### Clear feedback for the LLM

The LLM must always know what happened. The agent tells it when:

- no code was found in its answer, with an example of the expected format;
- a code block was not closed, or an extra block was ignored;
- the code took too long, so the output is not complete;
- an output was too long and was cut;
- an edit created a syntax error.

For SWE-bench, each observation also ends with a short reminder: the number of replies used, and what is still missing (an edit, the tests or the final answer).

### Saving tokens

Every message is sent again at each iteration, so a long history is expensive. The MBPP agent keeps only the last 2 exchanges. The SWE-bench agent keeps the last 3 in full. For older ones, it keeps the answer of the LLM but replaces the output with one line.

![At the fifth call, both agents send the system prompt and the task. MBPP then sends the last 2 exchanges. SWE-bench sends the last 3 in full, and the first one with its observation replaced by one line](documentation/message_history.svg)

The one line that replaces an old observation is `[old output removed, 42 line(s): call the tool again if you need it]`. In `solution.json`, all the observations are kept.

### Providers and fallback

| Order | MBPP | SWE-bench |
|---:|---|---|
| 1 | `gemini-3.1-flash-lite` (Google) | `gemini-3.1-flash-lite` (Google) |
| 2 | `qwen/qwen3.8-27b` (Groq) | `poolside/laguna-xs-2.1` (NVIDIA) |
| 3 | `poolside/laguna-xs-2.1` (NVIDIA) | `gemini-3.5-flash-lite` (Google) |
| 4 | – | `command-a-03-2025` (Cohere) |

- **Quota reached or provider down:** the agent switches to the next key, then to the next provider. It waits only when all the keys have failed.
- **Key refused or model not found:** the key is not used again during the run.

The agent records the model, the tokens, the response time and the number of retries of each step.

## Sandbox design

The generated code can be wrong or dangerous, so it never runs in the agent process. It runs in a separate worker process, with three layers of protection:

| Layer | When | What it does |
|---|---|---|
| 1. [Static check](src/sandbox/static_check.py) | Before the code runs | Reads the code and refuses forbidden imports and access to Python internals |
| 2. [Restricted Python](src/sandbox/guards.py) | While the code runs | Gives the code only safe functions, authorized modules and a limited `open()` |
| 3. [Audit hook](src/sandbox/guards.py) | While the code runs | Python itself blocks new processes, the network and files outside the allowed directories. It cannot be removed |

These layers cover the rules of the subject:

| Rule | How it works |
|---|---|
| Imports | Only the modules of the allowlist |
| Functions | `eval`, `exec`, `compile`, `input` and others are disabled, with a clear message |
| Files | Only the allowed directories. The SWE-bench agent allows none: its code must use the tools |
| Network | No connection, in or out |
| Time | 30 s by default. The code is stopped, and its output and variables are kept. If it does not stop, the worker is killed and restarted |
| Memory | 512 MB by default. Above this limit, the worker is restarted |
| API keys | The environment of the worker is emptied before any code runs |

The time spent in a tool does not count in the 30 seconds, because tools run outside the sandbox. The time limit of the task always applies.

`final_answer()` belongs to the sandbox. It is not an MCP tool, so it is always available.

### Settings

The settings are checked with Pydantic and can be loaded from a JSON file such as [sandbox_template.json](sandbox_template.json):

```json
{
  "authorized_imports": ["math", "collections", "collections.*"],
  "allowed_directories": ["/testbed", "/tmp/agent"],
  "max_execution_time_seconds": 30,
  "max_memory_mb": 512
}
```

### Clean shutdown

The agent leaves nothing running behind it. On Ctrl+C or `SIGTERM`, it stops the worker and removes the container. Even if it is killed with `kill -9`, Linux stops the worker and Docker removes the container. To check, run `docker ps --filter name=agent_smith`: the list must be empty.

### Fair solving

The agent must find the solution by itself. The task container has no network, and the prompt forbids searching for the solution online or in the git history. The full prompt, each answer of the LLM, each piece of code and each output are saved in `solution.json`, so anyone can check how the agent worked.

### Known limits

- **The worker runs on the host.** A container or a virtual machine would isolate it better, but the subject asks for a sandbox made only with standard Python libraries. An audit hook, memory and time limits, and an emptied environment keep it safe for the task.
- **The list of refused shell commands is not complete.** For example, `run_command` refuses `rm -r` but not `find -delete`. The real protection is the task container: it has no network and is deleted after the task.
- **The tools do not check symbolic links.** A link in the repository could lead to a file outside it. In the agent, this file is still inside the container.

## Tool implementation details

### From an MCP tool to a Python function

When the sandbox starts, it asks the MCP server for its list of tools. Each tool becomes a normal Python function that the LLM can call:

```python
print(read_file("/testbed/pkg/mod.py", 35, 60))
```

The agent also builds a short manual from this list and adds it to the prompt. With another MCP server, the functions and the manual change automatically. MCP resources and prompts are available too, through functions such as `mcp_read_resource(uri)`.

### MBPP tool

| Tool | Details |
|---|---|
| `run_tests(code, test_list)` | Runs the code, then each test, in a new sandbox. Shows the result of each test. Limits: 10 s per step, 15 s in total |

### SWE-bench tools

| Tool | Details |
|---|---|
| `read_file(filepath, start_line, end_line)` | Shows numbered lines, 200 at most |
| `edit_file(filepath, old_str, new_str)` | Replaces an exact text. Refuses if the text is missing or appears more than once. Checks the syntax of Python files |
| `list_files(directory, pattern)` | Lists the files that match a pattern |
| `search_code(pattern, file_pattern)` | Searches the repository with `grep` |
| `search_function_or_class_definition_in_code(name)` | Finds where a function or a class is defined |
| `find_references(name, filepath, line)` | Finds where a function or a class is used |
| `run_tests()` | Runs the evaluation script of the task and keeps only the test results. Limit: 300 s |
| `get_patch()` | Returns the git diff of all the changes, new files included |
| `run_command(command, workdir)` | Runs a shell command and returns its exit code and output. Limit: 100 s. Refuses destructive commands such as `rm -r` or `git reset --hard` |

Three choices apply to all these tools:

- **One code, two places.** The same tools work in the Docker container or in a local directory (`TESTBED_PATH`). The version tested alone is the version used by the agent.
- **Paths stay in the repository.** The file and search tools refuse a path outside it.
- **Errors help the LLM.** A tool explains what is wrong and what to do next, for example "The text is not in the file: read it again, it must match exactly".

## Benchmark results and analysis

We tested 10 free models from 5 providers on 7 SWE-bench tasks, twice each: 140 runs. The full study is in [BENCHMARK_REPORT.md](BENCHMARK_REPORT.md).

### Results

The six best models (averages per task):

| Model | Provider | Solved | Iterations | Input tokens | Output tokens | Time |
|---|---|---:|---:|---:|---:|---:|
| `gemini-3.1-flash-lite` | Google | **13/14** | 8.3 | 40,414 | 1,341 | 50.5 s |
| `laguna-xs-2.1` | NVIDIA | 12/14 | 9.6 | 34,538 | 636 | 247.9 s |
| `qwen2.5-coder-32b` | Cloudflare | 12/14 | 6.9 | 26,187 | 673 | 27.5 s |
| `gemini-3.5-flash-lite` | Google | 11/14 | 8.2 | 35,937 | 862 | 18.0 s |
| `nemotron-3.5-lightning` | NVIDIA | 11/14 | 10.3 | 36,455 | 1,538 | 43.4 s |
| `command-a-03-2025` | Cohere | 11/14 | 8.4 | 40,973 | 1,486 | 45.2 s |

![Runs passed, failed and stopped by the provider, for each model](evaluations/charts/outcomes.svg)

### Analysis

- **We chose `gemini-3.1-flash-lite` first.** It solved the six exam tasks in both series (12/12).
- **The second model comes from another provider.** `laguna-xs-2.1` is slow, but it also solved 12/12 exam tasks and keeps the agent working if Google is down.
- **A good model is not enough.** Three models were stopped by quotas or provider errors, not by the difficulty of the tasks.
- **Finding the right file is easy, fixing it is harder.** Most models read the right file by iteration 2. Failures come later, during the edits.
- **Failing is expensive.** A failed run uses 2 to 12 times more input tokens than a successful one.
- **The prompt matters.** One wrong sentence in our prompt almost doubled the number of iterations. After the correction, the agent solved 12/12 exam tasks in 3.0 iterations on average, with about 10,500 input tokens per task (the limit is 300,000).

### MBPP results

We also ran the MBPP agent 100 times, on 90 different tasks of the test split, and checked each answer with the moulinette. Only `gemini-3.1-flash-lite` was needed: the agent never had to change model.

| Solved | Solved in one iteration | Iterations | Input tokens | Output tokens | Time |
|---:|---:|---:|---:|---:|---:|
| **95/100** | 83/100 | 1.3 | 1,006 | 253 | 6.9 s |

The last four columns are averages per run. The five failures, on four tasks, have the same cause: the agent tried several solutions, then stopped before it broke the limit of 6,000 input tokens. No run was longer than 41 s (the limit is 120 s).

### Limits of this study

Seven tasks are enough to remove weak models, but not to rank the good ones precisely. We also used six of these tasks to develop the agent. The seventh, `pytest-10051`, is harder: only 2 of the 20 runs solved it.

## Resources

### References

Resources in French are marked (FR).

**Online courses**

- Stéphane Robert (FR), the guides we used to learn:
  - AI agents: [Comprendre les agents IA](https://www.stephane-robert.info/docs/developper/programmation/python/agents/)
  - MCP: [Créer son premier serveur MCP avec FastMCP](https://www.stephane-robert.info/docs/developper/programmation/python/mcp-serveur/) and [Anatomie du protocole MCP](https://www.stephane-robert.info/docs/developper/programmation/python/mcp-protocole/)
- Hugging Face: [AI Agents Course](https://huggingface.co/learn/agents-course/fr/unit0/introduction) (FR) and [MCP Course](https://huggingface.co/learn/mcp-course/unit0/introduction)

**Official documentation**

| Part of the project | Documentation |
|---|---|
| Tools | [Model Context Protocol](https://modelcontextprotocol.io/) and [FastMCP](https://gofastmcp.com) |
| Processes and threads | Python modules [multiprocessing](https://docs.python.org/fr/3.10/library/multiprocessing.html), [threading](https://docs.python.org/fr/3.10/library/threading.html) and [asyncio](https://docs.python.org/fr/3.10/library/asyncio.html) (FR) |
| Sandbox | Python modules [ast](https://docs.python.org/fr/3.10/library/ast.html), [resource](https://docs.python.org/fr/3.10/library/resource.html) and [signal](https://docs.python.org/fr/3.10/library/signal.html) (partly FR), and [audit hooks (PEP 578)](https://peps.python.org/pep-0578/) |
| Task container | [docker run](https://docs.docker.com/reference/cli/docker/container/run/) and [docker exec](https://docs.docker.com/reference/cli/docker/container/exec/) |
| LLM providers | [Gemini](https://ai.google.dev/gemini-api/docs/openai), [Groq](https://console.groq.com/docs/openai), [NVIDIA](https://docs.api.nvidia.com/nim/reference/llm-apis) and [Cohere](https://docs.cohere.com/docs/compatibility-api) |
| Data models and packages | [Pydantic](https://docs.pydantic.dev/latest/) and [uv](https://docs.astral.sh/uv/) |
| Benchmarks | [SWE-bench](https://www.swebench.com/SWE-bench/), its [leaderboard](https://www.swebench.com/) and [MBPP](https://github.com/google-research/google-research/tree/master/mbpp) |


### How we used AI

We used Claude Code as an AI assistant for these tasks:

| Task | Part of the project |
|---|---|
| Research | A first comparison of free providers and models. We then measured the models ourselves |
| Planning | A step-by-step plan for the MCP integration, and a summary of the FastMCP API |
| Code and tests | Help with the MCP integration, the MBPP test tool and the SWE-bench agent |
| Scripts | The scripts that launch and check the tasks: [eval_mbpp.sh](scripts/eval_mbpp.sh) and [eval_swebench.sh](scripts/eval_swebench.sh) |
| Audit | A check of the whole project against the subject, to find bugs and unused code |
| Documentation | First version of this README, based on the code and the benchmark report, and the diagrams |
