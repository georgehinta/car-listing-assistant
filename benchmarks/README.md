# Benchmarks

Run from the repository root with Ollama running. Raw results go to `benchmarks/results/` (git-ignored);
summaries worth keeping are recorded below.

```powershell
python -m benchmarks.model_baseline              # both configured models, 3 warm runs per prompt
python -m benchmarks.model_baseline --runs 5 --models qwen3:8b
```

## Model baseline — 2026-11-17

**Setup:** RTX 3070 8 GB, i7-10700K, 32 GB RAM, Windows 11, Ollama 0.40.16, Q4_K_M weights.
`temperature 0`, `seed 42`, `format: json`, thinking off, 4,096-token context (Ollama default).
Medians of 3 warm runs; each model was loaded alone (others unloaded first).

| Model | In GPU memory | Cold load | Prompt | Median latency | Output tok/s | Output tokens |
|---|---|---|---|---|---|---|
| qwen3:8b | 100% of 5.59 GB | 7.2 s | `json_ack` (29 tokens in) | 92 ms | 85 | 6 |
| qwen3:8b | 100% of 5.59 GB | 7.2 s | `listing_fields` (134 tokens in) | **1.4 s** | **72** | 97 |
| qwen3:14b | 62% of 10.17 GB | 13.7 s | `json_ack` (29 tokens in) | 0.8 s | 9 | 6 |
| qwen3:14b | 62% of 10.17 GB | 13.7 s | `listing_fields` (134 tokens in) | **11.3 s** | **7.2** | 80 |

**Findings**

1. `qwen3:8b` fits entirely in VRAM. `qwen3:14b` does not: 38% of it runs on the CPU, which makes it
   about **10× slower** at generating tokens (7.2 vs 72 tok/s) and 8× slower end to end on a listing-sized task.
2. Both models returned valid JSON with the requested keys on every run.
3. Speed alone favours `qwen3:8b` as the default, as the project already assumed. Whether `qwen3:14b` is ever
   worth its cost depends on output quality, which this benchmark does not measure. That comes with the
   Milestone 03 quality benchmark.
4. Early quality signal (one sample each, not a benchmark): `qwen3:8b` wrote the tagline "NEW 2026 KIA SPORTAGE"
   for a used car, a claim the input never made. `qwen3:14b` wrote "RELIABLE AWD SPORTAGE". The Milestone 03
   validator should check for words like "NEW" that the input does not support.
5. Use `127.0.0.1`, not `localhost`, for `OLLAMA_BASE_URL` on Windows. `localhost` tries IPv6 first and added
   about 2 s to every request (2,066 ms vs 16 ms measured), which hid the real model latency in the first run.

## Vision models for screenshot extraction — 2026-11-17

`python -m benchmarks.vision_extract --models ...` on 6 dealer inventory-card screenshots: 4 synthetic
look-alikes (2 at iPhone width, 2 shrunk to ~365 px) and 2 real cards supplied by the owner (kept in
`data/samples/`, git-ignored). 12 fields scored per screenshot (72 in total). Prompt `extract-v1`,
`temperature 0`, images scaled to a 1280 px long edge, `num_ctx 8192`.

"Dangerous" = a wrong value marked confirmed, or a value confirmed where the card shows nothing. These are the
errors that could reach a listing unnoticed. Missed and uncertain values are shown to the owner as warnings.

| Model | In GPU memory | Cold load | Warm latency | Accuracy | Dangerous | Missed | Notes |
|---|---|---|---|---|---|---|---|
| **qwen2.5vl:7b** | 89% of 6.2 GB | 12.1 s | 10.9 s | **98.6%** | 1 | **0** | Both real cards fully correct. **Chosen.** |
| gemma3:4b | 100% of 3.0 GB | 8.2 s | 4.4 s | 93.1% | 1 | 3 | Fastest; misses the "Low Kilometres" badge |
| minicpm-v:8b | 100% of 5.0 GB | 7.3 s | 4.6 s | 87.5% | 2 | 7 | Merged trim into model ("Civic Sport") |
| qwen3-vl:8b | not loaded | | | | | | Returned empty output, then Ollama 0.40.16 timed out starting it. Not usable here |

**Findings**

1. Every model got year, make, model, kilometres, engine and drivetrain right on both real cards. Those are
   the fields the template prints.
2. The only "dangerous" error for the top two is body type "SuperCrew" (a cab style) for a truck. Body type
   is not printed in the template, so it cannot reach a listing.
3. qwen2.5vl:7b costs about 6 s more per ad than gemma3:4b, small against a ~40 s pipeline, and is the only
   model with no missed fields. `gemma3:4b` is the fallback if speed matters more (`VISION_MODEL` in
   `agents/automotive_sales/agent.py`).
4. The transcript cross-check (values must appear in the model's own transcript) caught invented features
   and badges in every model that produced them.
5. Only 2 real screenshots so far. Accuracy on real cards should be re-checked as more real samples are added.
# Car video change requests — 2026-11-19

`python -m benchmarks.video_change_requests`: qwen3:8b passed **12/12** synthetic requests;
median **396.5 ms**, max **687 ms**. Covers text, photo and look changes, line removal, combined
edits, and unsupported music/duration requests. The 8B model is sufficient for this benchmark.

A separate real synthetic render passed the HyperFrames layout check: check 8.3 s, render 21.5 s,
phone encoding 1.9 s. This is synthetic-photo timing, not a production-video size estimate.
