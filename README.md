# git-devlog-audio

![git-devlog-audio summary card](devlog-card.png)

Turn a set of git commits into a short narrated audio update. The output is an MP3 with six timestamped chapters in the studio, plus a small local studio page that plays it and shows each chapter next to its commit.

The pipeline makes two paid model calls with a deterministic fact check between them. The fact check runs before any speech is generated, so a script that fails it never reaches the speech step. Stage 2 also polls its request status over HTTP and downloads the MP3.

## How it works

```
git log
  -> Stage 1: Qwen/Qwen3.6-35B-A3B writes a script split into chapters  (GMI chat completions)
  -> Pre-TTS Fact Gate: 9 deterministic checks, no model involved
  -> Stage 2: minimax-tts-speech-2.8-turbo narrates the script          (GMI request queue)
  -> Audio audit: pure-Python MPEG Layer III frame parser + PCM waveform
  -> Audio Studio: studio/index.html, served by serve.py with HTTP Range support
```

Chapter times are estimates. `assign_chapter_timings` in `fact_gate.py` splits the audio duration across the chapters in proportion to each chapter's spoken character count. The boundaries are not forced alignment to the speech, and the fact gate does not validate chapter timing. The MP3 has no ID3 chapter frames. The chapter list lives in `outputs/devlog_bundle.json`.

| File | Role |
|---|---|
| `git_extract.py` | Reads commits and per-file stats from `git log` into `git_digest.json`. Only commit metadata (subjects, bodies, authors, dates, file stats, repo name, branch) is extracted; file contents never leave the machine. Sensitive paths are dropped and counted in `redaction_summary`. |
| `gmi_clients.py` | Standard-library clients for GMI chat completions and the GMI request queue used for MiniMax speech. Reads `GMI_API_KEY`. |
| `fact_gate.py` | Pre-TTS checks. Verifies the structured `commit_refs` and `cited_files` lists against the extracted git digest, plus spoken-prose hygiene, narration length, and TTS list cost. Also provides `assign_chapter_timings`, which sets proportional studio timestamps for each chapter. |
| `audio_audit.py` | Reads MP3 frames for duration, sample rate, bitrate, channels, and SHA-256. Builds a 96-bar waveform with ffmpeg when ffmpeg is on PATH, and a 64-bar frame-size fallback when it is not. |
| `devlog.py` | Command-line entry point. Runs the stages, enforces the spend cap, and writes the outputs. |
| `serve.py` | Local HTTP server with Range support for the studio and the audio file. |
| `studio/` | Static web app that plays the MP3 and links each chapter to its commit. |
| `pricing_snapshot.json` | GMI list prices used for estimates. Captured 2026-11-28, GMI-hosted models only. |
| `test_devlog.py` | Offline test suite. |

Outputs go to `outputs/`: `git_digest.json`, `devlog.mp3`, `devlog_bundle.json` (the studio bundle), and `manifest.json`. A dry run also writes `dry_run_plan.json`.

## Privacy: what leaves the machine

A live run sends the model only commit metadata: short hashes, dates, categories, subjects, author names/emails, per-file paths with insertion/deletion counts, repo name, and branch. File contents are never read into a prompt. Commit metadata is untrusted repository content, so `devlog.build_messages` fences it inside `<untrusted_git_metadata>` delimiters and instructs the model to treat it as data, never as instructions.

## Quickstart

You need Python 3 and Git. The runtime uses no third-party Python packages. `ffmpeg` is optional. When it is on PATH, the waveform uses 96 PCM RMS bars. Without it, a 64-bar frame-size fallback is used. `pytest` is test-only (see `requirements.txt`). Run these from the repo root.

```bash
# 1. Offline tests. No external API calls. The serve.py tests use local loopback HTTP.
python -m pytest -q

# 2. Preflight estimate only: writes git_digest.json and dry_run_plan.json. Zero network calls.
python devlog.py --repo . --dry-run

# 3. Live paid run. Needs GMI_API_KEY. Refuses before any network call if the preflight list-cost estimate exceeds the cap.
#    PowerShell: $env:GMI_API_KEY = "your-key"
#    bash:       export GMI_API_KEY="your-key"
python devlog.py --repo . --live --max-spend-usd 0.15

# 4. Re-run the fact gate and audio audit on existing outputs, then refresh outputs/devlog_bundle.json.
python devlog.py --audit-only

# 5. Serve the studio on 127.0.0.1:8010. Open http://127.0.0.1:8010/studio/
python devlog.py --serve
```

Options: `--limit` (commits to read, default 12), `--since` (optional git `--since` expression), `--voice` (default `English_Steadymentor`), `--speed` (default 1.0), `--max-chars` (default 1050), `--max-spend-usd` (default 0.15; a client-side estimate threshold checked before/between stages, not a provider-enforced hard cap — observed cost is reconciled afterward and warned about if it exceeds the threshold), and `--outputs-dir` (default `outputs`).

## Live run record (2026-11-28)

This is one live run on the repo's own first six commits. The numbers come from `outputs/devlog_bundle.json` and `outputs/manifest.json`.

- Commits narrated: `4ea26b2`, `b0bcd4b`, `915e2da`, `1743baf`, `06efd4b`, `198d83b`
- Repo totals for those commits: 15 unique files, 5,413 insertions, 0 deletions

### Live calls

| Stage | Model | Request ID | Status | Elapsed | Usage | List price |
|---|---|---|---|---:|---|---:|
| 1. Script | `Qwen/Qwen3.6-35B-A3B` | `chatcmpl-f719979f-b9a7-94cd-b35e-9d5212840f09` | success | 29.654 s | 1,001 prompt + 3,664 completion = 4,665 tokens | $0.005689 (5,689 micro-USD) |
| 2. Audio | `minimax-tts-speech-2.8-turbo` | `bcaaaa19-2562-4007-9ea5-5a617fddb32c` | success | 59.862 s (submit, poll, and download) | 778 characters | $0.046680 (46,680 micro-USD) |
| **Total** | GMI-hosted models only | | | 89.909 s (recorded pipeline time) | | **$0.052369 (52,369 micro-USD)** |

- Two paid model requests: one chat completion and one speech submission. Stage 2 also polls status over HTTP and downloads the MP3.
- No automatic retries on paid POST submissions. Polling GET requests tolerate up to 3 consecutive transient errors. This run needed no retries.
- The two stage timers sum to 89.516 s. The recorded pipeline time is 89.909 s, measured through the audio audit before the bundle and manifest were written. The bundle does not itemize the 0.393 s difference.
- Prices come from `pricing_snapshot.json` (captured 2026-11-28, GMI-hosted models only). This is not a price comparison with any other provider.

### Audio output

| Field | Value |
|---|---|
| File | `outputs/devlog.mp3` |
| Size | 938,292 bytes |
| SHA-256 | `a15e2221915f04ad2e976405c699855c8211b1d9c8b5bda9c241652708a62ef6` |
| Voice and speed | `English_Steadymentor`, 1.0 |
| Sample rate | 32,000 Hz (44,100 Hz was requested) |
| Bitrate | 128 kbps |
| Channels | 2, joint stereo |
| MPEG frames | 1,627 (one leading Info metadata frame plus 1,626 audio frames) |
| Duration | 58.572 s from the frame count, which includes the Info frame; 58.484719 s decoded playback (ffprobe) |
| Waveform | 96 PCM RMS bars (`pcm_rms`) |
| Chapters | 6, contiguous, last chapter ends at 58.57 s. Times are proportional estimates (see above). |

### Fact gate: 9 of 9 passed before Stage 2 ran

| Check | Result |
|---|---|
| `required_fields` | title, hook, chapters present |
| `chapter_count` | 6 chapters |
| `chapter_fields` | all chapter fields present and well-typed |
| `commit_grounding` | 6 distinct commits grounded |
| `file_grounding` | 15 distinct files grounded |
| `narration_length` | 778 characters, allowed range 250 to 1,050 |
| `spoken_hygiene` | no markdown, raw URLs, raw hashes, dashes, or hype words |
| `coverage` | 6 of 6 commits covered |
| `tts_cost` | 46,680 micro-USD for 778 characters |

## Engineering notes

- **Sample rate differed from the request.** Stage 2 asked for 44,100 Hz. MiniMax delivered 32,000 Hz stereo. The bundle records the rate the file actually contains.
- **Two duration numbers, both measured.** The frame count gives 58.572 s: 1,627 MPEG frames x 1,152 samples / 32,000 Hz. The first frame is an Info metadata frame (silent, 0.036 s), and `audio_audit.py` counts it. ffprobe decodes 1,626 audio packets and trims 1,105 leading and 536 trailing samples (0.05128125 s). Those two items explain the full 0.08728125 s gap: 58.572 - 0.036 - 0.05128125 = 58.48471875 s, which ffprobe reports as 58.484719 s of decoded playback. The bundle stores the frame-count duration (58.572 s). The card headline rounds the decoded length to 58.5 s.
- **The gate runs before speech spend.** `devlog.py` calls `verify_script` before Stage 2 (lines 331-346). A failing gate stops the run before the speech request. A spend-cap check also runs before the speech request, using the exact TTS list cost (lines 333-339).
- **The gate's scope is narrow.** It verifies the structured `commit_refs` and `cited_files` lists against the extracted git digest, plus spoken-prose hygiene, narration length, and TTS list cost, all before the speech call. It does not parse free-form prose sentences and does not check per-commit file ownership. Listen to the MP3 before you publish it.
- **Chapter timing is estimated.** `assign_chapter_timings` (`fact_gate.py`) splits the audio duration across chapters in proportion to each chapter's spoken character count, rounded to two decimals. The boundaries are not forced alignment to the speech, and the fact gate does not validate them.
- **Preflight estimate.** `--max-spend-usd` is a client-side estimate threshold, not a provider-enforced hard cap. The dry run recorded a preflight list-cost estimate of $0.069328 at the 1,050-character cap, under the $0.15 threshold (`outputs/dry_run_plan.json`). It is $0.006328 for Stage 1 (988 estimated prompt tokens from a 3 chars/token heuristic, plus 4,096 completion tokens at list price) and $0.063000 for Stage 2 (1,050 characters at 60 micro-USD each). The actual Stage 1 prompt was 1,001 tokens. The estimate is not a guaranteed upper bound, because the prompt-token count comes from a heuristic; current estimates use a more conservative 2 chars/token plus a safety margin. Observed API cost is reconciled against the threshold after each stage. The live run cost $0.052369.
- **No automatic retries on paid POST submissions.** `gmi_clients.py` sends the chat completion and the speech submission once each. Polling GET requests in `poll_tts_request` tolerate up to 3 consecutive transient errors (`MAX_CONSECUTIVE_POLL_ERRORS = 3`). Neither live call needed a retry.
- **Waveform source.** The waveform came from ffmpeg PCM in this run. Without ffmpeg on PATH, the audit uses a 64-bar frame-size envelope instead.
- **Card font.** `scripts/fonts/inter-var.woff2` is gitignored because it is SIL OFL and its license file is not shipped here. `scripts/render_card.py` uses it when present and falls back to the system UI font when absent. The headline shrinks if it would not fit on one line.
- **Single repo.** Only this repo's six commits were narrated live. Larger histories have not been run live.
- **Tests.** The offline suite (`python -m pytest -q`) collects 149 tests and reported 149 passed. It makes no external API calls. Its serve.py tests make local loopback HTTP requests.
- **Security hardening.** `serve.py` serves only an allowlist (studio assets and named output artifacts), rejects dotfiles/`.git`/traversal, validates the loopback `Host` header, and sends `X-Content-Type-Options` plus a restrictive CSP. Git parsing is NUL-safe (`git show` fields split on NUL, `diff-tree --numstat -z`) so separator bytes in messages or filenames cannot forge commits/files, with timeout/byte/count caps and a broadened sensitive-path denylist. TTS downloads require HTTPS, an allowlisted GMI/CDN host, an audio Content-Type, and a 50 MB streaming cap, landing via an atomic `.tmp` rename. `Authorization` is stripped on cross-origin redirects and HTTPS-to-HTTP downgrades fail closed. See `tests/` for regression coverage of each issue.
- **Dependencies.** Runtime is Python 3.10+ standard-library only (zero external runtime dependencies). `pytest==9.1.1` in `requirements.txt` is pinned and used exclusively for testing.

## License

See `LICENSE`.
