# YouTube Channel Monitor & AI Summarizer — Requirements Document

## 1. Purpose

Build a Python automation that:
1. Polls a configured list of YouTube channels on a schedule for new public uploads.
2. Fetches each new video's transcript.
3. Summarizes the transcript using the DeepSeek V4-Pro API (in-depth, per-topic breakdown with conclusions).
4. Sends a notification with the summary via ntfy.

The project must run identically via Docker on: a Windows machine, a Raspberry Pi (ARM), and a generic cloud VM. Only one instance runs at a time (no multi-instance coordination needed).

---

## 2. Tech Stack (fixed — do not substitute)

- **Language:** Python 3.11+
- **Scheduling:** APScheduler (in-process scheduler, interval configurable via config file) — do not rely on OS cron/Task Scheduler
- **Detection:** YouTube Data API v3 only (no RSS)
- **Transcripts (primary):** `youtube-transcript-api`
- **Transcripts (fallback):** `yt-dlp` (audio-only extraction) + `ffmpeg` (compression/chunking) + Groq API (`whisper-large-v3`, free tier)
- **Summarization:** DeepSeek V4-Pro API (OpenAI-compatible chat completions endpoint)
- **Notifications:** ntfy.sh (public instance) via plain HTTP POST
- **Database:** SQLite (single file, via `sqlite3` stdlib or `sqlalchemy`)
- **Config:** YAML file (`config.yaml`) + `.env` for secrets
- **HTTP retries:** `tenacity` for retry/backoff on all external API calls
- **CLI:** `click`
- **Containerization:** Docker + Docker Compose, multi-arch (amd64 + arm64)
- **Logging:** stdlib `logging`, to console + rotating file

Do not introduce additional frameworks (no Celery, no Redis, no web server/UI) — this is a single long-running background process plus a CLI wrapper.

---

## 3. Architecture / File Structure

Generate exactly this module layout:

```
project/
├── main.py                  # Entrypoint: starts scheduler loop OR handles CLI commands
├── cli.py                   # click commands: add-channel, remove-channel, list-channels, run-once, dry-run
├── config.py                # Loads + validates config.yaml and .env; fails fast with clear errors on startup
├── db.py                    # SQLite schema, connection, CRUD functions
├── scheduler.py             # APScheduler setup, reads interval from config
├── youtube_detector.py      # Data API v3 calls: channels.list (uploads playlist ID), playlistItems.list, videos.list
├── transcript.py            # youtube-transcript-api wrapper + orchestrates fallback to whisper_fallback.py
├── whisper_fallback.py      # yt-dlp audio extraction, ffmpeg downmix/compress/chunk, Groq Whisper calls, temp file cleanup
├── summarizer.py            # Builds prompt from prompts/summary_prompt.txt, calls DeepSeek API
├── notifier.py              # Builds and sends ntfy notification
├── prompts/
│   └── summary_prompt.txt   # Editable prompt template (see Section 7)
├── logging_config.py
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
├── config.example.yaml
├── .env.example
├── tests/
│   ├── test_config.py
│   ├── test_db.py
│   └── test_summarizer_prompt.py
└── README.md                 # Setup + usage instructions for Windows, RPi, and cloud
```

Keep `main.py` thin — it should only wire modules together. All logic must be in dedicated, independently testable modules/functions.

---

## 4. Detection Logic (quota-efficient)

- On first sight of a channel, call `channels.list` **once** to resolve its `uploads` playlist ID, and cache this ID in the `channels` table (never re-fetch it).
- Every scheduled check, call `playlistItems.list` (1 quota unit) on the cached uploads playlist ID per channel — **never use `search.list`** (100 units), which would blow the daily quota.
- Compare returned video IDs against the `videos` table to find new ones.
- For each new video ID, call `videos.list` (1 unit) once to get full metadata: title, published date, duration, live-broadcast status.
- **Skip videos still live or in "upcoming premiere" state** — only process once `liveBroadcastContent == "none"` (i.e., the stream/premiere has ended and it's a normal VOD).
- Include YouTube Shorts like any other video — no special-casing.
- Quota budget assumption (documented in README): with `playlistItems.list` at 1 unit/call, 10 channels checked every 15 minutes ≈ 960 units/day, well within the 10,000/day free quota.

---

## 5. Transcript Logic (efficiency-first)

**Primary path — captions, no download:**
- Call `youtube-transcript-api` for the video's original-language track only (do not request auto-translated variants).
- If this succeeds, use it directly. Skip Whisper entirely for this video.

**Fallback path — only if no captions exist:**
1. Use `yt-dlp -f bestaudio` to download **audio only** (never video+audio) to a temp directory.
2. Use `ffmpeg` to convert to 16kHz mono, low-bitrate opus (e.g. 32kbps) — Whisper resamples to 16kHz mono internally regardless of input, so this loses no accuracy while minimizing file size.
3. If the resulting file is projected to exceed Groq's 25MB free-tier limit, split into sequential ~20-minute chunks via `ffmpeg` before uploading; transcribe each chunk separately and concatenate results in order.
4. Send audio (or each chunk) to Groq's Whisper API (`whisper-large-v3`).
5. **Immediately delete** all temp audio files/chunks after transcription completes or fails — do not leave temp files on disk (important for Raspberry Pi storage).
6. Wrap all `yt-dlp`, `youtube-transcript-api`, and Groq calls with retry-with-backoff (`tenacity`) — add a small delay between consecutive calls to avoid triggering rate-limiting on unofficial endpoints.

Record which path was used (`caption` or `whisper`) per video in the database.

---

## 6. Summarization

- Call the DeepSeek V4-Pro API (OpenAI-compatible endpoint) with the full transcript in a single call — do not chunk the transcript; DeepSeek V4-Pro supports up to 1M tokens of context, which comfortably covers full video transcripts.
- The prompt template lives in `prompts/summary_prompt.txt` as an editable file, not hardcoded in Python — it must be trivial to tweak wording without touching code.
- Required structure of every summary:
  1. **Main topics covered** (list)
  2. **In-depth findings per topic** (a few sentences to a paragraph each)
  3. **Conclusions** (the video's overall takeaways)
- Store the raw summary text in the database against the video record (also serves as a cache — never re-summarize a video that already has a stored summary, even across dry-runs).

---

## 7. Notifications

- One ntfy notification per new video (not batched).
- Send via plain HTTP POST to the public `ntfy.sh` server, topic name read from config.
- Notification should include: channel name + video title as the title, the structured summary as the body, and a click-action URL linking to the video (`https://youtube.com/watch?v=<id>`).
- Notification sending must also go through retry/backoff.

---

## 8. Database Schema (SQLite)

```sql
CREATE TABLE channels (
    channel_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    uploads_playlist_id TEXT NOT NULL,
    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE videos (
    video_id TEXT PRIMARY KEY,
    channel_id TEXT NOT NULL REFERENCES channels(channel_id),
    title TEXT,
    published_at TIMESTAMP,
    detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    processed_at TIMESTAMP,
    transcript_source TEXT,      -- 'caption' | 'whisper' | NULL
    summary_text TEXT,
    status TEXT NOT NULL,        -- 'pending' | 'summarized' | 'notified' | 'failed' | 'skipped_live'
    error_message TEXT
);
```

The `channels` table is the source of truth for the cached `uploads_playlist_id`; `config.yaml`'s channel list is reconciled into this table on startup (added channels get a row created + playlist ID resolved; removed channels are left in place for history, not deleted).

---

## 9. Dry-Run Mode

- Triggered via CLI: `python main.py dry-run` (or `docker compose run app dry-run`).
- Must run the **entire real pipeline end-to-end**: detection → transcript fetch → summarization → actual ntfy notification sent.
- The only difference from a normal run: **do not write status/processed_at updates to the database.** Videos processed during a dry-run remain "new" and will be picked up again on the next real (or dry) run.
- Also add a plain `run-once` CLI command that does a single real (non-dry) check-and-process cycle immediately, for manual testing, without needing the DB skip.

---

## 10. Configuration

`config.yaml` (checked into repo as `config.example.yaml` with placeholder values):

```yaml
check_interval_minutes: 15

channels:
  - id: "UCxxxxxxxxxxxxxxxxxxxxxx"
    name: "Example Channel"

notification:
  ntfy_server: "https://ntfy.sh"
  ntfy_topic: "your-unique-topic-name"

summarization:
  model: "deepseek-v4-pro"
  prompt_file: "prompts/summary_prompt.txt"

whisper:
  provider: "groq"
  model: "whisper-large-v3"
  max_upload_mb: 24
  chunk_duration_minutes: 20

logging:
  level: "INFO"
  file: "logs/app.log"
```

`.env` (checked in as `.env.example`):

```
YOUTUBE_API_KEY=
DEEPSEEK_API_KEY=
GROQ_API_KEY=
```

- `config.py` must validate on startup that all required fields and secrets are present, and exit with a clear, specific error message (naming exactly what's missing) if not — never fail with a raw stack trace on a missing key.

---

## 11. CLI Commands

```
main.py add-channel <channel_id_or_url> [--name "Display Name"]
main.py remove-channel <channel_id>
main.py list-channels
main.py run-once
main.py dry-run
main.py serve            # starts the scheduler loop (default when no command given)
```

`add-channel`/`remove-channel` edit `config.yaml` directly (and reconcile the `channels` table on next startup) — no separate channel-management datastore.

---

## 12. Error Handling & Logging Standards

- No bare `except:` — catch specific exceptions.
- Every external API call (YouTube, DeepSeek, Groq, ntfy) wrapped in `tenacity` retry with exponential backoff (e.g. 3 attempts, 2s/4s/8s).
- A failure processing one video (transcript failure, summarization failure, etc.) must **not** crash the whole run — log the error, mark that video's `status = 'failed'` with `error_message`, and continue to the next video/channel.
- Structured log lines: timestamp, level, module, message. Log to both console (for `docker compose logs`) and a rotating file under `logs/`.
- On startup, log the resolved config (with secrets redacted) so it's easy to confirm what's active.

---

## 13. Deployment

- **Dockerfile:** Python slim base image, install `ffmpeg` via apt (required for the Whisper fallback path), install Python deps from `requirements.txt`, copy source, set entrypoint to `main.py serve`.
- **Multi-arch:** Dockerfile/build must work under `docker buildx build --platform linux/amd64,linux/arm64` so the same image runs on Windows (Docker Desktop), Raspberry Pi (arm64), and any cloud VM (amd64).
- **docker-compose.yml:** mount three volumes:
  - `./config.yaml:/app/config.yaml`
  - `./data/app.db:/app/data/app.db` (SQLite file — persists across container rebuilds)
  - `./logs:/app/logs`
  - Load secrets from `.env` via `env_file`.
- **README.md must include:**
  - How to obtain a YouTube Data API v3 key, a DeepSeek API key, and a Groq API key.
  - How to set up an ntfy topic and subscribe to it on a phone.
  - Exact `docker compose up -d` instructions for Windows, Raspberry Pi, and a generic cloud VM.
  - How to move the running instance to a different machine later (copy `config.yaml` + `data/app.db`).
  - How to run `dry-run` and `run-once` for testing.

---

## 14. Testing

Include a `tests/` folder with at minimum:
- `test_config.py` — validates config loading fails clearly on missing required fields/secrets.
- `test_db.py` — validates schema creation and basic CRUD (insert channel, insert video, mark processed).
- `test_summarizer_prompt.py` — validates the prompt template loads and substitutes the transcript correctly (mock the DeepSeek API call, don't hit the real API in tests).

Use `pytest`. Mock all external HTTP calls in tests — no test should make a real network call.

---

## 15. Explicit Non-Goals (do not build these)

- No web UI / dashboard.
- No multi-instance coordination, leader election, or shared/remote database.
- No membership/private/member-only video support — public videos only.
- No RSS-based detection.
- No local self-hosted transcription model — Whisper only via Groq's API.
- No self-hosted ntfy server — public ntfy.sh only.

---

## 16. Code Style Standards

- PEP 8 compliant.
- Type hints on all function signatures.
- Docstrings on all public functions/classes (purpose, args, returns).
- No hardcoded secrets or file paths — everything via config/env.
- Prefer small, single-purpose functions over large monolithic ones, so each piece is independently testable.
