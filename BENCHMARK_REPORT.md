# SWE-bench Model Benchmark Report

**In short:** we ran 10 free-tier models on 7 tasks, twice each (140 runs). Our agent
now calls `gemini-3.1-flash-lite` first: it solved all the exam tasks in few
iterations. If it becomes unavailable, `laguna-xs-2.1` takes over, then
`gemini-3.5-flash-lite`, then `command-a-03-2025`.

## 1. Setup

### Models

| Model | Provider | Why we tested it |
|---|---|---|
| `gemini-3.5-flash-lite` | Google AI Studio | First model of our agent before this benchmark |
| `gemini-3.1-flash-lite` | Google AI Studio | Previous generation: is the newer one better? |
| `gemini-3-flash-preview` | Google AI Studio | Larger Gemini |
| `poolside/laguna-xs-2.1` | NVIDIA NIM | Specialised in code |
| `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | NVIDIA NIM | Small reasoning model: is reasoning worth its tokens? |
| `nvidia/nemotron-3.5-lightning-30b-a3b` | NVIDIA NIM | Verbose: tests our limit on output tokens |
| `command-a-03-2025` | Cohere | General-purpose, no long reasoning |
| `command-a-plus-05-2026` | Cohere | More recent version of the previous one |
| `@cf/qwen/qwen2.5-coder-32b-instruct` | Cloudflare Workers AI | Specialised in code, very concise |
| `qwen/qwen3.8-27b` | Groq | Very fast, but with a strict quota per minute |

All of them have a free tier and returned correct code on a first short prompt.
Together they cover 5 providers, several sizes, and models with and without reasoning.

### Tasks

We use 7 tasks of SWE-bench Verified, from 5 repositories:

- **The six tasks of the exam pool**, because they are the ones our agent must solve:
  `sympy-13480`, `django-11066`, `scikit-learn-13439`, `sympy-18189`, `sympy-14711`
  and `xarray-4629`.
- **`pytest-10051`**, a harder task from another repository. We developed the agent on
  the first six, so this one shows how it behaves elsewhere.

They ask for different things: follow an error message, find a silent bug, add a
method, search a large code base. The first four come with hints (`hints_text`).

### Protocol

- Same agent for all models (commit `7a47c41`), temperature 0, 2 series per model.
- Limits per task: 30 iterations, 300,000 input tokens, 10,000 output tokens, 900 s.
- One model per run: the fallback to another model is disabled.
- A run passes when `moulinette validate swebench` accepts its correctness and its
  metrics. A run stopped by its provider is kept, and counts as not passed.

To reproduce a series:

```bash
scripts/eval_swebench.sh \
  -u https://generativelanguage.googleapis.com/v1beta/openai \
  -m gemini-3.1-flash-lite \
  -i "django__django-11066 pydata__xarray-4629 scikit-learn__scikit-learn-13439 sympy__sympy-13480 sympy__sympy-18189 sympy__sympy-14711 pytest-dev__pytest-10051"
```

## 2. Results

✅ passed, ❌ failed, ⏸️ stopped by the provider (series 1, then series 2).

| Model | sympy-13480 | django-11066 | sklearn-13439 | sympy-18189 | sympy-14711 | xarray-4629 | pytest-10051 | Passed |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini-3.1-flash-lite` | ✅ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ❌ ✅ | 13/14 |
| `laguna-xs-2.1` | ✅ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ❌ ❌ | 12/14 |
| `qwen2.5-coder-32b` | ✅ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ❌ ❌ | 12/14 |
| `gemini-3.5-flash-lite` | ✅ ✅ | ❌ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ❌ ❌ | 11/14 |
| `nemotron-3.5-lightning` | ✅ ✅ | ✅ ✅ | ❌ ✅ | ✅ ✅ | ✅ ✅ | ✅ ✅ | ❌ ❌ | 11/14 |
| `command-a-03-2025` | ✅ ✅ | ✅ ✅ | ✅ ⏸️ | ✅ ✅ | ✅ ❌ | ✅ ✅ | ✅ ❌ | 11/14 |
| `nemotron-3-nano-omni` | ✅ ❌ | ✅ ✅ | ❌ ❌ | ❌ ✅ | ✅ ❌ | ✅ ✅ | ❌ ❌ | 7/14 |
| `qwen3.8-27b` | ✅ ✅ | ✅ ⏸️ | ⏸️ ⏸️ | ✅ ✅ | ⏸️ ⏸️ | ✅ ⏸️ | ⏸️ ⏸️ | 6/14 |
| `gemini-3-flash-preview` | ✅ ⏸️ | ✅ ⏸️ | ✅ ⏸️ | ✅ ⏸️ | ⏸️ ⏸️ | ✅ ⏸️ | ⏸️ ⏸️ | 5/14 |
| `command-a-plus-05-2026` | ⏸️ ✅ | ⏸️ ⏸️ | ⏸️ ⏸️ | ⏸️ ⏸️ | ⏸️ ⏸️ | ⏸️ ✅ | ⏸️ ⏸️ | 2/14 |

Averages per task, without the runs stopped by the provider:

| Model | Passed (series 1 + 2) | Iterations | Input tokens | Output tokens | Time (s) | Cost per solved task |
|---|---:|---:|---:|---:|---:|---:|
| `gemini-3.1-flash-lite` | 13/14 (6 + 7) | 8.3 | 40,414 | 1,341 | 50.5 | 1.30 ¢ |
| `laguna-xs-2.1` | 12/14 (6 + 6) | 9.6 | 34,538 | 636 | 247.9 | 0.25 ¢ |
| `qwen2.5-coder-32b` | 12/14 (6 + 6) | 6.9 | 26,187 | 673 | 27.5 | 2.09 ¢ |
| `gemini-3.5-flash-lite` | 11/14 (5 + 6) | 8.2 | 35,937 | 862 | 18.0 | 1.65 ¢ |
| `nemotron-3.5-lightning` | 11/14 (5 + 6) | 10.3 | 36,455 | 1,538 | 43.4 | 0.41 ¢ |
| `command-a-03-2025` | 11/14 (7 + 4) | 8.4 | 40,973 | 1,486 | 45.2 | 16.01 ¢ |
| `nemotron-3-nano-omni` | 7/14 (4 + 3) | 16.1 | 60,593 | 5,890 | 123.7 | 3.37 ¢ |
| `qwen3.8-27b` | 6/14 (4 + 2) | 3.2 | 8,144 | 195 | 10.2 | 1.60 ¢ |
| `gemini-3-flash-preview` | 5/14 (5 + 0) | 6.0 | 25,379 | 4,282 | 39.8 | 3.15 ¢ |
| `command-a-plus-05-2026` | 2/14 (0 + 2) | 1.5 | 4,454 | 5,436 | 34.5 | no price found |

![Runs passed, failed and stopped by the provider, for each model](evaluations/charts/outcomes.svg)

![Runs passed against average time per task, for each model](evaluations/charts/solved_vs_time.svg)

<details>
<summary><b>Full results by model and task</b>: iterations, tokens and time (series 1 / series 2)</summary>

| Model | Task | Result | Iterations | Input tokens | Output tokens | Time (s) |
|---|---:|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | `sympy-13480` | Pass / Pass | 3 / 3 | 6,246 / 6,392 | 231 / 373 | 8.4 / 10.4 |
| `gemini-3.5-flash-lite` | `django-11066` | **Fail** / Pass | 2 / 4 | 5,672 / 11,587 | 631 / 268 | 8.8 / 6.7 |
| `gemini-3.5-flash-lite` | `scikit-learn-13439` | Pass / Pass | 10 / 10 | 38,157 / 32,424 | 740 / 599 | 14.3 / 13.5 |
| `gemini-3.5-flash-lite` | `sympy-18189` | Pass / Pass | 3 / 3 | 8,660 / 8,667 | 213 / 215 | 21.3 / 20.8 |
| `gemini-3.5-flash-lite` | `sympy-14711` | Pass / Pass | 5 / 7 | 12,143 / 25,590 | 515 / 608 | 8.1 / 14.8 |
| `gemini-3.5-flash-lite` | `xarray-4629` | Pass / Pass | 4 / 4 | 13,433 / 13,469 | 171 / 223 | 7.9 / 7.6 |
| `gemini-3.5-flash-lite` | `pytest-10051` | **Fail** / **Fail** | 27 / 30 | 122,777 / 197,902 | 1,484 / 5,798 | 42.1 / 67.7 |
| `gemini-3.1-flash-lite` | `sympy-13480` | Pass / Pass | 3 / 2 | 6,611 / 4,099 | 222 / 143 | 8.1 / 97.1 |
| `gemini-3.1-flash-lite` | `django-11066` | Pass / Pass | 4 / 4 | 12,478 / 12,478 | 269 / 269 | 98.8 / 15.5 |
| `gemini-3.1-flash-lite` | `scikit-learn-13439` | Pass / Pass | 11 / 11 | 37,566 / 43,469 | 1,495 / 1,471 | 23.8 / 108.0 |
| `gemini-3.1-flash-lite` | `sympy-18189` | Pass / Pass | 4 / 4 | 13,104 / 13,228 | 926 / 1,013 | 39.3 / 23.7 |
| `gemini-3.1-flash-lite` | `sympy-14711` | Pass / Pass | 5 / 5 | 21,022 / 21,022 | 1,052 / 1,052 | 11.6 / 12.0 |
| `gemini-3.1-flash-lite` | `xarray-4629` | Pass / Pass | 4 / 5 | 18,123 / 26,091 | 593 / 1,075 | 12.0 / 105.9 |
| `gemini-3.1-flash-lite` | `pytest-10051` | **Fail** / Pass | 30 / 24 | 186,425 / 150,084 | 4,795 / 4,397 | 65.2 / 86.1 |
| `gemini-3-flash-preview` | `sympy-13480` | Pass / Quota | 4 / – | 8,561 / – | 2,516 / – | 26.8 / – |
| `gemini-3-flash-preview` | `django-11066` | Pass / Quota | 13 / – | 52,493 / – | 1,665 / – | 40.6 / – |
| `gemini-3-flash-preview` | `scikit-learn-13439` | Pass / Quota | 4 / – | 21,125 / – | 4,745 / – | 22.4 / – |
| `gemini-3-flash-preview` | `sympy-18189` | Pass / Quota | 9 / – | 32,642 / – | 6,768 / – | 67.0 / – |
| `gemini-3-flash-preview` | `sympy-14711` | Quota / Quota | 6 / – | 22,356 / – | 3,309 / – | 37.9 / – |
| `gemini-3-flash-preview` | `xarray-4629` | Pass / Quota | 7 / 1 | 39,188 / 2,203 | 3,099 / 716 | 42.8 / 20.4 |
| `gemini-3-flash-preview` | `pytest-10051` | Quota / Quota | – / – | – / – | – / – | – / – |
| `laguna-xs-2.1` | `sympy-13480` | Pass / Pass | 4 / 4 | 8,259 / 8,251 | 261 / 262 | 136.1 / 112.3 |
| `laguna-xs-2.1` | `django-11066` | Pass / Pass | 5 / 4 | 15,519 / 12,885 | 358 / 296 | 117.5 / 116.4 |
| `laguna-xs-2.1` | `scikit-learn-13439` | Pass / Pass | 10 / 8 | 31,788 / 31,673 | 836 / 695 | 368.7 / 231.3 |
| `laguna-xs-2.1` | `sympy-18189` | Pass / Pass | 5 / 6 | 14,031 / 18,162 | 377 / 457 | 171.0 / 193.2 |
| `laguna-xs-2.1` | `sympy-14711` | Pass / Pass | 9 / 9 | 19,716 / 20,273 | 609 / 681 | 148.2 / 222.8 |
| `laguna-xs-2.1` | `xarray-4629` | Pass / Pass | 5 / 5 | 16,625 / 13,934 | 482 / 174 | 162.5 / 73.1 |
| `laguna-xs-2.1` | `pytest-10051` | **Fail** / **Fail** | 30 / 30 | 137,582 / 134,831 | 1,621 / 1,801 | 718.8 / 699.2 |
| `nemotron-3-nano-omni` | `sympy-13480` | Pass / **Fail** | 6 / 26 | 10,364 / 66,078 | 986 / 9,824 | 22.4 / 171.4 |
| `nemotron-3-nano-omni` | `django-11066` | Pass / Pass | 9 / 14 | 33,384 / 57,883 | 983 / 1,109 | 22.0 / 23.7 |
| `nemotron-3-nano-omni` | `scikit-learn-13439` | **Fail** / **Fail** | 25 / 30 | 92,867 / 116,167 | 9,900 / 8,113 | 210.4 / 176.1 |
| `nemotron-3-nano-omni` | `sympy-18189` | **Fail** / Pass | 21 / 5 | 67,561 / 12,410 | 9,900 / 1,282 | 155.4 / 38.1 |
| `nemotron-3-nano-omni` | `sympy-14711` | Pass / **Fail** | 28 / 22 | 133,423 / 133,199 | 9,874 / 9,900 | 200.4 / 239.9 |
| `nemotron-3-nano-omni` | `xarray-4629` | Pass / Pass | 5 / 5 | 13,077 / 13,272 | 423 / 368 | 16.7 / 10.8 |
| `nemotron-3-nano-omni` | `pytest-10051` | **Fail** / **Fail** | 26 / 4 | 79,615 / 19,008 | 9,900 / 9,900 | 163.1 / 280.7 |
| `command-a-plus-05-2026` | `sympy-13480` | Error / Pass | – / 1 | – / 1,168 | – / 2,872 | – / 21.2 |
| `command-a-plus-05-2026` | `django-11066` | Error / Error | 3 / – | 7,051 / – | 695 / – | 14.6 / – |
| `command-a-plus-05-2026` | `scikit-learn-13439` | Error / Error | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `sympy-18189` | Error / Error | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `sympy-14711` | Error / Error | – / – | – / – | – / – | – / – |
| `command-a-plus-05-2026` | `xarray-4629` | Error / Pass | – / 2 | – / 7,739 | – / 8,000 | – / 47.8 |
| `command-a-plus-05-2026` | `pytest-10051` | Error / Error | – / – | – / – | – / – | – / – |
| `qwen3.8-27b` | `sympy-13480` | Pass / Pass | 3 / 3 | 5,555 / 5,555 | 187 / 169 | 6.8 / 6.7 |
| `qwen3.8-27b` | `django-11066` | Pass / Quota | 3 / 1 | 10,156 / 2,008 | 150 / 43 | 4.9 / 1.9 |
| `qwen3.8-27b` | `scikit-learn-13439` | Quota / Quota | 5 / 2 | 14,567 / 3,193 | 262 / 100 | 5.4 / 2.0 |
| `qwen3.8-27b` | `sympy-18189` | Pass / Pass | 3 / 3 | 7,870 / 7,870 | 225 / 225 | 18.8 / 17.5 |
| `qwen3.8-27b` | `sympy-14711` | Quota / Quota | 2 / 7 | 3,020 / 14,300 | 151 / 623 | 3.1 / 5.3 |
| `qwen3.8-27b` | `xarray-4629` | Pass / Quota | 4 / 2 | 11,855 / 4,097 | 216 / 87 | 6.5 / 2.2 |
| `qwen3.8-27b` | `pytest-10051` | Quota / Quota | 5 / 1 | 13,583 / 1,546 | 455 / 72 | 4.9 / 2.4 |
| `nemotron-3.5-lightning` | `sympy-13480` | Pass / Pass | 3 / 3 | 5,455 / 5,330 | 449 / 932 | 15.9 / 22.1 |
| `nemotron-3.5-lightning` | `django-11066` | Pass / Pass | 3 / 3 | 8,510 / 8,488 | 573 / 481 | 21.1 / 40.6 |
| `nemotron-3.5-lightning` | `scikit-learn-13439` | **Fail** / Pass | 30 / 6 | 129,938 / 21,643 | 4,576 / 671 | 110.2 / 15.2 |
| `nemotron-3.5-lightning` | `sympy-18189` | Pass / Pass | 3 / 3 | 7,991 / 7,992 | 468 / 462 | 26.7 / 34.7 |
| `nemotron-3.5-lightning` | `sympy-14711` | Pass / Pass | 13 / 9 | 34,315 / 24,499 | 1,854 / 2,029 | 43.6 / 62.9 |
| `nemotron-3.5-lightning` | `xarray-4629` | Pass / Pass | 4 / 4 | 12,625 / 12,644 | 420 / 479 | 9.3 / 11.3 |
| `nemotron-3.5-lightning` | `pytest-10051` | **Fail** / **Fail** | 30 / 30 | 125,794 / 105,151 | 3,594 / 4,537 | 91.5 / 102.7 |
| `command-a-03-2025` | `sympy-13480` | Pass / Pass | 2 / 2 | 3,908 / 3,908 | 136 / 136 | 12.4 / 21.9 |
| `command-a-03-2025` | `django-11066` | Pass / Pass | 4 / 4 | 11,288 / 11,289 | 237 / 238 | 8.8 / 8.0 |
| `command-a-03-2025` | `scikit-learn-13439` | Pass / Quota | 10 / 20 | 31,827 / 81,355 | 1,371 / 3,239 | 61.4 / 52.2 |
| `command-a-03-2025` | `sympy-18189` | Pass / Pass | 4 / 4 | 11,052 / 11,052 | 315 / 306 | 45.3 / 27.8 |
| `command-a-03-2025` | `sympy-14711` | Pass / **Fail** | 12 / 12 | 48,343 / 57,844 | 1,194 / 1,445 | 28.8 / 40.9 |
| `command-a-03-2025` | `xarray-4629` | Pass / Pass | 4 / 4 | 12,456 / 12,457 | 253 / 254 | 11.8 / 20.3 |
| `command-a-03-2025` | `pytest-10051` | Pass / **Fail** | 19 / 28 | 82,859 / 234,372 | 3,539 / 9,891 | 83.1 / 217.3 |
| `qwen2.5-coder-32b` | `sympy-13480` | Pass / Pass | 3 / 3 | 5,153 / 5,154 | 164 / 164 | 10.2 / 9.8 |
| `qwen2.5-coder-32b` | `django-11066` | Pass / Pass | 6 / 5 | 15,198 / 12,382 | 389 / 292 | 14.9 / 11.7 |
| `qwen2.5-coder-32b` | `scikit-learn-13439` | Pass / Pass | 3 / 3 | 7,169 / 7,169 | 162 / 162 | 7.6 / 7.6 |
| `qwen2.5-coder-32b` | `sympy-18189` | Pass / Pass | 3 / 3 | 7,393 / 7,393 | 170 / 170 | 21.4 / 21.8 |
| `qwen2.5-coder-32b` | `sympy-14711` | Pass / Pass | 6 / 6 | 12,637 / 12,637 | 457 / 457 | 17.9 / 17.5 |
| `qwen2.5-coder-32b` | `xarray-4629` | Pass / Pass | 5 / 5 | 13,404 / 13,306 | 262 / 272 | 13.4 / 12.3 |
| `qwen2.5-coder-32b` | `pytest-10051` | **Fail** / **Fail** | 26 / 20 | 147,806 / 99,813 | 3,853 / 2,454 | 135.4 / 83.7 |

</details>

- **Six models solve most tasks, with 11 to 13 runs out of 14.** These gaps are too
  small to rank them on success alone, as the next point shows.
- **Repeatability: the same test does not always give the same result.** When the
  provider stopped neither run, both gave the same result in 42 pairs out of 50. So we
  do not rank models separated by only one or two successes. For example,
  `command-a-03-2025` solved 7 tasks, then 4, with one run stopped by a quota.
- **Three models were stopped by their provider, not by the tasks:** `qwen3.8-27b`,
  `gemini-3-flash-preview` and `command-a-plus-05-2026`.
- **Failing is expensive.** A failed run uses 2 to 12 times more input tokens than a
  passed one, because the model keeps searching until a limit stops it.

**Cost.** Our runs were free. The last column applies public paid prices, read on
2026-12-28, to the tokens of all 14 runs. In dollars per million input / output
tokens: [Google][p-go] 3.1 Lite 0.25 / 1.50, 3.5 Lite 0.30 / 2.50, 3 Flash 0.50 / 3.00;
[Laguna][p-la] 0.06 / 0.12; [Nemotron Lightning][p-li] 0.08 / 0.20;
[Nemotron Nano][p-om] 0.20 / 0.80; [Command A][p-co] 2.50 / 10.00;
[Qwen 2.5][cf] 0.66 / 1.00; [Qwen 3.8][p-gr] 0.80 / 4.00. The NVIDIA models use the
price of another host.

## 3. Provider reliability

| Model | Provider | Avg response (s) | Failed requests (retried) | Availability | Runs stopped |
|---|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | Google | 1.32 | 4 of 119 | 96.6% | 0/14 |
| `gemini-3.1-flash-lite` | Google | 1.79 | 7 of 123 | 94.3% | 0/14 |
| `gemini-3-flash-preview` | Google | 4.75 | 48 of 92 | 47.8% | 10/14 |
| `laguna-xs-2.1` | NVIDIA | 25.23 | 0 of 134 | 100.0% | 0/14 |
| `nemotron-3-nano-omni` | NVIDIA | 7.03 | 1 of 227 | 99.6% | 0/14 |
| `command-a-plus-05-2026` | Cohere | 11.48 | 12 of 18 | 33.3% | 12/14 |
| `qwen3.8-27b` | Groq | 0.50 | 46 of 90 | 48.9% | 8/14 |
| `nemotron-3.5-lightning` | NVIDIA | 3.62 | 0 of 144 | 100.0% | 0/14 |
| `command-a-03-2025` | Cohere | 4.11 | 6 of 135 | 95.6% | 1/14 |
| `qwen2.5-coder-32b` | Cloudflare | 2.76 | 0 of 97 | 100.0% | 0/14 |

Availability is the share of requests that got an answer.

- **A small quota can rule out a good model.** `gemini-3-flash-preview` allows
  20 requests per day, about 3 tasks. Groq answers in 0.5 s, but its limit of 7,000
  input tokens per minute stopped 8 runs out of 14.
- **Available does not mean fast.** `laguna-xs-2.1` never failed a request, but needs
  25 s per answer.
- **Some errors are not quotas.** Cohere stopped 12 runs of `command-a-plus-05-2026`
  with an HTTP 422 error, "No valid response generated".

## 4. Intermediary metrics

Average iteration at which each event happens, in the runs where the tests end up
passing:

| Model | Runs where tests pass | First read | First edit | Tests pass | Gap to submission |
|---|---:|---:|---:|---:|---:|
| `gemini-3.5-flash-lite` | 11/14 | 1.5 | 3.3 | 3.5 | 1.5 |
| `gemini-3.1-flash-lite` | 12/14 | 1.0 | 2.6 | 4.3 | 1.9 |
| `gemini-3-flash-preview` | 5/14 | 1.8 | 3.6 | 4.4 | 1.2 |
| `laguna-xs-2.1` | 12/14 | 1.7 | 4.0 | 4.1 | 2.1 |
| `nemotron-3-nano-omni` | 6/14 | 4.5 | 5.7 | 6.3 | 1.0 |
| `command-a-plus-05-2026` | 2/14 | 1.5 | 1.5 | 1.5 | 0.0 |
| `qwen3.8-27b` | 6/14 | 1.2 | 2.2 | 2.2 | 1.0 |
| `nemotron-3.5-lightning` | 11/14 | 2.1 | 3.7 | 3.9 | 1.0 |
| `command-a-03-2025` | 11/14 | 2.0 | 3.6 | 5.3 | 1.0 |
| `qwen2.5-coder-32b` | 12/14 | 1.7 | 3.1 | 3.2 | 1.0 |

- **First read / first edit:** first time the agent reads / edits a source file of its
  final patch.
- **Tests pass:** first `run_tests` without failure after an edit. Each task starts
  with one failing test, so this is also when failures first decrease.
- **Gap:** iterations between "tests pass" and `final_answer`. A gap of 1 is normal:
  the agent reads the test results, then submits.

What they show:

- **Finding the file is not the problem.** Most models read the right file by
  iteration 2. Failures come later, when they edit.
- **One extra space can lose a task.** `nemotron-3-nano-omni` copied the space that
  follows the line number in `read_file`. `edit_file` needs the exact text, so it
  refused the same edit 11 times.
- **Some models read without acting.** On `pytest-10051`, `nemotron-3.5-lightning`
  read for 30 iterations in both series, without a single edit.

## 5. Ablation study

Each variant changes one thing. The model (`gemini-3.5-flash-lite`), the 7 tasks and
the 2 series stay the same.

| Variant | Change | Passed | Series |
|---|---|---:|---|
| Reference | None | 11/14 | `2026-12-28_09-48-53`, `2026-12-28_09-53-21` |
| Without hints | The model does not get the hints of the task | 11/14 | `2026-12-28_12-22-26`, `2026-12-28_12-27-44` |
| Without reminders | No note after each observation, such as "nothing is edited yet" | 11/14 | `2026-12-28_12-41-34`, `2026-12-28_12-47-25` |
| With the quote rule | The prompt adds: only your first code block is executed | 12/14 | `2026-12-28_13-10-49`, `2026-12-28_13-17-25` |

Iterations by task (series 1 / series 2):

| Variant | `sympy-13480` | `django-11066` | `scikit-learn-13439` | `sympy-18189` | `sympy-14711` | `xarray-4629` | `pytest-10051` |
|---|---:|---:|---:|---:|---:|---:|---:|
| Reference | 3 / 3 | 2 (fail) / 4 | 10 / 10 | 3 / 3 | 5 / 7 | 4 / 4 | 27 (fail) / 30 (fail) |
| Without hints | 3 / 4 | 4 / 3 | 11 / 17 | 12 / 16 | 25 (fail) / 16 | 4 / 4 | 21 (fail) / 30 (fail) |
| Without reminders | 3 / 3 | 4 / 5 | 11 / 10 | 3 / 4 | 30 (fail) / 6 | 4 / 4 | 30 (fail) / 30 (fail) |
| With the quote rule | 3 / 3 | 4 / 5 | 8 / 11 | 5 / 3 | 8 / 12 | 3 / 4 | 23 (fail) / 22 (fail) |

- **Hints save iterations.** Without them, `sympy-18189` goes from 3 iterations to 12
  and 16: its hints contain the exact fix. The agent still solves it.
- **Reminders push the model to edit.** Without them, 2 of the 4 runs on `sympy-14711`
  and `pytest-10051` never tried an edit. With them, all did.
- **The quote rule targets a failure we saw.** On `django-11066`, one reply contained
  ten code blocks: only the first one ran, and the patch was empty.

No change moves the score by more than one task, which can be chance. The effects are
visible in the iterations, not in the score. We keep the hints and the reminders, and
we add the quote rule.

## 6. Conclusions

### Models we selected

We compare the models on the exam tasks, first on success, then on iterations. We
also want several providers, so that an outage does not stop the agent.

| Order | Model | Exam tasks | Iterations (min–max) | Why |
|---:|---|---:|---:|---|
| 1 | `gemini-3.1-flash-lite` (Google) | 12/12 | 5.2 (2–11) | Solves every exam task, and submits right after the tests pass |
| 2 | `laguna-xs-2.1` (NVIDIA) | 12/12 | 6.2 (4–10) | Another provider, and no failed request. It is slow, but its longest exam task took 369 s out of 900 |
| 3 | `gemini-3.5-flash-lite` (Google) | 11/12 | 4.8 (2–10) | Few iterations and the fastest of the good models, but same provider as the first |
| 4 | `command-a-03-2025` (Cohere) | 10/12 | 5.6 (2–12) | Last resort: a third provider, for the day Google and NVIDIA both fail |

**Why Cohere is last.** `command-a-03-2025` is less regular than the others: 7 tasks
solved in the first series, then 4, with one run stopped by a quota (left out of its
iterations above). It is also the most expensive model, and its free key allows 1,000
requests per month. We first discarded it, then added it on 2026-12-29: it is only
called when the three others have failed.

**Newer is not always better:** on our tasks, Gemini 3.1 did at least as well as 3.5.

**Check of the final agent.** After the benchmark we added the quote rule, and we
corrected a reminder that said "nothing is edited yet" after a successful edit. With
this version (commit `ddf19d9`), `gemini-3.1-flash-lite` passed 18/18
exam tasks in 3.3 iterations on average, instead of 5.2 (series
`2026-12-28_13-46-54`,
`2026-12-28_13-50-50`,
`2026-12-28_13-57-59`).

**With the secured sandbox.** We then restricted what the generated code can import
and open. The same model still passed 12/12, but needed 5.8 iterations: the prompt
said it could write files in `/testbed`, a directory that only exists in the
container. We told it to use only the tools, and removed that directory from the
allowed ones. It now passes 12/12 in 3.0 iterations (series
`2026-12-28_15-11-39`,
`2026-12-28_15-11-44`).
**A wrong sentence in the prompt cost more iterations than the restrictions
themselves.**

### Models we disregarded

| Model | Reason |
|---|---|
| `qwen2.5-coder-32b` | Excellent results (12/12, 4.2 iterations), but its daily quota covers about 6 tasks, and Cloudflare refused a request later that day. Its URL also contains an account number, which our list of providers cannot hold |
| `nemotron-3.5-lightning` | Good (11/12, 7.0 iterations) and much faster than Laguna, but no better on success or iterations. It uses the same provider, so it would not help if NVIDIA is down |
| `nemotron-3-nano-omni` | 7/14, with many refused edits |
| `qwen3.8-27b`, `gemini-3-flash-preview` | Free quotas too small for our agent |
| `command-a-plus-05-2026` | 12 runs out of 14 stopped by errors |

### Limits

Two series on 7 tasks are enough to discard the weak models, not to rank the good
ones. Six of the tasks were used to develop the agent. Quotas and response times were
measured on a single day, and can change.

## Backing data

Each series is a directory of `evaluations/swebench/`, with one
`<task_id>/solution.json` per task, a `summary.csv` and a `run_info.txt`. Some series
were run in several parts to fit the quotas. In these files, our Cloudflare account
identifier is replaced by `CLOUDFLARE_ACCOUNT_ID`.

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

[cf]: https://developers.cloudflare.com/workers-ai/platform/pricing/
[p-go]: https://ai.google.dev/gemini-api/docs/pricing
[p-la]: https://openrouter.ai/compare/amazon/nova-2-lite-v1/poolside/laguna-xs-2.1
[p-li]: https://openrouter.ai/nvidia/nemotron-3.5-lightning
[p-om]: https://deepinfra.com/nvidia/Nemotron-3-Nano-Omni-30B-A3B-Reasoning/voice
[p-gr]: https://computeprices.com/providers/groq/models/qwen3-8-27b
[p-co]: https://docs.cohere.com/docs/command-a
