# Restricted Content Saver Engine

High-performance asynchronous Telegram content pipeline engineered with Pyrogram v2, in-memory RAM streaming, zero-byte cloud caching, and Supabase PostgreSQL persistence.

---

## Technical Highlights

- **RAM-Only In-Memory Streaming**: Media under 75MB streams directly through memory buffers (`io.BytesIO`), bypassing disk write overhead entirely.
- **Zero-Byte Cloud Caching**: Resolved media is mirrored to a dedicated cloud storage channel; repeat link requests trigger instant server-side copying with zero server bandwidth or local storage consumption.
- **Hydra Downloader Sharding**: Media over 75MB leverages parallel multi-connection chunked streaming for accelerated transfers.
- **Multi-Session Swarm Pool**: Distributes retrieval operations across active donor user sessions to mitigate rate limits and prevent `FloodWait` locks.
- **Zero-Trace Auto-Destruct**: Delivered user media automatically purges after a configurable 300-second window.
- **Tiered Quota & Access Enforcement**: PostgreSQL-backed atomic daily bandwidth tracking and licensing tier restrictions (`free` vs `gold`).
- **Render Keep-Alive Endpoint**: Built-in lightweight Flask health daemon enabling 24/7 web service execution on container platforms.

---

## Architectural Data Flow

```
[ Telegram Post Link ]
          │
          ▼
   AccessEngine Check ──(Exceeds Quota)──► Reject with Alert
          │ (Authorized)
          ▼
   Link Cache Probe ───(Cache Hit)──────► Server-Side 0-Byte Copy ──► Delivered
          │ (Cache Miss)
          ▼
   Swarm Session Pool ──► Fetch Stream
          │
     Size <= 75MB ?
     ├── Yes ──► In-Memory BytesIO Buffer
     └── No  ──► Chunked Hydra Disk Pipeline
          │
          ▼
   FFmpeg Metadata Probe (Thumbnail & Duration Extraction)
          │
          ▼
   Delivery & Mirroring to Cloud Cache Channel
          │
          ▼
   Zero-Trace Scheduler (Purge message after 300s)
```

---

## Repository Structure

```
├── bot.py               # Main event loop and message dispatch handlers
├── access_engine.py     # Tier management, permissions, and quota tracking
├── media_pipeline.py    # RAM buffer streaming and cloud cache coordination
├── memory_injector.py   # Hydra downloader and MTProto session patcher
├── swarm_pool.py        # Donated account rotation and FloodWait mitigation
├── web_server.py        # Health probe daemon for container environments
├── database.py          # Supabase PostgreSQL connection pooler and queries
├── helpers.py           # FFmpeg extractors and media cleanup utilities
├── render.yaml          # Render Infrastructure-as-Code Blueprint
├── Procfile             # Process type definition for container runtimes
└── tests/               # Comprehensive pytest test suite
```

---

## Environment Configuration

Configure the following parameters in your deployment environment or local `.env`:

| Key | Description | Type |
|---|---|---|
| `API_ID` | Telegram API identifier from my.telegram.org | Integer |
| `API_HASH` | Telegram API hash token from my.telegram.org | String |
| `BOT_TOKEN` | Bot credentials issued by @BotFather | String |
| `SESSION_STRING` | Primary Pyrogram v2 user session string | String |
| `SUPABASE_DB_URL` | PostgreSQL connection pooler URI | Connection String |
| `LOG_CHANNEL` | Channel ID for zero-byte cloud caching | Integer (`-100...`) |
| `LINK_LOG_CHANNEL` | Channel ID for audit metadata logging | Integer (`-100...`) |
| `OWNER_IDS` | Telegram User IDs granted administrative control | Comma-delimited IDs |
| `PORT` | Health probe server port (default: `8080`) | Integer |

---

## Deployment Instructions

### Option 1: Render (Automated Blueprint)

This repository includes a native `render.yaml` specification:

1. Fork this repository to your GitHub account.
2. In the Render Dashboard, click **New +** and select **Blueprint**.
3. Connect your repository. Render will automatically configure the Python environment, dependencies, and health check port.
4. Input your environment variables when prompted and deploy.

### Option 2: Dedicated Server / Linux VPS

```bash
# 1. Clone the repository
git clone https://github.com/suriya-z/save-restricted.git
cd save-restricted

# 2. Set up virtual environment and install dependencies
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# 3. Create .env file with your credentials
cp .env.example .env

# 4. Verify test suite
pytest tests/ -v

# 5. Execute bot process
python3 bot.py
```

---

## Command Reference

### Administrative Operations
- `/cmds` — Display administrative control panel
- `/stats` — Query runtime engine metrics, memory, and database status
- `/broadcast <duration> <text>` — Transmit timed announcement with auto-unpin
- `/ban <user_id>` / `/unban <user_id>` — Modify access permissions
- `/genkey <tier>` — Generate cryptographic license keys
- `/donate_account` — Attach supplementary session to Swarm Pool

### General User Operations
- `/start` — Initialize bot interaction and view quota status
- `/myplan` — Inspect daily bandwidth consumption and plan limits
- `/redeem <key>` — Activate subscription tier key
- `/login` / `/logout` — Manage personal MTProto session strings
- `/mysaved` — View personal saved download index
- `/album <link>` — Download grouped media albums (Gold Tier)
- `/dump <link>` — Batch-retrieve channel post ranges (Gold Tier)

---

## Verification & Testing

Execute the test suite to validate database pooling, quota reset boundaries, and media pipeline sharding:

```bash
pytest tests/ -v
```
