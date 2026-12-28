import os
import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool
from contextlib import contextmanager

SUPABASE_DB_URL = os.environ.get("SUPABASE_DB_URL", "")

_pool = None

def get_pool():
    global _pool
    if _pool is None and SUPABASE_DB_URL:
        try:
            _pool = ThreadedConnectionPool(
                minconn=1,
                maxconn=10,
                dsn=SUPABASE_DB_URL,
                cursor_factory=RealDictCursor,
                keepalives=1,
                keepalives_idle=30,
                keepalives_interval=10,
                keepalives_count=5,
            )
        except Exception as e:
            print(f"[DB POOL WARNING] Failed to initialize connection pool: {e}")
            _pool = None
    return _pool

def _conn_alive(conn) -> bool:
    """Return True if a pooled psycopg2 connection is open and responds to SELECT 1."""
    if not conn or getattr(conn, "closed", 1):
        return False
    try:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        return True
    except psycopg2.Error:
        return False

@contextmanager
def get_conn():
    if not SUPABASE_DB_URL:
        raise ValueError(
            "SUPABASE_DB_URL is not set. Please define SUPABASE_DB_URL with a valid "
            "PostgreSQL connection string (e.g. in your .env file or deployment environment)."
        )
    pool = get_pool()
    if pool:
        conn = pool.getconn()
        if not _conn_alive(conn):
            try:
                pool.putconn(conn, close=True)
            except Exception:
                pass
            conn = pool.getconn()
            if not _conn_alive(conn):
                try:
                    pool.putconn(conn, close=True)
                except Exception:
                    pass
                conn = psycopg2.connect(SUPABASE_DB_URL, cursor_factory=RealDictCursor)
                try:
                    yield conn
                finally:
                    conn.close()
                return
        broken = False
        try:
            yield conn
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            broken = True
            raise
        finally:
            try:
                pool.putconn(conn, close=broken or bool(getattr(conn, "closed", 0)))
            except Exception:
                pass
    else:
        conn = psycopg2.connect(SUPABASE_DB_URL, cursor_factory=RealDictCursor)
        try:
            yield conn
        finally:
            conn.close()

def _schema_ready(cur) -> bool:
    """Return True if all expected tables and upgraded users columns already exist."""
    expected_tables = {"users", "stats", "premium_keys", "link_cache", "donated_sessions"}
    cur.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public';"
    )
    existing_tables = {row["table_name"] for row in cur.fetchall()}
    if not expected_tables.issubset(existing_tables):
        return False

    expected_cols = {"session_string", "silent", "tier", "daily_bytes", "last_used_date", "premium_expiry"}
    cur.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'users';"
    )
    existing_cols = {row["column_name"] for row in cur.fetchall()}
    return expected_cols.issubset(existing_cols)

def init_db():
    """Create tables if they don't exist. Called once on bot startup."""
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                # Skip DDL when schema is already complete so non-owner runtime roles can boot cleanly.
                if not _schema_ready(cur):
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS users (
                            user_id BIGINT PRIMARY KEY,
                            username TEXT,
                            banned BOOLEAN DEFAULT FALSE,
                            session_string TEXT,
                            silent BOOLEAN DEFAULT FALSE,
                            tier TEXT DEFAULT 'free',
                            daily_bytes BIGINT DEFAULT 0,
                            last_used_date DATE DEFAULT CURRENT_DATE,
                            premium_expiry TIMESTAMP DEFAULT NULL
                        );
                    """)
                    # Ensure columns exist if upgrading from an older schema
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS session_string TEXT;")
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS silent BOOLEAN DEFAULT FALSE;")
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS tier TEXT DEFAULT 'free';")
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS daily_bytes BIGINT DEFAULT 0;")
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_used_date DATE DEFAULT CURRENT_DATE;")
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS premium_expiry TIMESTAMP DEFAULT NULL;")
                    
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS stats (
                            key TEXT PRIMARY KEY,
                            value BIGINT DEFAULT 0
                        );
                    """)
                    
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS premium_keys (
                            key_string TEXT PRIMARY KEY,
                            tier TEXT NOT NULL,
                            days INT NOT NULL,
                            used_by BIGINT DEFAULT NULL,
                            used_at TIMESTAMP DEFAULT NULL
                        );
                    """)
                    
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS link_cache (
                            link_hash TEXT PRIMARY KEY,
                            log_msg_id BIGINT NOT NULL
                        );
                    """)
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS donated_sessions (
                            user_id BIGINT PRIMARY KEY,
                            session_string TEXT NOT NULL
                        );
                    """)
                cur.execute("""
                    INSERT INTO stats (key, value) VALUES ('downloads', 0)
                    ON CONFLICT (key) DO NOTHING;
                """)
            conn.commit()
        print("[DB] Database initialized (Supabase PostgreSQL)")
    except Exception as e:
        # Mask the password in the URL for safe logging
        masked_url = SUPABASE_DB_URL
        if "@" in SUPABASE_DB_URL:
            # Format: postgresql://[user]:[pass]@[host]:[port]/[db]
            prefix, rest = SUPABASE_DB_URL.split(":", 1)
            if "//" in rest:
                proto, remaining = rest.split("//", 1)
                if "@" in remaining:
                    credentials, host_info = remaining.split("@", 1)
                    if ":" in credentials:
                        user, pw = credentials.split(":", 1)
                        masked_url = f"{prefix}:{proto}//{user}:***@{host_info}"
                    else:
                        masked_url = f"{prefix}:{proto}//{credentials}@{host_info}"
        
        print(f"[DB ERROR] DATABASE ERROR: {e}")
        print(f"[DB INFO] Attempted URL: {masked_url}")
        raise e

def add_user(user_id: int, username: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO users (user_id, username, banned)
                VALUES (%s, %s, FALSE)
                ON CONFLICT (user_id) DO NOTHING;
            """, (user_id, username))
        conn.commit()

def save_session(user_id: int, session_string: str):
    """Save the Pyrogram session string to the user."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE users SET session_string = %s WHERE user_id = %s
            """, (session_string, user_id))
        conn.commit()

def delete_session(user_id: int):
    """Remove the Pyrogram session string for the user."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE users SET session_string = NULL WHERE user_id = %s
            """, (user_id,))
        conn.commit()

def get_all_sessions() -> dict:
    """Return all non-null sessions as {user_id: session_string}."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, session_string FROM users WHERE session_string IS NOT NULL")
            rows = cur.fetchall()
            return {r["user_id"]: r["session_string"] for r in rows}

def is_banned(user_id: int) -> bool:
    import time
    now = time.monotonic()
    cached = _BAN_CACHE.get(user_id)
    if cached and cached[1] > now:
        return cached[0]
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT banned FROM users WHERE user_id = %s", (user_id,))
            row = cur.fetchone()
            val = bool(row and row["banned"])
    if len(_BAN_CACHE) > 4096:
        _BAN_CACHE.clear()
    _BAN_CACHE[user_id] = (val, now + 60.0)
    return val

def set_ban(user_id: int, status: bool) -> bool:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET banned = %s WHERE user_id = %s",
                (status, user_id)
            )
            updated = cur.rowcount
        conn.commit()
    _BAN_CACHE[user_id] = (bool(status), __import__("time").monotonic() + 60.0)
    return updated > 0

def set_silent(user_id: int, status: bool) -> bool:
    """Toggle silent mode for a user."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET silent = %s WHERE user_id = %s",
                (status, user_id)
            )
            updated = cur.rowcount
        conn.commit()
    return updated > 0

def get_silent(user_id: int) -> bool:
    """Check if the user has silent mode enabled."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT silent FROM users WHERE user_id = %s", (user_id,))
            row = cur.fetchone()
            if row and row["silent"]:
                return True
    return False

def increment_downloads():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE stats SET value = value + 1 WHERE key = 'downloads'"
            )
        conn.commit()

def get_stats():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM users")
            users = cur.fetchone()["cnt"]
            cur.execute("SELECT value FROM stats WHERE key = 'downloads'")
            row = cur.fetchone()
            downloads = row["value"] if row else 0
    return users, downloads

def get_all_users() -> dict:
    """Returns {str(user_id): {username, banned}} â€” same interface as before."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, username, banned FROM users")
            rows = cur.fetchall()
    return {str(r["user_id"]): {"username": r["username"], "banned": r["banned"]} for r in rows}

# --- PREMIUM & QUOTA FUNCTIONS ---
from datetime import datetime
import config

def check_and_update_limit(user_id: int, file_size_bytes: int) -> tuple[bool, str]:
    """Checks if a download is allowed for the user's tier. Updates daily_bytes if allowed.
    Returns (True, "") if allowed, or (False, "reason string") if denied."""
    
    # 0. Owner God Mode (0.1% Bypass)
    if user_id in config.OWNER_IDS:
        return True, ""
        
    with get_conn() as conn:
        with conn.cursor() as cur:
            # 1. Clear old daily limits strictly for this user and downgrade expired premium
            cur.execute("""
                UPDATE users 
                SET daily_bytes = 0, last_used_date = CURRENT_DATE 
                WHERE user_id = %s AND last_used_date < CURRENT_DATE;
            """, (user_id,))
            
            cur.execute("""
                UPDATE users
                SET tier = 'free', premium_expiry = NULL
                WHERE premium_expiry < NOW() AND tier != 'free';
            """)
            
            # 2. Get user tier and usage
            cur.execute("SELECT tier, daily_bytes FROM users WHERE user_id = %s", (user_id,))
            row = cur.fetchone()
            if not row:
                return False, "User not found in DB. Please hit /start again."
                
            tier = row["tier"]
            daily_bytes = row["daily_bytes"]
            
            # 3. Check Free Limits
            if tier == 'free':
                if file_size_bytes > 500 * 1024 * 1024:
                    return False, "File exceeds **500MB** single-file limit for Free users."
                if daily_bytes + file_size_bytes > 2048 * 1024 * 1024:
                    return False, "This file puts you over your **2GB** daily Free limit."
            
            # 4. If approved, add bytes
            cur.execute("UPDATE users SET daily_bytes = daily_bytes + %s WHERE user_id = %s", (file_size_bytes, user_id))
        conn.commit()
    return True, ""

def get_user_plan(user_id: int) -> dict:
    with get_conn() as conn:
        with conn.cursor() as cur:
            # Clean expired first
            cur.execute("UPDATE users SET tier = 'free', premium_expiry = NULL WHERE premium_expiry < NOW() AND tier != 'free'")
            # Reset daily usage on a new day so midnight rolls reset quotas cleanly
            cur.execute(
                "UPDATE users SET daily_bytes = 0, last_used_date = CURRENT_DATE WHERE user_id = %s AND last_used_date < CURRENT_DATE",
                (user_id,)
            )
            cur.execute("SELECT tier, daily_bytes, premium_expiry FROM users WHERE user_id = %s", (user_id,))
            row = cur.fetchone()
        conn.commit()
    return row or {"tier": "free", "daily_bytes": 0, "premium_expiry": None}

def generate_key(key_string: str, tier: str, days: int):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO premium_keys (key_string, tier, days) VALUES (%s, %s, %s)", (key_string, tier, days))
        conn.commit()

def redeem_key(user_id: int, key_string: str) -> tuple[bool, str]:
    with get_conn() as conn:
        with conn.cursor() as cur:
            # Atomic claim: update only if key exists and used_by is null
            cur.execute("""
                UPDATE premium_keys 
                SET used_by = %s, used_at = NOW() 
                WHERE key_string = %s AND used_by IS NULL
                RETURNING tier, days;
            """, (user_id, key_string))
            claimed = cur.fetchone()
            if not claimed:
                cur.execute("SELECT used_by FROM premium_keys WHERE key_string = %s", (key_string,))
                existing = cur.fetchone()
                if existing and existing["used_by"]:
                    return False, "Key has already been used."
                return False, "Invalid key."
            
            tier = claimed["tier"]
            days = claimed["days"]
            
            # Update user plan
            cur.execute("""
                UPDATE users 
                SET tier = %s, 
                    premium_expiry = COALESCE(premium_expiry, NOW()) + floor(%s * 86400) * interval '1 second'
                WHERE user_id = %s
            """, (tier, days, user_id))
            
        conn.commit()
    return True, f"Successfully upgraded to **{tier.title()} Plan** for {days} days!"

# --- ZERO-BYTE LINK CACHING (0.1% HACK) ---

import hashlib

_BAN_CACHE: dict[int, tuple[bool, float]] = {}
_LINK_CACHE_MEM: dict[str, int] = {}

def _hash_link(chat_id, msg_id):
    raw = f"{chat_id}_{msg_id}"
    return hashlib.md5(raw.encode()).hexdigest()

def get_cached_link(chat_id, msg_id) -> int:
    """Returns the message ID in the log channel if it exists, else None."""
    link_hash = _hash_link(chat_id, msg_id)
    hit = _LINK_CACHE_MEM.get(link_hash)
    if hit is not None:
        return hit
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT log_msg_id FROM link_cache WHERE link_hash = %s", (link_hash,))
            row = cur.fetchone()
            if row:
                msg_log_id = row["log_msg_id"]
                if len(_LINK_CACHE_MEM) > 8192:
                    _LINK_CACHE_MEM.clear()
                _LINK_CACHE_MEM[link_hash] = msg_log_id
                return msg_log_id
    return None

def save_cached_link(chat_id, msg_id, log_msg_id: int):
    """Saves a successfully logged file into the Zero-Byte cache."""
    link_hash = _hash_link(chat_id, msg_id)
    if len(_LINK_CACHE_MEM) > 8192:
        _LINK_CACHE_MEM.clear()
    _LINK_CACHE_MEM[link_hash] = log_msg_id
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO link_cache (link_hash, log_msg_id) 
                    VALUES (%s, %s)
                    ON CONFLICT (link_hash) DO NOTHING
                """, (link_hash, log_msg_id))
            conn.commit()
    except Exception as e:
        print(f"Failed to cache link: {e}")

# --- SWARM NETWORK (PROJECT MAYHEM) ---
def add_donated_session(user_id: int, session_string: str):
    """Saves a donated account session to the swarm pool."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO donated_sessions (user_id, session_string) 
                VALUES (%s, %s)
                ON CONFLICT (user_id) DO UPDATE SET session_string = EXCLUDED.session_string
            """, (user_id, session_string))
        conn.commit()

def get_all_donated_sessions() -> dict:
    """Returns all donated sessions as {user_id: session_string}."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, session_string FROM donated_sessions")
            rows = cur.fetchall()
            return {r["user_id"]: r["session_string"] for r in rows}

def delete_donated_session(user_id: int):
    """Remove a donated session from the swarm pool database."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM donated_sessions WHERE user_id = %s", (user_id,))
        conn.commit()
