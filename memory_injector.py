import asyncio
import math
import os
import random
import time
import uuid
from pyrogram import Client, raw
from pyrogram.errors import FileMigrate, FloodWait
from pyrogram.file_id import FileId, FileType
from pyrogram.raw.functions.upload import GetFile
from pyrogram.raw.types import InputDocumentFileLocation, InputPhotoFileLocation
from pyrogram.session import Auth, Session

# Cache authorized DC auth keys per (client_id, dc_id) to skip repeat Export/ImportAuthorization handshakes
_DC_AUTH_CACHE: dict[tuple[int, int], bytes] = {}
_DC_AUTH_LOCKS: dict[tuple[int, int], asyncio.Lock] = {}


class HydraDownloader:
    """
    Multi-DC parallel TCP media downloader.
    Opens dedicated Pyrogram media `Session` connections directly to `file_id_obj.dc_id`
    (exporting/importing authorization once when cross-DC) so every 1MB `upload.GetFile`
    shard streams in parallel with zero `FILE_MIGRATE_X` retry storms.
    """

    def __init__(self, apps: list[Client], chunk_size: int = 1024 * 1024, max_connections: int = 8):
        self.apps = apps if isinstance(apps, list) else [apps]
        self.chunk_size = chunk_size
        self.max_connections = max(8, int(max_connections))

    async def _open_dc_sessions(self, client: Client, target_dc: int, count: int) -> list[Session]:
        """Open `count` parallel media TCP sessions directly to `target_dc`."""
        home_dc = await client.storage.dc_id()
        test_mode = await client.storage.test_mode()
        cache_key = (id(client), target_dc)

        if target_dc == home_dc:
            auth_key = await client.storage.auth_key()
            imported = True
        else:
            lock = _DC_AUTH_LOCKS.setdefault(cache_key, asyncio.Lock())
            async with lock:
                auth_key = _DC_AUTH_CACHE.get(cache_key)
                imported = auth_key is not None
                if not auth_key:
                    auth_key = await Auth(client, target_dc, test_mode).create()
                    sessions: list[Session] = []
                    try:
                        s0 = Session(client, target_dc, auth_key, test_mode, is_media=True)
                        await s0.start()
                        exported = await client.invoke(raw.functions.auth.ExportAuthorization(dc_id=target_dc))
                        await s0.invoke(raw.functions.auth.ImportAuthorization(id=exported.id, bytes=exported.bytes))
                        _DC_AUTH_CACHE[cache_key] = auth_key
                        sessions.append(s0)
                        for _ in range(max(0, count - 1)):
                            s = Session(client, target_dc, auth_key, test_mode, is_media=True)
                            await s.start()
                            sessions.append(s)
                        return sessions
                    except Exception:
                        for s in sessions:
                            try:
                                await s.stop()
                            except Exception:
                                pass
                        raise

        sessions: list[Session] = []
        try:
            for i in range(count):
                s = Session(client, target_dc, auth_key, test_mode, is_media=True)
                await s.start()
                if i == 0 and not imported:
                    exported = await client.invoke(raw.functions.auth.ExportAuthorization(dc_id=target_dc))
                    await s.invoke(raw.functions.auth.ImportAuthorization(id=exported.id, bytes=exported.bytes))
                    _DC_AUTH_CACHE[cache_key] = auth_key
                sessions.append(s)
            return sessions
        except Exception:
            for s in sessions:
                try:
                    await s.stop()
                except Exception:
                    pass
            raise

    async def get_shard(self, file_id_obj, offset: int, limit: int, file_type: FileType, session=None):
        """Fetch a single 1MB shard via a dedicated media Session (or fallback client)."""
        worker = random.choice(self.apps)
        if file_type == FileType.PHOTO:
            location = InputPhotoFileLocation(
                id=file_id_obj.media_id,
                access_hash=file_id_obj.access_hash,
                file_reference=file_id_obj.file_reference,
                thumb_size=file_id_obj.thumbnail_size or "w",
            )
        else:
            location = InputDocumentFileLocation(
                id=file_id_obj.media_id,
                access_hash=file_id_obj.access_hash,
                file_reference=file_id_obj.file_reference,
                thumb_size="",
            )

        sender = session if session is not None else worker
        retries = 3
        while retries > 0:
            try:
                result = await sender.invoke(
                    GetFile(location=location, offset=offset, limit=limit),
                    sleep_threshold=10,
                )
                return offset, result.bytes
            except FloodWait as e:
                print(f"Swarm Worker {getattr(worker, 'name', 'worker')} hit FloodWait, sleeping {e.value}s...")
                await asyncio.sleep(e.value + 1)
                retries -= 1
            except FileMigrate:
                raise
            except Exception as e:
                if "FILE_MIGRATE" in str(e):
                    raise
                print(f"Swarm Worker {getattr(worker, 'name', 'worker')} failed shard at offset {offset}: {e}")
                retries -= 1
        return offset, b""

    async def download(self, message, progress_callback=None, progress_args=()):
        media = message.photo or message.video or message.document or message.audio or message.voice
        if not media:
            return None

        file_id = media.file_id
        file_size = getattr(media, "file_size", 0) or 0
        if file_size == 0 or file_size < 1024 * 1024 * 2:
            return await self.apps[0].download_media(message, progress=progress_callback, progress_args=progress_args)

        file_id_obj = FileId.decode(file_id)
        total_chunks = math.ceil(file_size / self.chunk_size)
        offsets = [i * self.chunk_size for i in range(total_chunks)]
        pool_size = min(self.max_connections, total_chunks)

        output_dir = "downloads/"
        os.makedirs(output_dir, exist_ok=True)
        raw_file_name = getattr(media, "file_name", f"{message.id}_{file_id[:10]}") or f"{message.id}_{file_id[:10]}"
        safe_name = os.path.basename(raw_file_name)
        out_path = os.path.join(output_dir, f"{uuid.uuid4().hex[:12]}_{safe_name}")

        sessions: list[Session] = []
        target_dc = getattr(file_id_obj, "dc_id", None)
        primary = self.apps[0]
        if isinstance(target_dc, int) and hasattr(primary, "storage"):
            try:
                sessions = await self._open_dc_sessions(primary, target_dc, pool_size)
                print(f"[HYDRA] Opened {len(sessions)} parallel TCP sockets directly to DC{target_dc}")
            except Exception as e:
                print(f"[HYDRA] Direct DC{target_dc} pool unavailable ({e}), falling back to client session")
                sessions = []

        downloaded = 0
        start_time = time.time()
        print(f"[HYDRA] Streaming {total_chunks} shards ({file_size / 1024 / 1024:.2f}MB)...")

        try:
            with open(out_path, "wb") as f:
                f.seek(file_size - 1)
                f.write(b"\0")

            with open(out_path, "r+b") as f:
                sem = asyncio.Semaphore(pool_size)
                session_q = asyncio.Queue()
                for s in sessions:
                    session_q.put_nowait(s)

                async def process_shard(offset):
                    async with sem:
                        sess = await session_q.get() if sessions else None
                        try:
                            return await self.get_shard(
                                file_id_obj, offset, self.chunk_size, file_id_obj.file_type, session=sess
                            )
                        finally:
                            if sess is not None:
                                session_q.put_nowait(sess)

                tasks = [process_shard(offset) for offset in offsets]
                last_cb = time.time()

                for f_task in asyncio.as_completed(tasks):
                    off, data = await f_task
                    if data:
                        f.seek(off)
                        f.write(data)
                        downloaded += len(data)
                        now = time.time()
                        if progress_callback and (now - last_cb > 1.0 or downloaded == file_size):
                            last_cb = now
                            await progress_callback(downloaded, file_size, *progress_args)
        finally:
            for s in sessions:
                try:
                    await s.stop()
                except Exception:
                    pass

        if downloaded != file_size:
            if os.path.exists(out_path):
                try:
                    os.remove(out_path)
                except Exception:
                    pass
            raise IOError(f"Hydra download incomplete: received {downloaded}/{file_size} bytes")

        elapsed = max(time.time() - start_time, 0.001)
        print(f"[HYDRA] Done: {file_size / 1024 / 1024:.2f}MB in {elapsed:.2f}s ({file_size / 1024 / 1024 / elapsed:.2f} MB/s)")
        return out_path
