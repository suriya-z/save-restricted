import re
import os
import asyncio
import subprocess
import aiohttp
import config

def is_owner(user_id: int) -> bool:
    return user_id in config.OWNER_IDS

async def schedule_auto_delete(client, chat_id: int, message_ids, delay_seconds: int = 300):
    async def _delete():
        await asyncio.sleep(delay_seconds)
        try:
            if isinstance(message_ids, list):
                await client.delete_messages(chat_id, message_ids)
            else:
                await client.delete_messages(chat_id, message_ids)
        except Exception as e:
            print(f'Auto-delete error: {e}')
    asyncio.create_task(_delete())

def get_video_metadata(video_path: str):
    duration = 0
    width = 0
    height = 0
    thumb_path = None
    try:
        cmd = [
            'ffprobe', '-v', 'error',
            '-show_entries', 'format=duration:stream=width,height',
            '-of', 'default=noprint_wrappers=1', video_path
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        for line in res.stdout.splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                k, v = k.strip(), v.strip()
                if k == 'duration':
                    try: duration = int(float(v))
                    except: pass
                elif k == 'width':
                    try: width = int(v)
                    except: pass
                elif k == 'height':
                    try: height = int(v)
                    except: pass
    except Exception as e:
        print(f'ffprobe notice: {e}')

    try:
        t_path = video_path + '_thumb.jpg'
        cmd_thumb = [
            'ffmpeg', '-y', '-ss', '00:00:01',
            '-i', video_path, '-vframes', '1',
            '-q:v', '2', t_path
        ]
        subprocess.run(cmd_thumb, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        if os.path.exists(t_path) and os.path.getsize(t_path) > 0:
            thumb_path = t_path
    except Exception as e:
        print(f'ffmpeg notice: {e}')

    return duration, width, height, thumb_path

def parse_duration(duration_str: str) -> int:
    if not duration_str:
        return 0
    match = re.match(r'^(\d+)\s*(m|min|minutes|h|hr|hours|d|day|days)$', duration_str.lower().strip())
    if not match:
        return 0
    val = int(match.group(1))
    unit = match.group(2)
    if unit in ['m', 'min', 'minutes']:
        return val * 60
    elif unit in ['h', 'hr', 'hours']:
        return val * 3600
    elif unit in ['d', 'day', 'days']:
        return val * 86400
    return 0

RAM_STREAM_THRESHOLD = 75 * 1024 * 1024  # 75MB in-memory ram ceiling

async def download_media_adaptive(client, message, file_size_bytes: int = 0, progress=None, progress_args=()):
    if 0 < file_size_bytes <= RAM_STREAM_THRESHOLD:
        try:
            return await client.download_media(
                message,
                in_memory=True,
                progress=progress,
                progress_args=progress_args
            )
        except Exception as e:
            print(f'RAM-streaming fallback to disk: {e}')
            return None
    return None

def cleanup_media(media_target):
    if not media_target:
        return
    if isinstance(media_target, str):
        if os.path.exists(media_target):
            try:
                os.remove(media_target)
            except Exception:
                pass
    elif hasattr(media_target, 'close'):
        try:
            media_target.close()
        except Exception:
            pass

async def _bot_api_call(method: str, payload: dict):
    """Fallback to Telegram HTTP Bot API when Pyrogram lacks a cached channel access_hash."""
    if not config.BOT_TOKEN:
        return None
    url = f"https://api.telegram.org/bot{config.BOT_TOKEN}/{method}"
    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=20)) as resp:
            data = await resp.json(content_type=None)
            if resp.status == 200 and data.get("ok"):
                return data.get("result")
            raise RuntimeError(f"Bot API {method} failed ({resp.status}): {data.get('description', data)}")

async def bot_api_copy_message(chat_id: int, from_chat_id: int, message_id: int):
    res = await _bot_api_call("copyMessage", {
        "chat_id": int(chat_id),
        "from_chat_id": int(from_chat_id),
        "message_id": int(message_id),
    })
    return res.get("message_id") if isinstance(res, dict) else None

async def bot_api_send_message(chat_id: int, text: str, disable_notification: bool = True):
    res = await _bot_api_call("sendMessage", {
        "chat_id": int(chat_id),
        "text": text,
        "disable_notification": disable_notification,
    })
    return res.get("message_id") if isinstance(res, dict) else None

async def bot_api_forward_messages(chat_id: int, from_chat_id: int, message_ids: list[int]):
    return await _bot_api_call("forwardMessages", {
        "chat_id": int(chat_id),
        "from_chat_id": int(from_chat_id),
        "message_ids": [int(mid) for mid in message_ids],
    })
