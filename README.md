# ChannelSentry — YouTube Channel Monitor & AI Summarizer

ChannelSentry polls your configured YouTube channels on a schedule, fetches transcripts for new uploads, generates structured AI summaries via DeepSeek V4-Pro, and sends notifications via ntfy.sh.

## Features

- **Quota-efficient detection** via YouTube Data API v3 (playlistItems.list, not search.list)
- **Transcripts** via `youtube-transcript-api` (captions) with automatic Whisper fallback via Groq API
- **AI summaries** via DeepSeek V4-Pro (1M context window)
- **Notifications** via ntfy.sh (HTTP POST)
- **SQLite database** for state persistence
- **CLI** for management and manual testing
- **Docker** deployment (multi-arch: amd64 + arm64)

---

## Prerequisites / API Keys

### 1. YouTube Data API v3 Key

1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project (or select an existing one)
3. Go to **APIs & Services > Library**
4. Search for "YouTube Data API v3" and enable it
5. Go to **APIs & Services > Credentials**
6. Click **Create Credentials > API Key**
7. Copy the key — this goes in `.env` as `YOUTUBE_API_KEY`

**Quota note:** The free tier provides **10,000 units/day**. With `playlistItems.list` at 1 unit/call, checking 10 channels every 15 minutes uses ~960 units/day, well within the limit.

### 2. DeepSeek API Key

1. Go to [platform.deepseek.com](https://platform.deepseek.com/)
2. Sign up / log in
3. Go to **API Keys** and create a new key
4. Copy the key — this goes in `.env` as `DEEPSEEK_API_KEY`

### 3. Groq API Key (for Whisper fallback)

1. Go to [console.groq.com](https://console.groq.com/)
2. Sign up / log in
3. Go to **API Keys** and create a new key
4. Copy the key — this goes in `.env` as `GROQ_API_KEY`

> Groq's Whisper endpoint has a **free tier** with rate limits. Audio files are capped at 25MB. ChannelSentry compresses and chunks audio automatically to stay within the limit.

### 4. ntfy.sh Topic

1. Install the **ntfy** app on your phone: [Android](https://play.google.com/store/apps/details?id=io.heckel.ntfy) / [iOS](https://apps.apple.com/us/app/ntfy/id1625396347)
2. Open the app and tap **+ (Add)** > **Subscribe**
3. Choose a **topic name** that's unique and hard to guess (e.g., `my-youtube-monitor-abc123`)
4. Tap **Subscribe**
5. This topic name goes in `config.yaml` as `notification.ntfy_topic`

> No account needed — ntfy.sh is a free public service. Anyone who knows your topic name can subscribe, so pick something long and random.

---

## Setup

### 1. Clone / download the project

```bash
git clone <your-repo-url>
cd ChannelSentry/project
```

### 2. Configure secrets

```bash
cp .env.example .env
```

Edit `.env` and fill in your API keys:

```
YOUTUBE_API_KEY=your_youtube_api_key_here
DEEPSEEK_API_KEY=your_deepseek_api_key_here
GROQ_API_KEY=your_groq_api_key_here
```

### 3. Configure channels and settings

```bash
cp config.example.yaml config.yaml
```

Edit `config.yaml`:

```yaml
check_interval_minutes: 15

channels:
  - id: "UCxxxxxxxxxxxxxxxxxxxxxx"    # YouTube channel ID
    name: "Example Channel"            # Display name

notification:
  ntfy_server: "https://ntfy.sh"
  ntfy_topic: "your-unique-topic-name" # From step 4 above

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

**Finding a channel ID:** Go to a YouTube channel page, right-click > **View Page Source**, and search for `"externalId":"UC`. The `UC...` value is the channel ID. You can also use `https://www.youtube.com/channel/UCxxxxx` URLs directly with the CLI.

---

## Running with Docker (Recommended)

Docker works identically on **Windows (Docker Desktop)**, **Raspberry Pi (ARM)**, and **cloud VMs (AMD64)**.

### Build and start

```bash
docker compose up -d
```

### View logs

```bash
docker compose logs -f
```

### Stop

```bash
docker compose down
```

### Run CLI commands

```bash
# Add a channel
docker compose run --rm app add-channel UCxxxxxxxxxxxxxxxxxxxxxx --name "Channel Name"

# Remove a channel
docker compose run --rm app remove-channel UCxxxxxxxxxxxxxxxxxxxxxx

# List channels
docker compose run --rm app list-channels

# Run a single check cycle (real run, DB updated)
docker compose run --rm app run-once

# Dry-run (full pipeline, no DB updates)
docker compose run --rm app dry-run
```

### Multi-architecture build

```bash
docker buildx build --platform linux/amd64,linux/arm64 -t channelsentry .
```

---

## Running Without Docker (Local Python)

### Prerequisites

- Python 3.11+
- `ffmpeg` installed and on PATH

### Setup

```bash
pip install -r requirements.txt
```

### Usage

```bash
# Start the scheduler
python main.py serve

# CLI commands
python main.py add-channel UCxxxxxxxxxxxxxxxxxxxxxx --name "Channel Name"
python main.py remove-channel UCxxxxxxxxxxxxxxxxxxxxxx
python main.py list-channels
python main.py run-once
python main.py dry-run
```

---

## Moving to a Different Machine

To migrate your instance to another machine:

1. Stop the running container on the old machine: `docker compose down`
2. Copy these files to the new machine:
   - `config.yaml` — your channel list and settings
   - `data/app.db` — the SQLite database (video history, summaries, channel cache)
3. Copy `.env` to the new machine (or recreate it with the same API keys)
4. Run `docker compose up -d` on the new machine

No other files are needed — the database holds all state.

---

## CLI Commands Reference

| Command | Description |
|---|---|
| `serve` (default) | Start the scheduler loop; runs continuously |
| `add-channel <id_or_url> [--name NAME]` | Add a YouTube channel to monitor |
| `remove-channel <channel_id>` | Remove a channel from monitoring |
| `list-channels` | List all monitored channels |
| `run-once` | Run a single real check cycle immediately (DB is updated) |
| `dry-run` | Run full pipeline end-to-end but skip DB writes (videos remain "new") |

---

## Architecture

```
config.yaml (channels, settings)     .env (API keys)
       │                                    │
       ▼                                    ▼
   config.py ─── validates and merges ──► config dict
                                              │
                                              ▼
   main.py (thin entrypoint)
       │
       ├── scheduler.py  (APScheduler, interval from config)
       │
       └── run_pipeline()
             │
             ├── youtube_detector.py  (Data API v3, playlistItems + videos.list)
             │
             ├── transcript.py        (youtube-transcript-api, orchestrates fallback)
             │       │
             │       └── whisper_fallback.py  (yt-dlp + ffmpeg + Groq Whisper)
             │
             ├── summarizer.py        (DeepSeek V4-Pro, prompt from prompts/summary_prompt.txt)
             │
             ├── notifier.py          (ntfy.sh HTTP POST)
             │
             └── db.py                (SQLite, channels + videos tables)
```

## Testing

```bash
pip install pytest pytest-mock
pytest tests/ -v
```

Tests mock all external API calls — no real network requests are made.

---

## Quota Budget

| Operation | API | Cost (units) |
|---|---|---|
| Check 1 channel for new videos | `playlistItems.list` | 1 |
| Get metadata for 1 new video | `videos.list` | 1 |
| 10 channels × every 15 min = 96 checks/day | — | 96 |
| ~10 new videos/day across all channels | — | ~10 |
| **Daily total (estimate)** | — | **~106** |
| **Free quota** | — | **10,000** |

---

## File Structure

```
project/
├── main.py                  # Entrypoint: scheduler loop or CLI commands
├── cli.py                   # click commands
├── config.py                # Config loading + validation
├── db.py                    # SQLite schema and CRUD
├── scheduler.py             # APScheduler setup
├── youtube_detector.py      # YouTube Data API v3
├── transcript.py            # Transcript orchestration (captions + Whisper fallback)
├── whisper_fallback.py      # yt-dlp + ffmpeg + Groq Whisper
├── summarizer.py            # DeepSeek summarization
├── notifier.py              # ntfy.sh notifications
├── logging_config.py        # Logging setup
├── prompts/
│   └── summary_prompt.txt   # Editable summary prompt template
├── requirements.txt
├── Dockerfile               # Multi-arch (amd64 + arm64)
├── docker-compose.yml
├── config.example.yaml
├── .env.example
├── tests/
│   ├── __init__.py
│   ├── test_config.py
│   ├── test_db.py
│   └── test_summarizer_prompt.py
└── README.md