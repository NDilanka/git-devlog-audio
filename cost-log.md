# Cost Log: git-devlog-audio live run (2026-11-28)

**GMI-hosted models only, not the whole market.** This log does not compare GMI Cloud against any other provider.

Two billing bases appear here. Stage 1 is token-priced. Stage 2 is priced per character. They are itemized separately and never combined into a single rate. Cash balance (`balance_usd`) and promotion credit (`promotion_credit_usd`) are separate pools, and this log never sums them.

All amounts are GMI list prices in USD. Micro-USD values are the client's own calculation (1 micro-USD = $0.000001). They are not invoices.

## 0. Preflight list-cost estimate (before the live run)

`python devlog.py --dry-run` wrote `outputs/dry_run_plan.json` at 15:13:36Z, before the live run's bundle was written at 15:15:43Z. It records a preflight list-cost estimate at the 1,050-character cap, against the $0.15 spend cap.

| Item | Basis | USD |
|---|---|---:|
| Stage 1 script | 988 estimated prompt tokens (3 chars/token heuristic) plus 4,096 max completion tokens | $0.006328 (6,328 micro-USD) |
| Stage 2 audio | 1,050 characters x 60 micro-USD | $0.063000 (63,000 micro-USD) |
| **Preflight total** | | **$0.069328 (69,328 micro-USD)** |

This is an estimate, not a guaranteed upper bound. The prompt-token count comes from a heuristic. The actual Stage 1 prompt was 1,001 tokens, and the live run cost $0.052369.

## 1. Stage 1: script (token-priced LLM)

Model `Qwen/Qwen3.6-35B-A3B`. Rates from `pricing_snapshot.json` (captured 2026-11-28): prompt `$0.000000248` per token, completion `$0.000001485` per token.

| Item | Value |
|---|---|
| Request ID | `chatcmpl-f719979f-b9a7-94cd-b35e-9d5212840f09` |
| Status | `success` |
| Elapsed | 29.654 s |
| Prompt tokens | 1,001 x $0.000000248 = $0.000248248 (the preflight heuristic estimated 988) |
| Completion tokens | 3,664 x $0.000001485 = $0.005441040 |
| Total tokens | 4,665 |
| Client-computed list cost | $0.005689288, recorded as 5,689 micro-USD ($0.005689) |

Server-side cross-check: `get_account_summary(days=1)` LLM telemetry reported 1 request, 4,665 tokens, and $0.005689 (5,689 micro-USD). This matches the client figure exactly at micro-USD resolution.

## 2. Stage 2: narrated audio (per character)

Model `minimax-tts-speech-2.8-turbo`. Rate: $0.060 per 1,000 characters, which is 60 micro-USD per character (`pricing_snapshot.json`; `fact_gate.py` line 18).

| Item | Value |
|---|---|
| Request ID | `bcaaaa19-2562-4007-9ea5-5a617fddb32c` |
| Status | `success`, confirmed with `list_generations` |
| Elapsed | 59.862 s (submit, poll, and MP3 download) |
| Narration characters | 778 |
| List cost | 778 x 60 = 46,680 micro-USD ($0.046680) |
| Requested | voice `English_Steadymentor`, speed 1.0, mp3, 44,100 Hz, 128,000 bps, 2 channels |
| Delivered | 32,000 Hz, 128 kbps, joint stereo (2 channels), 1,627 MPEG frames (1 leading Info frame + 1,626 audio frames) |

## 3. Audio and fact gate verification ledger

Checked against `outputs/devlog.mp3` on disk and `outputs/devlog_bundle.json`:

| Check | Result |
|---|---|
| File size | 938,292 bytes (matches bundle) |
| SHA-256 | `a15e2221915f04ad2e976405c699855c8211b1d9c8b5bda9c241652708a62ef6` (matches bundle) |
| Duration from frames (`audio_audit.py`) | 58.572 s = 1,627 frames x 1,152 samples / 32,000 Hz (matches bundle). Includes the leading Info frame. |
| Duration decoded (ffprobe) | 58.484719 s (format and stream duration) |
| Gap between the two | 0.08728125 s = 0.036 s leading Info frame + 0.05128125 s decoder trim. The trim is 1,105 leading and 536 trailing samples at 32 kHz (ffprobe skip-sample side data). |
| Waveform | 96 PCM RMS bars (`pcm_rms`) |
| Chapters | 6, contiguous, last chapter ends at 58.57 s. Start and end times are proportional estimates from spoken length, not speech alignment. |

Fact gate: 9 of 9 checks passed before Stage 2 ran. Checks: `required_fields`, `chapter_count` (6), `chapter_fields`, `commit_grounding` (6 distinct commits), `file_grounding` (15 distinct files), `narration_length` (778 characters, allowed 250 to 1,050), `spoken_hygiene`, `coverage` (6 of 6 commits), and `tts_cost` (46,680 micro-USD). The gate verifies the structured `commit_refs` and `cited_files` lists against the extracted git digest, plus spoken-prose hygiene, length, and TTS cost. It does not parse free-form prose or check per-commit file ownership.

## 4. Account pool note

| Pool | Before the session | After the live run | Change |
|---|---|---|---|
| Promotion credit (`promotion_credit_usd`) | $3.61 | $3.55 | $0.06 (cent-rounded, so the true change is between $0.05 and $0.07) |

- Cash balance (`balance_usd`) is recorded as `$0.00`, the only cash value recorded for this window.
- Cash and promotion credit are separate pools. They are never summed.
- Account credit can settle on a different schedule from itemized list prices, so the change above is not a per-call reconciliation.
- Rounded cent-level credit changes cannot reconcile individual sub-cent charges, such as the $0.005689 Stage 1 charge. The total is only checked loosely.
- The itemized list total of $0.052369 falls inside the rounded change range. That is a consistency check, not a reconciliation.
- Unrelated spend, excluded from every total in this log: earlier in the session, a separate prototype in the same GMI account was paused. Its two image-generation calls had list prices totaling $0.062125. Two more calls from that prototype failed with `ResourceInsufficient`. The sources for this log do not confirm whether the image settlement falls inside the $3.61 to $3.55 window.

## 5. Totals

| Stage | Basis | Micro-USD | USD |
|---|---|---:|---:|
| 1. Script | token-priced | 5,689 | $0.005689 |
| 2. Audio | per character | 46,680 | $0.046680 |
| **Total** | list price | **52,369** | **$0.052369** |

- Paid model requests: 2 (one Stage 1 chat completion and one Stage 2 speech submission). Stage 2 also polls status over HTTP and downloads the MP3.
- No automatic retries on paid POST submissions. Polling GET requests tolerate up to 3 consecutive transient errors. Retries observed in this run: 0.
- Elapsed: the stage timers sum to 89.516 s. The recorded pipeline time is 89.909 s, measured through the audio audit before the bundle and manifest were written. The bundle does not itemize the 0.393 s difference.

## 6. Offline checks

| Check | Network | Cost |
|---|---|---:|
| `python -m pytest -q` | no external API calls (the serve.py tests make local loopback HTTP requests) | $0.00 |
| `python devlog.py --dry-run` | none (zero network calls by its help text); writes the preflight list-cost estimate | $0.00 |

The offline suite collects 149 tests and reported 149 passed.
