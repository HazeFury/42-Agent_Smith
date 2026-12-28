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
| Agent | Same code, prompt and tools for all models (frozen at commit `7a47c41`) |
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

Two exceptions to a plain "two series per model":

- **Discarded series.** Four series of `command-a-03-2025` were launched by
  mistake in two terminals at once. They shared one quota and hit its limit
  together, so we discarded all four and ran two new series one after the other.
- **Split series.** Some series of Groq and Cloudflare were run in several parts
  to fit their free quotas. Section 2.3 lists every directory.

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
are versioned in this repository. The Cloudflare URL contains our account
identifier: it is replaced by `CLOUDFLARE_ACCOUNT_ID` in these files.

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
metrics. In every table, `a / b` gives series 1, then series 2. **Quota** and
**Error** mark a run stopped by the provider before the task was solved: the free
quota ran out, or the provider returned an error.

### 2.1 Summary

Averages are per task. They leave out the runs stopped by the provider, which say
little about the model itself. A stopped run can still pass, if the fix was
already in place: it is then counted in both columns.

<!-- table:summary -->
| Model | Passed | Stopped by provider | Iterations | Input tokens | Output tokens | Time (s) |
|---|---:|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | 11/14 | 0 | 8.2 | 35,937 | 862 | 18.0 |
| `gemini-3.1-flash-lite` | 13/14 | 0 | 8.3 | 40,414 | 1,341 | 50.5 |
| `gemini-3-flash-preview` | 5/14 | 10 | 6.0 | 25,379 | 4,282 | 39.8 |
| `laguna-xs-2.1` | 12/14 | 0 | 9.6 | 34,538 | 636 | 247.9 |
| `nemotron-3-nano-omni` | 7/14 | 0 | 16.1 | 60,593 | 5,890 | 123.7 |
| `command-a-plus-05-2026` | 2/14 | 12 | 1.5 | 4,454 | 5,436 | 34.5 |
| `qwen3.8-27b` | 6/14 | 8 | 3.2 | 8,144 | 195 | 10.2 |
| `nemotron-3.5-lightning` | 11/14 | 0 | 10.3 | 36,455 | 1,538 | 43.4 |
| `command-a-03-2025` | 11/14 | 1 | 8.4 | 40,973 | 1,486 | 45.2 |
| `qwen2.5-coder-32b` | 12/14 | 0 | 6.9 | 26,187 | 673 | 27.5 |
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
| `gemini-3.1-flash-lite` | `sympy__sympy-13480` | Pass / Pass | 3 / 2 | 6,611 / 4,099 | 222 / 143 | 8.1 / 97.1 |
| `gemini-3.1-flash-lite` | `django__django-11066` | Pass / Pass | 4 / 4 | 12,478 / 12,478 | 269 / 269 | 98.8 / 15.5 |
| `gemini-3.1-flash-lite` | `scikit-learn__scikit-learn-13439` | Pass / Pass | 11 / 11 | 37,566 / 43,469 | 1,495 / 1,471 | 23.8 / 108.0 |
| `gemini-3.1-flash-lite` | `sympy__sympy-18189` | Pass / Pass | 4 / 4 | 13,104 / 13,228 | 926 / 1,013 | 39.3 / 23.7 |
| `gemini-3.1-flash-lite` | `sympy__sympy-14711` | Pass / Pass | 5 / 5 | 21,022 / 21,022 | 1,052 / 1,052 | 11.6 / 12.0 |
| `gemini-3.1-flash-lite` | `pydata__xarray-4629` | Pass / Pass | 4 / 5 | 18,123 / 26,091 | 593 / 1,075 | 12.0 / 105.9 |
| `gemini-3.1-flash-lite` | `pytest-dev__pytest-10051` | **Fail** / Pass | 30 / 24 | 186,425 / 150,084 | 4,795 / 4,397 | 65.2 / 86.1 |
| `gemini-3-flash-preview` | `sympy__sympy-13480` | Pass / Quota | 4 / – | 8,561 / – | 2,516 / – | 26.8 / – |
| `gemini-3-flash-preview` | `django__django-11066` | Pass / Quota | 13 / – | 52,493 / – | 1,665 / – | 40.6 / – |
| `gemini-3-flash-preview` | `scikit-learn__scikit-learn-13439` | Pass / Quota | 4 / – | 21,125 / – | 4,745 / – | 22.4 / – |
| `gemini-3-flash-preview` | `sympy__sympy-18189` | Pass / Quota | 9 / – | 32,642 / – | 6,768 / – | 67.0 / – |
| `gemini-3-flash-preview` | `sympy__sympy-14711` | Quota / Quota | 6 / – | 22,356 / – | 3,309 / – | 37.9 / – |
| `gemini-3-flash-preview` | `pydata__xarray-4629` | Pass / Quota | 7 / 1 | 39,188 / 2,203 | 3,099 / 716 | 42.8 / 20.4 |
| `gemini-3-flash-preview` | `pytest-dev__pytest-10051` | Quota / Quota | – / – | – / – | – / – | – / – |
| `laguna-xs-2.1` | `sympy__sympy-13480` | Pass / Pass | 4 / 4 | 8,259 / 8,251 | 261 / 262 | 136.1 / 112.3 |
| `laguna-xs-2.1` | `django__django-11066` | Pass / Pass | 5 / 4 | 15,519 / 12,885 | 358 / 296 | 117.5 / 116.4 |
| `laguna-xs-2.1` | `scikit-learn__scikit-learn-13439` | Pass / Pass | 10 / 8 | 31,788 / 31,673 | 836 / 695 | 368.7 / 231.3 |
| `laguna-xs-2.1` | `sympy__sympy-18189` | Pass / Pass | 5 / 6 | 14,031 / 18,162 | 377 / 457 | 171.0 / 193.2 |
| `laguna-xs-2.1` | `sympy__sympy-14711` | Pass / Pass | 9 / 9 | 19,716 / 20,273 | 609 / 681 | 148.2 / 222.8 |
| `laguna-xs-2.1` | `pydata__xarray-4629` | Pass / Pass | 5 / 5 | 16,625 / 13,934 | 482 / 174 | 162.5 / 73.1 |
| `laguna-xs-2.1` | `pytest-dev__pytest-10051` | **Fail** / **Fail** | 30 / 30 | 137,582 / 134,831 | 1,621 / 1,801 | 718.8 / 699.2 |
| `nemotron-3-nano-omni` | `sympy__sympy-13480` | Pass / **Fail** | 6 / 26 | 10,364 / 66,078 | 986 / 9,824 | 22.4 / 171.4 |
| `nemotron-3-nano-omni` | `django__django-11066` | Pass / Pass | 9 / 14 | 33,384 / 57,883 | 983 / 1,109 | 22.0 / 23.7 |
| `nemotron-3-nano-omni` | `scikit-learn__scikit-learn-13439` | **Fail** / **Fail** | 25 / 30 | 92,867 / 116,167 | 9,900 / 8,113 | 210.4 / 176.1 |
| `nemotron-3-nano-omni` | `sympy__sympy-18189` | **Fail** / Pass | 21 / 5 | 67,561 / 12,410 | 9,900 / 1,282 | 155.4 / 38.1 |
| `nemotron-3-nano-omni` | `sympy__sympy-14711` | Pass / **Fail** | 28 / 22 | 133,423 / 133,199 | 9,874 / 9,900 | 200.4 / 239.9 |
| `nemotron-3-nano-omni` | `pydata__xarray-4629` | Pass / Pass | 5 / 5 | 13,077 / 13,272 | 423 / 368 | 16.7 / 10.8 |
| `nemotron-3-nano-omni` | `pytest-dev__pytest-10051` | **Fail** / **Fail** | 26 / 4 | 79,615 / 19,008 | 9,900 / 9,900 | 163.1 / 280.7 |
| `command-a-plus-05-2026` | `sympy__sympy-13480` | Error / Pass | – / 1 | – / 1,168 | – / 2,872 | – / 21.2 |
| `command-a-plus-05-2026` | `django__django-11066` | Error / Error | 3 / – | 7,051 / – | 695 / – | 14.6 / – |
| `command-a-plus-05-2026` | `scikit-learn__scikit-learn-13439` | Error / Error | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `sympy__sympy-18189` | Error / Error | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `sympy__sympy-14711` | Error / Error | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `pydata__xarray-4629` | Error / Pass | – / 2 | – / 7,739 | – / 8,000 | – / 47.8 |
| `command-a-plus-05-2026` | `pytest-dev__pytest-10051` | Error / Error | – / – | – / – | – / – | – / – |
| `qwen3.8-27b` | `sympy__sympy-13480` | Pass / Pass | 3 / 3 | 5,555 / 5,555 | 187 / 169 | 6.8 / 6.7 |
| `qwen3.8-27b` | `django__django-11066` | Pass / Quota | 3 / 1 | 10,156 / 2,008 | 150 / 43 | 4.9 / 1.9 |
| `qwen3.8-27b` | `scikit-learn__scikit-learn-13439` | Quota / Quota | 5 / 2 | 14,567 / 3,193 | 262 / 100 | 5.4 / 2.0 |
| `qwen3.8-27b` | `sympy__sympy-18189` | Pass / Pass | 3 / 3 | 7,870 / 7,870 | 225 / 225 | 18.8 / 17.5 |
| `qwen3.8-27b` | `sympy__sympy-14711` | Quota / Quota | 2 / 7 | 3,020 / 14,300 | 151 / 623 | 3.1 / 5.3 |
| `qwen3.8-27b` | `pydata__xarray-4629` | Pass / Quota | 4 / 2 | 11,855 / 4,097 | 216 / 87 | 6.5 / 2.2 |
| `qwen3.8-27b` | `pytest-dev__pytest-10051` | Quota / Quota | 5 / 1 | 13,583 / 1,546 | 455 / 72 | 4.9 / 2.4 |
| `nemotron-3.5-lightning` | `sympy__sympy-13480` | Pass / Pass | 3 / 3 | 5,455 / 5,330 | 449 / 932 | 15.9 / 22.1 |
| `nemotron-3.5-lightning` | `django__django-11066` | Pass / Pass | 3 / 3 | 8,510 / 8,488 | 573 / 481 | 21.1 / 40.6 |
| `nemotron-3.5-lightning` | `scikit-learn__scikit-learn-13439` | **Fail** / Pass | 30 / 6 | 129,938 / 21,643 | 4,576 / 671 | 110.2 / 15.2 |
| `nemotron-3.5-lightning` | `sympy__sympy-18189` | Pass / Pass | 3 / 3 | 7,991 / 7,992 | 468 / 462 | 26.7 / 34.7 |
| `nemotron-3.5-lightning` | `sympy__sympy-14711` | Pass / Pass | 13 / 9 | 34,315 / 24,499 | 1,854 / 2,029 | 43.6 / 62.9 |
| `nemotron-3.5-lightning` | `pydata__xarray-4629` | Pass / Pass | 4 / 4 | 12,625 / 12,644 | 420 / 479 | 9.3 / 11.3 |
| `nemotron-3.5-lightning` | `pytest-dev__pytest-10051` | **Fail** / **Fail** | 30 / 30 | 125,794 / 105,151 | 3,594 / 4,537 | 91.5 / 102.7 |
| `command-a-03-2025` | `sympy__sympy-13480` | Pass / Pass | 2 / 2 | 3,908 / 3,908 | 136 / 136 | 12.4 / 21.9 |
| `command-a-03-2025` | `django__django-11066` | Pass / Pass | 4 / 4 | 11,288 / 11,289 | 237 / 238 | 8.8 / 8.0 |
| `command-a-03-2025` | `scikit-learn__scikit-learn-13439` | Pass / Quota | 10 / 20 | 31,827 / 81,355 | 1,371 / 3,239 | 61.4 / 52.2 |
| `command-a-03-2025` | `sympy__sympy-18189` | Pass / Pass | 4 / 4 | 11,052 / 11,052 | 315 / 306 | 45.3 / 27.8 |
| `command-a-03-2025` | `sympy__sympy-14711` | Pass / **Fail** | 12 / 12 | 48,343 / 57,844 | 1,194 / 1,445 | 28.8 / 40.9 |
| `command-a-03-2025` | `pydata__xarray-4629` | Pass / Pass | 4 / 4 | 12,456 / 12,457 | 253 / 254 | 11.8 / 20.3 |
| `command-a-03-2025` | `pytest-dev__pytest-10051` | Pass / **Fail** | 19 / 28 | 82,859 / 234,372 | 3,539 / 9,891 | 83.1 / 217.3 |
| `qwen2.5-coder-32b` | `sympy__sympy-13480` | Pass / Pass | 3 / 3 | 5,153 / 5,154 | 164 / 164 | 10.2 / 9.8 |
| `qwen2.5-coder-32b` | `django__django-11066` | Pass / Pass | 6 / 5 | 15,198 / 12,382 | 389 / 292 | 14.9 / 11.7 |
| `qwen2.5-coder-32b` | `scikit-learn__scikit-learn-13439` | Pass / Pass | 3 / 3 | 7,169 / 7,169 | 162 / 162 | 7.6 / 7.6 |
| `qwen2.5-coder-32b` | `sympy__sympy-18189` | Pass / Pass | 3 / 3 | 7,393 / 7,393 | 170 / 170 | 21.4 / 21.8 |
| `qwen2.5-coder-32b` | `sympy__sympy-14711` | Pass / Pass | 6 / 6 | 12,637 / 12,637 | 457 / 457 | 17.9 / 17.5 |
| `qwen2.5-coder-32b` | `pydata__xarray-4629` | Pass / Pass | 5 / 5 | 13,404 / 13,306 | 262 / 272 | 13.4 / 12.3 |
| `qwen2.5-coder-32b` | `pytest-dev__pytest-10051` | **Fail** / **Fail** | 26 / 20 | 147,806 / 99,813 | 3,853 / 2,454 | 135.4 / 83.7 |
<!-- /table:detail -->

### 2.3 Backing data

Each series is a directory of `evaluations/swebench/`, with one
`<task_id>/solution.json` per task.

<!-- table:backing -->
| Model | Provider | Series 1 | Series 2 |
|---|---:|---:|---:|
| `gemini-3.5-flash-lite` | Google | `2026-12-28_09-48-53` | `2026-12-28_09-53-21` |
| `gemini-3.1-flash-lite` | Google | `2026-12-28_10-08-17` | `2026-12-28_10-15-28` |
| `gemini-3-flash-preview` | Google | `2026-12-28_10-25-55` | `2026-12-28_10-32-18` |
| `laguna-xs-2.1` | NVIDIA | `2026-12-28_10-08-32` | `2026-12-28_10-41-49` |
| `nemotron-3-nano-omni` | NVIDIA | `2026-12-28_11-12-12` | `2026-12-28_11-27-18` |
| `command-a-plus-05-2026` | Cohere | `2026-12-28_11-40-33` | `2026-12-28_11-41-55` |
| `qwen3.8-27b` | Groq | `2026-12-28_11-35-17`<br>`2026-12-28_11-38-17`<br>`2026-12-28_11-49-04`<br>`2026-12-28_11-52-44` | `2026-12-28_11-52-55` |
| `nemotron-3.5-lightning` | NVIDIA | `2026-12-28_11-48-14` | `2026-12-28_11-56-10` |
| `command-a-03-2025` | Cohere | `2026-12-28_11-48-31` | `2026-12-28_11-55-37` |
| `qwen2.5-coder-32b` | Cloudflare | `2026-12-28_11-35-44`<br>`2026-12-28_11-40-15`<br>`2026-12-28_11-49-26`<br>`2026-12-28_12-11-34` | `2026-12-28_11-55-08`<br>`2026-12-28_12-14-12` |
<!-- /table:backing -->

## 3. Provider reliability

- **Response time** covers the request that succeeded, not the waits between two
  attempts.
- **Retries** counts the requests that failed (rate limit, timeout or server
  error). The agent then tries again, possibly with another API key of the same
  provider, until it succeeds or gives up.
- **Availability** is the share of requests that got an answer.
- **Tasks lost** counts the runs stopped because the provider stopped answering.

<!-- table:reliability -->
| Model | Provider | Requests | Avg response (s) | Slowest (s) | Retries | Availability | Tasks lost |
|---|---:|---:|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | Google | 119 | 1.32 | 6.9 | 4 | 96.6% | 0/14 |
| `gemini-3.1-flash-lite` | Google | 123 | 1.79 | 13.9 | 7 | 94.3% | 0/14 |
| `gemini-3-flash-preview` | Google | 92 | 4.75 | 18.4 | 48 | 47.8% | 10/14 |
| `laguna-xs-2.1` | NVIDIA | 134 | 25.23 | 70.8 | 0 | 100.0% | 0/14 |
| `nemotron-3-nano-omni` | NVIDIA | 227 | 7.03 | 78.4 | 1 | 99.6% | 0/14 |
| `command-a-plus-05-2026` | Cohere | 18 | 11.48 | 25.2 | 12 | 33.3% | 12/14 |
| `qwen3.8-27b` | Groq | 90 | 0.50 | 1.4 | 46 | 48.9% | 8/14 |
| `nemotron-3.5-lightning` | NVIDIA | 144 | 3.62 | 31.5 | 0 | 100.0% | 0/14 |
| `command-a-03-2025` | Cohere | 135 | 4.11 | 24.3 | 6 | 95.6% | 1/14 |
| `qwen2.5-coder-32b` | Cloudflare | 97 | 2.76 | 11.1 | 0 | 100.0% | 0/14 |
<!-- /table:reliability -->

**What the free tiers allow**

A limit only means something once it is converted into tasks. The estimates use
the average use per task of the runs that the provider did not stop.

| Provider and model | Free limit | Source | Average use per task | Tasks possible |
|---|---|---|---:|---:|
| Google, `gemini-3-flash-preview` | 20 requests per day, 5 per minute | Error messages | 6.8 requests | about 3 per day |
| Google, Flash-Lite models | Shown only in the account | Not reached | 8.7 requests | not limiting here |
| Cloudflare, `qwen2.5-coder-32b` | 10,000 neurons per day | [Pricing][cf] | 1,632 neurons | about 6 per day |
| Cohere, `command-a-03-2025` | 1,000 requests per month, 20 per minute | [Rate limits][co] | 8.5 requests | about 115 per month |
| Groq, `qwen3.8-27b` | 7,000 input tokens per minute | Error messages | 8,144 input tokens | short tasks only |
| NVIDIA, all models | Varies by model, no public figure | [FAQ][nv] | 9.6 to 16.2 requests | not limiting here |

[cf]: https://developers.cloudflare.com/workers-ai/platform/pricing/
[co]: https://docs.cohere.com/v2/docs/rate-limits
[nv]: https://forums.developer.nvidia.com/t/nvidia-nim-faq/300317

- These are averages: a hard task can use the full 30 iterations. That is more
  than a whole day of `gemini-3-flash-preview`.
- For Cloudflare, we convert tokens at the published rate of this model: 60,000
  neurons per million input tokens and 90,909 per million output tokens. Our 14
  runs used about 22,900 neurons in one day by this count, and the account
  dashboard shows 22,650 for this model. It reports the free limit as exceeded,
  yet no request was refused during our runs. We would not rely on this margin.
- Google applies its limits per project and Groq per organisation, so several
  keys of the same project or organisation share one quota.

**Observations**

- **Being concise pays.** `qwen2.5-coder-32b` passed the six exam tasks in both
  series, in 3 to 6 iterations and never more than 22 s, without a single failed
  request.
- **A free tier can rule out a model by itself.** Google allows
  `gemini-3-flash-preview` only 20 requests per day and 5 per minute for each
  project, as stated in its error messages. One series of 7 tasks needs more
  than that: the quota ran out during series 1, and series 2 solved nothing.
- **Timeouts cost more time than thinking.** With `gemini-3.1-flash-lite`, four
  tasks took about 100 s instead of 10 to 25 s, because one request got no answer
  before our 90 s limit. The retry succeeded each time, so no task was lost.
- **Available does not mean fast.** NVIDIA answered every request of
  `laguna-xs-2.1`, but took 25 s on average and up to 71 s. A task that uses its
  30 iterations then takes about 12 of the 15 minutes allowed.
- **The fastest provider finished the fewest long tasks.** Groq answered in 0.5 s
  on average, but its free tier accepts 7,000 input tokens per minute, and one
  request of our agent can use more than 4,000. The quota stopped 8 of the 14
  runs of `qwen3.8-27b`, and the 6 others all passed. This was with two keys from
  two Groq organisations, so with two separate quotas: a single key would
  probably be stopped sooner. Our agent also gives up after a few seconds, while
  this limit is counted per minute.
- **Some errors are not about quotas.** Cohere stopped 12 of the 14 runs of
  `command-a-plus-05-2026` with an HTTP 422 error, "No valid response generated".
  Eleven of them were stopped at the first request. Our agent does not retry this
  error. The two runs that got their answers both passed, so this score measures
  the endpoint more than the model.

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
it submits, so its best useful gap is 1. A gap of 0 means that the model
submitted in the same reply, before it could see the test results.

"–" means that the event never happened, or that the final patch is empty. Averages ignore these runs.

### 4.2 Averages by model

<!-- table:steps -->
| Model | First read | First edit | Tests pass | Gap to submission | Runs reaching green |
|---|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | 1.7 | 4.2 | 3.5 | 1.5 | 11/14 |
| `gemini-3.1-flash-lite` | 1.0 | 3.0 | 4.3 | 1.9 | 12/14 |
| `gemini-3-flash-preview` | 1.8 | 3.6 | 4.4 | 1.2 | 5/14 |
| `laguna-xs-2.1` | 1.7 | 4.5 | 4.1 | 2.1 | 12/14 |
| `nemotron-3-nano-omni` | 4.3 | 6.7 | 6.3 | 1.0 | 6/14 |
| `command-a-plus-05-2026` | 1.5 | 1.5 | 1.5 | 0.0 | 2/14 |
| `qwen3.8-27b` | 1.2 | 2.2 | 2.2 | 1.0 | 6/14 |
| `nemotron-3.5-lightning` | 2.1 | 4.7 | 3.9 | 1.0 | 11/14 |
| `command-a-03-2025` | 2.0 | 3.5 | 5.3 | 1.0 | 11/14 |
| `qwen2.5-coder-32b` | 2.1 | 3.5 | 3.2 | 1.0 | 12/14 |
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
| `gemini-3.1-flash-lite` | `sympy__sympy-13480` | 1 / 1 | 1 / 1 | 2 / 1 | 3 / 2 | 1 / 1 |
| `gemini-3.1-flash-lite` | `django__django-11066` | 1 / 1 | 2 / 2 | 3 / 3 | 4 / 4 | 1 / 1 |
| `gemini-3.1-flash-lite` | `scikit-learn__scikit-learn-13439` | 1 / 1 | 2 / 2 | – / 10 | 11 / 11 | – / 1 |
| `gemini-3.1-flash-lite` | `sympy__sympy-18189` | 1 / 1 | 2 / 2 | 3 / 3 | 4 / 4 | 1 / 1 |
| `gemini-3.1-flash-lite` | `sympy__sympy-14711` | 1 / 1 | 2 / 2 | 4 / 4 | 5 / 5 | 1 / 1 |
| `gemini-3.1-flash-lite` | `pydata__xarray-4629` | 1 / 1 | 3 / 4 | 3 / 4 | 4 / 5 | 1 / 1 |
| `gemini-3.1-flash-lite` | `pytest-dev__pytest-10051` | 1 / 1 | 9 / 8 | – / 12 | 30 / 24 | – / 12 |
| `gemini-3-flash-preview` | `sympy__sympy-13480` | 1 / – | 3 / – | 3 / – | 4 / – | 1 / – |
| `gemini-3-flash-preview` | `django__django-11066` | 1 / – | 3 / – | 3 / – | – / – | – / – |
| `gemini-3-flash-preview` | `scikit-learn__scikit-learn-13439` | – / – | 2 / – | 3 / – | 4 / – | 1 / – |
| `gemini-3-flash-preview` | `sympy__sympy-18189` | 2 / – | 5 / – | 8 / – | 9 / – | 1 / – |
| `gemini-3-flash-preview` | `sympy__sympy-14711` | – / – | – / – | – / – | – / – | – / – |
| `gemini-3-flash-preview` | `pydata__xarray-4629` | 3 / – | 5 / – | 5 / – | 7 / – | 2 / – |
| `gemini-3-flash-preview` | `pytest-dev__pytest-10051` | – / – | – / – | – / – | – / – | – / – |
| `laguna-xs-2.1` | `sympy__sympy-13480` | 1 / 1 | 2 / 2 | 2 / 2 | 4 / 4 | 2 / 2 |
| `laguna-xs-2.1` | `django__django-11066` | 2 / 1 | 3 / 2 | 3 / 2 | 5 / 4 | 2 / 2 |
| `laguna-xs-2.1` | `scikit-learn__scikit-learn-13439` | 2 / 2 | 6 / 5 | 7 / 5 | 10 / 8 | 3 / 3 |
| `laguna-xs-2.1` | `sympy__sympy-18189` | 2 / 2 | 3 / 4 | 3 / 4 | 5 / 6 | 2 / 2 |
| `laguna-xs-2.1` | `sympy__sympy-14711` | 2 / 1 | 7 / 7 | 7 / 7 | 9 / 9 | 2 / 2 |
| `laguna-xs-2.1` | `pydata__xarray-4629` | 2 / 2 | 3 / 4 | 3 / 4 | 5 / 5 | 2 / 1 |
| `laguna-xs-2.1` | `pytest-dev__pytest-10051` | 2 / 2 | 7 / 8 | – / – | – / – | – / – |
| `nemotron-3-nano-omni` | `sympy__sympy-13480` | 2 / – | 4 / – | 5 / – | 6 / – | 1 / – |
| `nemotron-3-nano-omni` | `django__django-11066` | 7 / 11 | 8 / 12 | 8 / 13 | 9 / 14 | 1 / 1 |
| `nemotron-3-nano-omni` | `scikit-learn__scikit-learn-13439` | – / – | – / – | – / – | – / – | – / – |
| `nemotron-3-nano-omni` | `sympy__sympy-18189` | – / 3 | – / 4 | – / 4 | – / 5 | – / 1 |
| `nemotron-3-nano-omni` | `sympy__sympy-14711` | 3 / – | 13 / – | – / – | – / – | – / – |
| `nemotron-3-nano-omni` | `pydata__xarray-4629` | 2 / 2 | 3 / 3 | 4 / 4 | 5 / 5 | 1 / 1 |
| `nemotron-3-nano-omni` | `pytest-dev__pytest-10051` | – / – | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `sympy__sympy-13480` | – / 1 | – / 1 | – / 1 | – / 1 | – / 0 |
| `command-a-plus-05-2026` | `django__django-11066` | – / – | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `scikit-learn__scikit-learn-13439` | – / – | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `sympy__sympy-18189` | – / – | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `sympy__sympy-14711` | – / – | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `pydata__xarray-4629` | – / 2 | – / 2 | – / 2 | – / 2 | – / 0 |
| `command-a-plus-05-2026` | `pytest-dev__pytest-10051` | – / – | – / – | – / – | – / – | – / – |
| `qwen3.8-27b` | `sympy__sympy-13480` | 1 / 1 | 2 / 2 | 2 / 2 | 3 / 3 | 1 / 1 |
| `qwen3.8-27b` | `django__django-11066` | 1 / – | 2 / – | 2 / – | 3 / – | 1 / – |
| `qwen3.8-27b` | `scikit-learn__scikit-learn-13439` | – / – | – / – | – / – | – / – | – / – |
| `qwen3.8-27b` | `sympy__sympy-18189` | 1 / 1 | 2 / 2 | 2 / 2 | 3 / 3 | 1 / 1 |
| `qwen3.8-27b` | `sympy__sympy-14711` | – / – | – / – | – / – | – / – | – / – |
| `qwen3.8-27b` | `pydata__xarray-4629` | 2 / – | 3 / – | 3 / – | 4 / – | 1 / – |
| `qwen3.8-27b` | `pytest-dev__pytest-10051` | – / – | – / – | – / – | – / – | – / – |
| `nemotron-3.5-lightning` | `sympy__sympy-13480` | 1 / 1 | 2 / 2 | 2 / 2 | 3 / 3 | 1 / 1 |
| `nemotron-3.5-lightning` | `django__django-11066` | 1 / 1 | 2 / 2 | 2 / 2 | 3 / 3 | 1 / 1 |
| `nemotron-3.5-lightning` | `scikit-learn__scikit-learn-13439` | 2 / 2 | 15 / 4 | – / 5 | – / 6 | – / 1 |
| `nemotron-3.5-lightning` | `sympy__sympy-18189` | 1 / 1 | 2 / 2 | 2 / 2 | 3 / 3 | 1 / 1 |
| `nemotron-3.5-lightning` | `sympy__sympy-14711` | 7 / 4 | 12 / 7 | 12 / 8 | 13 / 9 | 1 / 1 |
| `nemotron-3.5-lightning` | `pydata__xarray-4629` | 2 / 2 | 3 / 3 | 3 / 3 | 4 / 4 | 1 / 1 |
| `nemotron-3.5-lightning` | `pytest-dev__pytest-10051` | – / – | – / – | – / – | – / – | – / – |
| `command-a-03-2025` | `sympy__sympy-13480` | – / – | 1 / 1 | 1 / 1 | 2 / 2 | 1 / 1 |
| `command-a-03-2025` | `django__django-11066` | 2 / 2 | 3 / 3 | 3 / 3 | 4 / 4 | 1 / 1 |
| `command-a-03-2025` | `scikit-learn__scikit-learn-13439` | 2 / – | 9 / – | 9 / – | 10 / – | 1 / – |
| `command-a-03-2025` | `sympy__sympy-18189` | 2 / 2 | 3 / 3 | 3 / 3 | 4 / 4 | 1 / 1 |
| `command-a-03-2025` | `sympy__sympy-14711` | 2 / 2 | 3 / 3 | 11 / – | 12 / 12 | 1 / – |
| `command-a-03-2025` | `pydata__xarray-4629` | 2 / 2 | 3 / 3 | 3 / 3 | 4 / 4 | 1 / 1 |
| `command-a-03-2025` | `pytest-dev__pytest-10051` | 2 / 2 | 8 / 3 | 18 / – | 19 / – | 1 / – |
| `qwen2.5-coder-32b` | `sympy__sympy-13480` | 1 / 1 | 2 / 2 | 2 / 2 | 3 / 3 | 1 / 1 |
| `qwen2.5-coder-32b` | `django__django-11066` | 1 / 1 | 5 / 4 | 5 / 4 | 6 / 5 | 1 / 1 |
| `qwen2.5-coder-32b` | `scikit-learn__scikit-learn-13439` | 1 / 1 | 2 / 2 | 2 / 2 | 3 / 3 | 1 / 1 |
| `qwen2.5-coder-32b` | `sympy__sympy-18189` | 1 / 1 | 2 / 2 | 2 / 2 | 3 / 3 | 1 / 1 |
| `qwen2.5-coder-32b` | `sympy__sympy-14711` | 3 / 3 | 4 / 4 | 5 / 5 | 6 / 6 | 1 / 1 |
| `qwen2.5-coder-32b` | `pydata__xarray-4629` | 3 / 3 | 4 / 4 | 4 / 4 | 5 / 5 | 1 / 1 |
| `qwen2.5-coder-32b` | `pytest-dev__pytest-10051` | 5 / 5 | 6 / 6 | – / – | 26 / 20 | – / – |
<!-- /table:steps-detail -->

### 4.4 Observations

- **A model can believe in work that never ran.** On `django-11066`, in series 1,
  Gemini 3.5 Flash-Lite wrote its whole session in one reply: reading, editing,
  testing and submitting, in ten code blocks. The agent runs only the first
  block of a reply, so nothing was edited. In its next reply the model stated
  that the fix was "already applied and tested", and submitted an empty patch.
  In series 2, it worked one step at a time and passed in 4 iterations.
- **A model can undo a correct fix.** On `pytest-10051`, in series 2, Gemini 3.1
  Flash-Lite had all 16 tests passing at step 12, then removed its fix. It came
  back to the same idea at step 23 and submitted at step 24. The likely cause is
  the test output: these tests start other tests that fail on purpose, so the
  word "FAILED" appears even when everything passes.
- **The fallback on the container saved two runs.** On `scikit-learn-13439`,
  Gemini 3.1 Flash-Lite fixed the bug but submitted a sentence in one series and
  an empty text in the other, instead of a patch. Our agent then reads the patch
  from the container, and both runs passed.
- **Reading more does not replace a new idea.** On `pytest-10051`, Laguna made
  the same incomplete fix in both series, at steps 7 and 8, and saw two tests
  fail. It then spent all its remaining steps reading and searching the code,
  without a second edit or test, although our reminders told it that it was
  reading the same lines again.
- **One extra space can lose a task.** Seven runs of Nemotron 3 Nano Omni passed,
  and they are exactly the seven in which an edit succeeded. In the other seven,
  the submitted patch was empty. On `sympy-13480`, in series 2, the model copied
  the line to replace with one space too many: `read_file` shows `590: ` before
  the code, and the model took the separator for indentation. `edit_file` needs
  the exact text, so it refused. The model sent nearly the same edit 11 times and
  used up its output tokens, on a task it had passed in 6 iterations in series 1.
- **A good score can hide a weak point.** `qwen2.5-coder-32b` failed only
  `pytest-10051`, twice. It reached 15 tests out of 16 at step 9, then
  changed the same method again and again with the same result, and submitted
  although one test still failed.
- **The same setup does not give the same score twice.** At temperature 0,
  `command-a-03-2025` passed all 7 tasks in series 1, then 4 of 7 in series 2.
  One of these three losses comes from the quota, the two others from wrong
  patches.
- **A model can read without ever acting.** On `pytest-10051`, Nemotron 3.5
  Lightning used its 30 iterations in both series to read and search the same
  file. It never tried an edit, although from step 6 every observation ended with
  a reminder to make one.

## 5. Ablation study

### 5.1 Method

Each variant changes one thing in the agent and keeps everything else: same
model (`gemini-3.5-flash-lite`), same 7 tasks, 2 series. The reference is the two
series of section 2. The directory of each variant contains a `change.diff` with the
exact change.

| Variant | Change | Series |
|---|---|---|
| Without hints | The `hints_text` of the task is not given to the model | `2026-12-28_12-22-26`, `2026-12-28_12-27-44` |
| Without reminders | The agent no longer adds a note after each observation: steps used, "nothing is edited yet", "submit now" | `2026-12-28_12-41-34`, `2026-12-28_12-47-25` |
| With the quote rule | The system prompt also says: only the first code block runs, so quote code between backticks and never in a block | `2026-12-28_13-10-49`, `2026-12-28_13-17-25` |

### 5.2 Results

<!-- table:ablation -->
| Variant | Tasks | Passed | Iterations | Input tokens | Output tokens | Time (s) |
|---|---:|---:|---:|---:|---:|---:|
| Reference | 4 tasks with hints | 7/8 | 4.8 | 14,726 | 409 | 13.0 |
| Reference | 3 tasks without hints | 4/6 | 12.8 | 64,219 | 1,466 | 24.7 |
| Without hints | 4 tasks with hints | 8/8 | 8.8 | 33,396 | 729 | 19.7 |
| Without hints | 3 tasks without hints | 3/6 | 16.7 | 78,221 | 1,978 | 29.4 |
| Without reminders | 4 tasks with hints | 8/8 | 5.4 | 16,644 | 427 | 20.7 |
| Without reminders | 3 tasks without hints | 3/6 | 17.3 | 68,590 | 1,090 | 36.9 |
| With the quote rule | 4 tasks with hints | 8/8 | 5.2 | 16,513 | 432 | 17.7 |
| With the quote rule | 3 tasks without hints | 4/6 | 12.0 | 51,895 | 628 | 44.7 |
<!-- /table:ablation -->

Iterations by task, series 1 / series 2:

<!-- table:ablation-detail -->
| Variant | `sympy__sympy-13480` | `django__django-11066` | `scikit-learn__scikit-learn-13439` | `sympy__sympy-18189` | `sympy__sympy-14711` | `pydata__xarray-4629` | `pytest-dev__pytest-10051` |
|---|---:|---:|---:|---:|---:|---:|---:|
| Reference | 3 / 3 | 2 (fail) / 4 | 10 / 10 | 3 / 3 | 5 / 7 | 4 / 4 | 27 (fail) / 30 (fail) |
| Without hints | 3 / 4 | 4 / 3 | 11 / 17 | 12 / 16 | 25 (fail) / 16 | 4 / 4 | 21 (fail) / 30 (fail) |
| Without reminders | 3 / 3 | 4 / 5 | 11 / 10 | 3 / 4 | 30 (fail) / 6 | 4 / 4 | 30 (fail) / 30 (fail) |
| With the quote rule | 3 / 3 | 4 / 5 | 8 / 11 | 5 / 3 | 8 / 12 | 3 / 4 | 23 (fail) / 22 (fail) |
<!-- /table:ablation-detail -->

### 5.3 Effect of the hints

Only four tasks have hints. The three others receive exactly the same prompt in
both variants, so they show how much the results vary by chance.

- **No effect on the number of tasks solved.** The tasks with hints went from 7/8
  to 8/8 without them, which is within chance: the only failure of the reference
  is the empty patch described in section 4.4.
- **On average, the cost cannot be separated from chance.** Without hints, the
  four tasks took 4.0 more iterations. But the three tasks with an unchanged
  prompt also took 3.8 more, mostly because of `sympy-14711`.
- **One clear effect: `sympy-18189`.** It went from 3 iterations in both series to
  12 and 16. Its hints contain the exact patch, so with them the model only has to
  copy it. Without them, it found the fix by itself in both series.

The agent therefore does not depend on hints to solve these tasks. We keep them:
they are part of the task input, and they save steps when they contain the fix.
A pass on `sympy-18189` with hints says little about a model.

### 5.4 Effect of the reminders

- **Same score, 11/14 in both variants.** On the easy tasks, nothing changes: the
  model edits and submits within a few steps, before any reminder matters.
- **On the two hardest tasks, the model hesitates longer.** Without reminders, two
  of the four runs on `sympy-14711` and `pytest-10051` read the code for 30
  iterations and never tried an edit. A third one made its first edit at step 23.
- **With reminders, this never happened with this model.** The two tasks have no
  hints, so the reference and the "without hints" variant ran them under the same
  conditions. In these eight runs, the first edit came at step 15 at the latest.

This suggests that the reminders push the model to act, but the sample is too
small to prove it. They cost few tokens and we keep them. They do not work on
every model: Nemotron 3.5 Lightning ignored them twice (section 4.4).

### 5.5 Effect of the quote rule

Our agent runs only the first code block of a reply. When the model quotes code in
a block before its real command, the command is ignored and the step is lost. This
variant adds a rule against it, where the two others remove something.

- **Fewer ignored blocks.** This happened in 1 step out of 114 with the rule,
  against 3 out of 115 in the reference.
- **One more task solved, 12/14 against 11/14.** The difference is `django-11066`,
  which the reference lost in series 1 because of a reply with ten code blocks:
  the very problem the rule targets. This is still a single run.
- **No help on the hardest task.** `pytest-10051` failed twice in both variants.

An earlier trial had made us drop this rule: on `pytest-10051`, it had failed three
times out of three, and the model explained its steps less often. This larger
test does not confirm that it harms the agent, nor does it prove that it helps.

### 5.6 What the ablations show

- **No change moved the score by more than one task out of 14**, which is within
  chance. The score alone cannot justify any of these three features.
- **The steps tell more than the score.** They show that hints can contain the
  answer, and that without reminders the model may never try an edit.
- **Two series are not enough for small effects.** The same task with the same
  prompt took from 5 to 25 iterations (`sympy-14711`).
