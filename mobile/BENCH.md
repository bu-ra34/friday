# FRIDAY phone brain: llama.cpp benchmark (2026-11-05)

> Example measurements from one test device. `brain.sh` detects your phone's big cores itself; numbers on other phones will differ. Run `sh brain.sh bench` to measure yours.

Phone: a mid-range Android 5G device (SM7435, Snapdragon 7s Gen 2: cpu0-3 A55 1.96 GHz, cpu4-7 A78 2.4 GHz, dotprod yes, i8mm no),
11 GB RAM, of which Android and apps hold 5-7 GB. Termux, no root. llama.cpp 2cbca38 built on the phone (armv8.2-a+dotprod+fp16).
Tools: `llama-bench -o jsonl` plus a sampler every 2 s (allowed CPUs, which CPUs the threads ran on, MemAvailable, swap,
process RssAnon/RssFile/VmSwap, max CPU temperature, big-core frequency cap). Raw data: `~/models/sweep/` on the phone.

The sweep was cut short. The user asked to skip the remaining grid (batch, fa/kv, poll, prio) and go straight to speculative
decoding. That phase was then stopped because the battery was unplugged and below 25 %. The real-world check (step 7) was not run.

## The main limit: heat

The big-core frequency cap (`scaling_max_freq`) drops within 30-60 s of full load: **2400 -> 2054 -> 1900 -> 1497 -> 1344 -> 1190 MHz**.
CPU sensors reached 93-95 °C. For the first ~45 min the phone was charging, with the battery at 36-40 °C. The cap came back only slowly
between runs (it moved between 1.9 and 2.4 GHz with the battery near 38 °C). Every number below is from a thermally throttled
phone, so the cap is listed with it (`cap` = mean big-core cap during the test). Earlier numbers measured on a cooler phone
(pp256 5.6 / tg32 3.3) are higher for the same reason.

## Memory

| model | RssAnon | RssFile | result |
|---|---|---|---|
| Q3_K_M (repack on) | ~1.9-2.1 GB (repacked Q4_K/Q5_K/Q6_K tensors) | 2.2-3.9 GB (mmap) | fits, process swap <= 0.5 GB |
| IQ4_NL (repack on, mmap) | 3.3-3.5 GB + **1.1-2.5 GB swapped** | ~0 after load (3.2 GB during load) | **does not fit**: MemAvailable fell to 0.9 GB, the run was killed as useless |
| Q3_K_M server + 0.6B Q8_0 draft, ctx 4096 | 3.6 GB | 3.9 GB | process swap up to 2.4-3.0 GB, MemAvailable down to 1.9 GB |

Android swaps cold anonymous pages early. Even the plain Q3_K_M server reached 0.5-1.65 GB VmSwap while MemAvailable was still 4.6 GB.
IQ4_NL makes an anonymous repacked copy of almost the whole model (~4.4 GB), which does not fit next to the apps.
`-lm none` (no mmap) was not tested for IQ4_NL (skipped with the rest of the grid). It cannot help in theory:
everything becomes anonymous memory, about 4.5 GB.

## Results: llama-bench, Q3_K_M, fa off, f16 KV, b 2048 / ub 512

| run | threads | mask | strict | test | t/s | ± | cap MHz | max CPU °C | min avail MB | allowed CPUs (samples) |
|---|---|---|---|---|---|---|---|---|---|---|
| p1 baseline | 4 | F0 | 1 | pp512 | **5.04** | 0.23 | 1933 | 95 | 3979 | 0-7 |
| p1 baseline | 4 | F0 | 1 | tg64 | **2.53** | 0.03 | 1473 | 70 | 4068 | 0-7 |
| p2 | 4 | F0 | 1 | tg64 | **2.99** | 0.19 | 1928 | 75 | 5314 | 0-7 |
| p2 | 4 | F0 | 0 | tg64 | 2.82 | 0.03 | 1539 | 76 | 5263 | 0-7 |
| p2 | 3 | F0 | 1 | tg64 | 2.27 | 0.00 | 1497 | 63 | 5214 | mostly 0-6 |
| p2 | 3 | F0 | 0 | tg64 | 2.26 | 0.01 | 1497 | 64 | 5176 | mostly 0-6 |
| p2 | 4 | F8 (cpu3-7) | 1 | tg64 | 2.43 | 0.17 | 1658 | 72 | 5534 | 0-7 |
| p2 | 4 | F8 | 0 | tg64 | 2.71 | 0.10 | 1440 | 68 | 5381 | 0-7 |
| p2 | 5 | F8 | 1 | tg64 | 2.45 | 0.00 | 1344 | 65 | 5313 | 0-7 |
| p2 | 5 | F8 | 0 | tg64 | 2.35 | 0.20 | 1344 | 69 | 5188 | 0-7 |
| p2 | 4 | FF | 0 | tg64 | 2.54 | 0.02 | 1391 | 69 | 4836 | 0-7 |
| p2 | 5 | FF | 0 | tg64 | 2.36 | 0.09 | 1316 | 66 | 4747 | 0-7 |
| p2 | 6 | FF | 0 | tg64 | 2.37 | 0.02 | 1190 | 67 | 4762 | 0-7 |
| p2 | 8 | FF | 0 | tg64 | 2.29 | 0.17 | 1190 | 70 | 4653 | 0-7 |
| IQ4_NL baseline | 4 | F0 | 1 | pp512/tg64 | killed | | 1344 | 67 | 922 | swap thrash |

Earlier sessions, same build: Q3_K_M t4/F0/strict pp256 5.6-5.7, tg32 3.3. With fa on, tg32 was 2.29. With no mask (t4 or t5), tg16 was 1.65.
Single big core: tg16 1.19. IQ4_NL pp256 8.7 (repacked dotprod kernels), with no usable tg because of swap.

Not measured (skipped by request): t8/FF strict, t3/E0, poll 0/50/100, prio, ubatch 64-512, fa on/off and q8_0 KV,
repack on/off, IQ4_NL with `--repack 0` or `-lm none`.

### Reading the grid
* **4 threads on the four A78s (`F0`) is the best layout.** With 3 threads, tg drops about 24 %. Adding A55 threads (masks F8 or FF,
  5-8 threads) never beat 4 big-core threads. The scheduler-placed FF t4 run reached 2.54, but at a lower cap.
* strict 1 against strict 0 (2.99 vs 2.82) cannot be separated from heat: strict 0 ran at a 20 % lower cap. Nothing beat t4/F0/strict 1
  in absolute terms, so it stays the default.
* Termux was in the `/foreground` cgroup, not `top-app`. The allowed CPU list changed every second (`0-7`, `0-4`, `0-6`,
  `0-3,7`, ...), but during the runs it was `0-7` about 95 % of the time. When a pinned big core is briefly not allowed,
  llama.cpp prints `failed to set affinity mask` and that thread runs on an A55. The 3-thread runs saw `0-6` most of the time.

## Speculative decoding (llama-server, FRIDAY's real system prompt)

Target Qwen3-8B-Q3_K_M, t4/F0/strict, fa off. Draft unsloth `Qwen3-0.6B-Q8_0.gguf` (639,447,744 bytes, sha256 e150ed54..., verified).
Draft flags: `--spec-type draft-simple -td 4 -tbd 4 -Cd F0 --cpu-strict-draft 1`. Same request each time, `cache_prompt: false`:
FRIDAY's chat system prompt (273 tokens, shorter than the planned ~512) plus a Turkish long-answer question
("İstanbul'un tarihini ... ayrıntılı anlatır mısın?"), max 128 tokens, seed 7. The phone was **unplugged** for the p6c runs.

| run | ctx | draft | temp | prompt t/s | gen tok | gen t/s | total s | draft acc | cap MHz | max CPU °C | VmSwap max |
|---|---|---|---|---|---|---|---|---|---|---|---|
| p6 base (charging) | 6144 | - | 0.0 | 4.32 | 99 | **2.72** | 99.2 | - | 1471 | 71 | 0.47 GB |
| p6 base (charging) | 6144 | - | 0.6 | 3.76 | 98 | 2.42 | 112.8 | - | | | |
| p6c base | 4096 | - | 0.0 | 3.55 | 99 | **2.24** | 120.7 | - | 1343 | 95 | 0.49 GB |
| p6c base | 4096 | - | 0.6 | 3.35 | 98 | 1.80 | 135.6 | - | | | |
| p6c draft-max 4 | 4096 | 0.6B Q8_0 | 0.0 | 4.63 | 99 | **1.17** | 142.9 | 54/176 = 31 % (mean len 2.23) | 1703 | 95 | 2.4 GB |
| p6c draft-max 4 | 4096 | 0.6B Q8_0 | 0.6 | 2.61 | 98 | **0.40** | 346.0 | 48/196 = 24 % (mean len 1.98) | | | |
| p6c draft-max 8 | 4096 | 0.6B Q8_0 | 0.0 | 2.71 | 128 | **0.36** | 455.8 | 72/432 = 17 % | 1572 | 94 | 3.0 GB |

With ctx 6144, the first draft-max 4 attempt pushed MemAvailable down to 1.9 GB.

**Speculative decoding makes this phone 2-6x slower.** The 0.6B draft guesses only 17-31 % of the 8B Q3_K_M's Turkish tokens.
Each verify batch costs nearly as much as several normal steps on this CPU. The draft and its KV need about 1 GB more RAM, and that
pushed 2.4-3 GB of the process into swap. It is therefore **not** enabled. brain.sh keeps it as a manual opt-in only
(`DRAFT=<path>`, `DRAFT_MAX`), and the downloaded draft file stays in `~/models` unused.

## Conclusions / settings in brain.sh

* Model: **Qwen3-8B-Q3_K_M** (IQ4_NL is faster at prompt processing but does not fit next to the phone's apps).
* `--threads 4 --threads-batch 4 --cpu-mask F0 --cpu-strict 1` (same for batch), `-b 512 -ub 512`, `-fa off`, f16 KV, ctx 6144, mmap on.
  This is unchanged from before, because nothing measured beat it.
* Typical speed now: pp 3.5-5 t/s, tg 2.2-3.0 t/s, depending on heat (cool phone: pp ~5.6, tg ~3.3).
* What helps most is not a flag but heat and RAM. Don't charge while using FRIDAY, take the case off and keep the phone in a cool place.
  Close heavy apps so the model isn't swapped. Keeping Termux on screen may keep all 8 CPUs allowed (Termux was `/foreground`,
  not `top-app`, here; this was not tested).
* Not done (stopped for the battery): ubatch/fa/kv/poll/prio/repack sweep and the end-to-end `e2e_check.py` timings.

## Qwen3-4B IQ4_NL (2026-11-05/06)

Model: unsloth `Qwen3-4B-IQ4_NL.gguf`, 2,381,344,032 bytes (2.22 GiB, 4.02 B params). Size and sha256
`51fa8380d1c9a7dd...3e1a562` match the HF API lfs oid. Same build (2cbca38). Same config as the 8B baseline:
`llama-bench -p 512 -n 64 -r 2 -t 4 -C 0xF0 -fa off` (b 2048 / ub 512, f16 KV), with `--cpu-strict` set to 1 and 0. Raw data is in `~/models/sweep/p7_4b_*`.
Before the first run, the 20-minute wait for the battery to cool below 37 °C timed out: on the charger, with the phone also
running a Wi-Fi hotspot, it stayed at 38-41 °C even at idle, and the big-core cap was already 1190 MHz at idle. A watchdog (kill if battery > 42 °C) was armed
and did not trigger. The phone was unplugged during the strict 0 run.

| model | strict | pp512 t/s | tg64 t/s | cap MHz (avg / min) | max CPU °C | battery at start | min avail MB | max VmSwap MB |
|---|---|---|---|---|---|---|---|---|
| **4B IQ4_NL** | 1 | **12.51** ± 0.24 | **5.40** ± 0.05 | 1048 / 960 | 92 | AC charging, 19 %, 41.0 °C | 2358 | 1182 (first ~75 s only) |
| **4B IQ4_NL** | 0 | **20.05** ± 2.81 | **5.30** ± 0.12 | 1751 / 1497 | 92 | (ended unplugged, 17 %, 37.9 °C) | 3653 | 303 |
| 8B Q3_K_M (p1, above) | 1 | 5.04 ± 0.23 | 2.53 ± 0.03 | pp 1933 / tg 1473 (avg) | 95 | see "heat" above | 3979 | |
| 8B Q3_K_M (p2, above) | 1 | | 2.99 ± 0.19 | 1928 (avg) | 75 | see "heat" above | 5314 | |

* **4B is clearly faster.** Generation is 1.8-2.1x faster (5.3-5.4 vs 2.5-3.0 t/s). Prompt processing is 2.5x faster at half the clock
  (12.5 t/s at 0.96 GHz vs 5.0 at 1.93 GHz) and 4x faster at 1.75 GHz (20 t/s).
* For 4B, tg hardly depends on the cap: 5.40 t/s at 0.96-1.19 GHz and 5.30 t/s at 1.5-1.9 GHz. That fits a memory-bandwidth limit
  (5.4 t/s x 2.2 GiB ≈ 12 GiB/s). So heat throttling hurts 4B's prompt processing, not its generation.
* strict 1 vs 0: the pp gap is heat (1.05 vs 1.75 GHz cap). Per GHz they are about equal (13.0 vs 11.5 t/s/GHz), and tg is equal,
  so strict 1 stays.
* The strict 1 run printed `failed to set affinity mask` 3 times. During its first ~75 s, while the repacked copy was being built and
  0.9-1.15 GB of the process was in swap, threads were seen on cpu0-3. After that, all 4 threads ran on cpu4-7 with VmSwap ~40 MB.
* **Memory: it fits.** RssAnon is 2.31-2.48 GB (the IQ4_NL weights repacked for dotprod). The mmap file pages fall from 2.28 GB to ~0.26 GB
  once repacking is done. Compare 8B IQ4_NL: 3.3-3.5 GB anonymous memory plus 1.1-2.5 GB swapped, with only 0.9 GB available.

**Real-world check (`e2e_check.py` through brain.sh): not run yet.** At the next attempt (01:18), the battery was at 6 % on a USB
charger. On this phone a negative `current` means current flowing into the battery. It read -534 mA at idle and -142 to -192 mA with one busy core.
With llama on 4 big cores the phone would discharge, and a 10-15 minute run at 6 % could shut it down.
The script is ready: `~/models/sweep/p7_e2e.sh`. It starts brain.sh with the 4B, runs one `e2e_check.py` per message
(cold and warm "pil kaç", greeting, the blocked alarm, "bana kendimle ilgili ne biliyorsun", the Istanbul population question), records
battery, temperature, cap and free RAM per message, then stops the server. `set_alarm` and `web_search` are blocked by
`e2e_check.py`; only battery, notify and remember run, against `e2e_test.db`.
**brain.sh is unchanged** (the default is still 8B Q3_K_M) until the 4B's Turkish replies and tool use have been checked.
Estimate, not measured: with 2.5-4x faster prompt processing, the first uncached message should take well under a minute instead of 2-3 min.
