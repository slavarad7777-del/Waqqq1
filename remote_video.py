"""Receive a video from a trusted HTTPS object-storage endpoint."""

import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx

class RemoteVideoError(Exception):
    """An import failure whose message can be shown to the user."""


def video_url(value: str) -> str:
    allowed_hosts = {host.strip().lower() for host in os.getenv("WOOSTER_VIDEO_HOSTS", "").split(",") if host.strip()}
    try:
        if not value or len(value) > 4096 or any(ord(char) <= 32 for char in value) or "\\" in value:
            raise ValueError
        url = urlsplit(value)
        if url.scheme != "https" or not url.hostname or url.port not in (443, None):
            raise ValueError
        if url.username is not None or url.password is not None or url.fragment or not url.path.strip("/"):
            raise ValueError
        host = url.hostname
        built_in = (
            re.fullmatch(r"[a-f0-9]{32}\.r2\.cloudflarestorage\.com", host)
            or re.fullmatch(r"pub-[a-f0-9]{32}\.r2\.dev", host)
        )
        if host not in allowed_hosts and not built_in:
            raise ValueError
    except ValueError:
        raise RemoteVideoError("Нужна прямая HTTPS-ссылка на видео в поддерживаемом хранилище, например Cloudflare R2.") from None
    return value


async def download_video(url: str, target: Path, limit: int, progress: dict) -> None:
    try:
        async with httpx.AsyncClient(
            follow_redirects=False, trust_env=False, timeout=httpx.Timeout(30, connect=10),
        ) as client:
            async with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                if response.status_code != 200:
                    raise RemoteVideoError("Хранилище не выдало файл. Проверь доступ и срок действия ссылки.")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise RemoteVideoError("Хранилище должно передавать исходное видео без дополнительного сжатия.")
                media_type = response.headers.get("content-type", "").casefold()
                if any(media_type.startswith(kind) for kind in ("text/", "application/json", "application/xml")):
                    raise RemoteVideoError("Ссылка ведёт на страницу. Нужен адрес самого видеофайла.")
                length = response.headers.get("content-length")
                if length is not None and (not length.isdecimal() or not 0 < int(length) <= limit):
                    raise RemoteVideoError("Выбери видео размером до 600 МБ.")
                progress["bytes_total"] = int(length) if length else None
                with target.open("xb") as file:
                    async for chunk in response.aiter_raw(chunk_size=256 * 1024):
                        progress["bytes"] += len(chunk)
                        if progress["bytes"] > limit:
                            raise RemoteVideoError("Выбери видео размером до 600 МБ.")
                        file.write(chunk)
                if not progress["bytes"] or (length and progress["bytes"] != int(length)):
                    raise RemoteVideoError("Хранилище передало неполный файл.")
    except httpx.HTTPError:
        raise RemoteVideoError("Соединение с хранилищем прервалось. Проверь ссылку и попробуй ещё раз.") from None
