# SWE-bench Model Benchmark Report

> **Draft status:** the runs are in progress. The tables show the models measured
> so far; sections 5 and 6 are still to be written. Remove this note at the end.

## 1. Setup

### 1.1 Question

Which free-tier models should our SWE-bench agent call, and in which order?
The solve rate alone does not answer this. A model that finds the fix but keeps
checking it until iteration 30, or one that is unavailable on the day of the
evaluation, is a poor choice. So we also measure iterations, tokens, time and
reliability.

### 1.2 Models and providers

We compare **10 models served by 5 providers**. All of them are used on a free
tier, and all of them answered a short coding prompt on 2026-12-28.

| # | Model | Provider | Why it was selected |
|---:|---|---|---|
| 1 | `gemini-3.5-flash-lite` | Google AI Studio | First model of our current pipeline; fast and concise |
| 2 | `gemini-3.1-flash-lite` | Google AI Studio | Previous generation of model 1: does the newer version help? |
| 3 | `gemini-3-flash-preview` | Google AI Studio | Larger Gemini; 9/10 on our MBPP trial |
| 4 | `poolside/laguna-xs-2.1` | NVIDIA NIM | Specialised in code; 9/10 on our MBPP trial |
| 5 | `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | NVIDIA NIM | Small reasoning model: is reasoning worth its tokens? |
| 6 | `nvidia/nemotron-3.5-lightning-30b-a3b` | NVIDIA NIM | Verbose reasoning model: tests the 10,000 output token limit |
| 7 | `command-a-03-2025` | Cohere | General-purpose model without long reasoning; 9/10 on our MBPP trial |
| 8 | `command-a-plus-05-2026` | Cohere | More recent and more verbose than model 7 |
| 9 | `@cf/qwen/qwen2.5-coder-32b-instruct` | Cloudflare Workers AI | Specialised in code; the most concise model of our preselection |
| 10 | `qwen/qwen3.8-27b` | Groq | Very low latency; tests a strict limit on tokens per minute |

**How we chose them.** In November 2026 we sent the same coding prompt to the
chat models offered by our providers, and ran the code they returned. We then
tried the most promising ones on 10 MBPP tasks. From that list we kept models
that:

1. are available on a free tier, and still answered on 2026-12-28;
2. returned correct code on the initial prompt;
3. together cover several providers, model families and sizes, with and without
   reasoning.

We did not keep only the likely winners. Models 6 and 10 are included because
we expect a specific limit to hurt them, and we want to measure it.

**Models left out**, as checked on 2026-12-28:

| Model | Provider | Reason |
|---|---|---|
| `nvidia/nemotron-3-ultra-550b-a55b` | NVIDIA NIM, OpenRouter | HTTP 404 on both, although NVIDIA still lists it |
| `nvidia/nemotron-3.5-bolt-e4b` | NVIDIA NIM | No answer within 90 s, nor within 30 s on a second check |
| `gemini-4-hydrogen` | Google AI Studio | No answer within 90 s |
| `google/gemma-4-31b-it` | NVIDIA NIM | HTTP 410: retired on 2026-11-24 |
| `@cf/nvidia/nemotron-3-120b-a12b` | Cloudflare Workers AI | HTTP 410: retired on 2026-11-20 |
| `cohere/north-mini-code:free` | OpenRouter | HTTP 404: no longer served |

### 1.3 Tasks

We use **7 tasks from SWE-bench Verified**, taken from 5 repositories.

| Task | Bug to fix | Main difficulty | Hints | Difficulty label |
|---|---|---|:---:|---|
| `sympy__sympy-13480` | Misspelled variable raises a `NameError` | None: the error message gives the location | yes | < 15 min |
| `django__django-11066` | Content type saved on the wrong database | Small fix in a large repository | yes | < 15 min |
| `scikit-learn__scikit-learn-13439` | `Pipeline` does not support `len()` | A method to add, not a line to correct | yes | < 15 min |
| `sympy__sympy-18189` | `diophantine` results depend on the order of symbols | An argument is lost in a recursive call | yes | < 15 min |
| `sympy__sympy-14711` | Adding `0` to a vector fails | Choosing where to handle the special case | no | < 15 min |
| `pydata__xarray-4629` | Merged attributes share a reference with the source | Wrong behaviour without any crash | no | < 15 min |
| `pytest-dev__pytest-10051` | `caplog.get_records()` is frozen after `caplog.clear()` | Two objects must stay in sync | no | 15 min to 1 h |

"Hints" tells whether the task comes with a non-empty `hints_text`. The
difficulty label comes from the SWE-bench Verified dataset.

**Why these tasks:**

- **The first six are the complete exam pool of the moulinette.** The evaluation
  draws its three tasks from this pool, so these results are the most useful to
  choose our pipeline. Taking all six also avoids picking only the tasks that
  suit our agent.
- **`pytest-10051` is a harder task from another repository.** We tuned the agent
  on the first six, so their results may be optimistic. This one has no hints
  and is labelled harder. We chose it from its description, before any run. It
  is not a pure control: a trial run on it led us to cap the output tokens of a
  single call. The prompt and the tools were not changed for it.
- **Together they vary what the agent must do:** follow an error message, find a
  silent bug, add a method, or search a large code base.

### 1.4 Protocol

Every model runs under the same conditions:

| Setting | Value |
|---|---|
| Agent | Same commit, prompt and tools for all models |
| Runs | 2 per model and task, i.e. 140 runs |
| Temperature | 0 |
| Limits per task | 30 iterations, 300,000 input tokens, 10,000 output tokens, 900 s |
| Model selection | One provider and one model per run, fallback disabled |
| Hints | Given to the model when the task has some |
| Verdict | `moulinette validate swebench`: correctness and metrics |

Fallback is disabled because our agent normally switches model when a provider
fails, which would mix two models in one result. A run stopped by a quota or a
provider error is kept and reported as such: availability is part of what we
measure.

To reproduce one series:

```bash
scripts/eval_swebench.sh \
  -u https://integrate.api.nvidia.com/v1 \
  -m poolside/laguna-xs-2.1 \
  -i "django__django-11066 pydata__xarray-4629 scikit-learn__scikit-learn-13439 sympy__sympy-13480 sympy__sympy-18189 sympy__sympy-14711 pytest-dev__pytest-10051"
```

Each series is written to `evaluations/swebench/YYYY-MM-DD_HH-MM-SS/`: one
directory per task (`task.json`, `solution.json`, `stdout.log`, `stderr.log`),
a `summary.csv` and a `run_info.txt` (date, commit, tasks, options). For the
series behind this report, the solutions, the summary and the run information
are versioned in this repository.

### 1.5 Limits of this setup

- **Small sample.** With 7 tasks and 2 runs, one more or one fewer success is not
  enough to rank two models.
- **Tuned tasks.** Six of the seven tasks were used to develop the agent.
- **Mostly easy tasks.** Six of the seven are labelled as fixes of less than
  15 minutes.
- **Helpful hints.** For some tasks, `hints_text` nearly contains the fix. The
  ablation study measures the effect of removing it.
- **Free tiers change.** Quotas and catalogues can change from one day to the
  next, so the reliability results describe our test period only.

## 2. Results

A task is **passed** when the moulinette validates both its correctness and its
metrics. In every table, `a / b` gives series 1, then series 2.

### 2.1 Summary

Averages are per task, over all the runs of the model.

<!-- table:summary -->
| Model | Passed | Iterations | Input tokens | Output tokens | Time (s) |
|---|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | 11/14 | 8.2 | 35,937 | 862 | 18.0 |
<!-- /table:summary -->

### 2.2 Results by model and task

<!-- table:detail -->
| Model | Task | Result | Iterations | Input tokens | Output tokens | Time (s) |
|---|---:|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | `sympy__sympy-13480` | Pass / Pass | 3 / 3 | 6,246 / 6,392 | 231 / 373 | 8.4 / 10.4 |
| `gemini-3.5-flash-lite` | `django__django-11066` | **Fail** / Pass | 2 / 4 | 5,672 / 11,587 | 631 / 268 | 8.8 / 6.7 |
| `gemini-3.5-flash-lite` | `scikit-learn__scikit-learn-13439` | Pass / Pass | 10 / 10 | 38,157 / 32,424 | 740 / 599 | 14.3 / 13.5 |
| `gemini-3.5-flash-lite` | `sympy__sympy-18189` | Pass / Pass | 3 / 3 | 8,660 / 8,667 | 213 / 215 | 21.3 / 20.8 |
| `gemini-3.5-flash-lite` | `sympy__sympy-14711` | Pass / Pass | 5 / 7 | 12,143 / 25,590 | 515 / 608 | 8.1 / 14.8 |
| `gemini-3.5-flash-lite` | `pydata__xarray-4629` | Pass / Pass | 4 / 4 | 13,433 / 13,469 | 171 / 223 | 7.9 / 7.6 |
| `gemini-3.5-flash-lite` | `pytest-dev__pytest-10051` | **Fail** / **Fail** | 27 / 30 | 122,777 / 197,902 | 1,484 / 5,798 | 42.1 / 67.7 |
<!-- /table:detail -->

### 2.3 Backing data

Each series is a directory of `evaluations/swebench/`, with one
`<task_id>/solution.json` per task.

<!-- table:backing -->
| Model | Provider | Series 1 | Series 2 |
|---|---:|---:|---:|
| `gemini-3.5-flash-lite` | Google | `2026-12-28_09-48-53` | `2026-12-28_09-53-21` |
<!-- /table:backing -->

## 3. Provider reliability

- **Response time** covers the request that succeeded, not the waits between two
  attempts.
- **Retries** counts the requests that failed (rate limit, timeout or server
  error) before one succeeded, possibly with another API key of the same
  provider.
- **Availability** is the share of requests that got an answer.
- **Tasks lost** counts the runs stopped because the provider stopped answering.

<!-- table:reliability -->
| Model | Provider | Requests | Avg response (s) | Slowest (s) | Retries | Availability | Tasks lost |
|---|---:|---:|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | Google | 119 | 1.32 | 6.9 | 4 | 96.6% | 0/14 |
<!-- /table:reliability -->

## 4. Intermediary metrics

### 4.1 What we measure

| Metric | Definition | Ideal |
|---|---|---|
| First read | Step of the first `read_file` on a source file of the final patch | Low |
| First edit | Step of the first successful `edit_file` on such a file | Low |
| Tests pass | Step of the first `run_tests` without any failure, after an edit | Low |
| Gap | Iterations between that step and `final_answer` | 1 |

Each task starts with exactly one failing test. So the step where failures first
decrease below the baseline is also the step where all the tests pass.

The subject calls a gap of zero ideal. Our agent reads the test results before
it submits, so its best possible gap is 1.

"–" means that the event never happened in the run. Averages ignore these runs.

### 4.2 Averages by model

<!-- table:steps -->
| Model | First read | First edit | Tests pass | Gap to submission | Runs reaching green |
|---|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | 1.7 | 4.2 | 3.5 | 1.5 | 11/14 |
<!-- /table:steps -->

### 4.3 Details

<!-- table:steps-detail -->
| Model | Task | First read | First edit | Tests pass | Submission | Gap |
|---|---:|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | `sympy__sympy-13480` | 1 / 1 | 2 / 2 | 2 / 2 | 3 / 3 | 1 / 1 |
| `gemini-3.5-flash-lite` | `django__django-11066` | – / 2 | – / 3 | – / 3 | – / 4 | – / 1 |
| `gemini-3.5-flash-lite` | `scikit-learn__scikit-learn-13439` | 2 / 3 | 6 / 6 | 6 / 6 | 10 / 10 | 4 / 4 |
| `gemini-3.5-flash-lite` | `sympy__sympy-18189` | 1 / 1 | 2 / 2 | 2 / 2 | 3 / 3 | 1 / 1 |
| `gemini-3.5-flash-lite` | `sympy__sympy-14711` | 1 / 1 | 3 / 4 | 4 / 6 | 5 / 7 | 1 / 1 |
| `gemini-3.5-flash-lite` | `pydata__xarray-4629` | 2 / 2 | 3 / 3 | 3 / 3 | 4 / 4 | 1 / 1 |
| `gemini-3.5-flash-lite` | `pytest-dev__pytest-10051` | 3 / 2 | 11 / 8 | – / – | 27 / – | – / – |
<!-- /table:steps-detail -->

### 4.4 Observations

- **A model can believe in work that never ran.** On `django-11066`, in series 1,
  Gemini 3.5 Flash-Lite wrote its whole session in one reply: reading, editing,
  testing and submitting, in ten code blocks. The agent runs only the first
  block of a reply, so nothing was edited. In its next reply the model stated
  that the fix was "already applied and tested", and submitted an empty patch.
  In series 2, it worked one step at a time and passed in 4 iterations.
