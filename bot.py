import asyncio
import hmac
import json
import logging
import os
import re
import shutil
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from time import perf_counter

from telegram import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Message, Update, WebAppInfo
from telegram.error import RetryAfter, TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

MAX_VIDEO_BYTES = 20_000_000
LOCAL_MAX_VIDEO_BYTES = 2_000_000_000
ALBUM_SIZE = 10
MAX_FRAMES = 500
SHARE_MAX_VIDEO_BYTES = 600_000_000
FFMPEG_TIMEOUT_SECONDS = 180
LOCAL_FFMPEG_TIMEOUT_SECONDS = 600
LOCAL_DOWNLOAD_TIMEOUT_SECONDS = 900
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".ts", ".flv", ".ogv", ".mpeg", ".mpg"}
VIDEO_FORMATS = "mov,matroska,avi,mpegts,flv,ogg,mpeg,m4v"
FRAME_FILTER = (
    "scale=w='min(1920,iw)':h='min(1920,ih)':force_original_aspect_ratio=decrease,"
    "pad=w='max(iw,ceil(ih/19))':h='max(ih,ceil(iw/19))':x='(ow-iw)/2':y='(oh-ih)/2',setsar=1"
)
INTERVAL_HINT = "Через сколько секунд брать кадр? Напиши число от 0,1 до 86400, например 0,5 или 2."
logger = logging.getLogger(__name__)


class VideoError(Exception):
    """A video processing error whose message can be shown in chat."""


class AlbumDeliveryError(Exception):
    def __init__(self, sent: int) -> None:
        self.sent = sent


def parse_interval(text: str) -> Fraction:
    value = text.strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,3})?", value):
        raise ValueError
    interval = Decimal(value)
    if not Decimal("0.1") <= interval <= Decimal("86400"):
        raise ValueError
    return Fraction(interval)


async def extract_frames(
    source: Path, directory: Path, interval: Fraction, timeout_seconds: int = FFMPEG_TIMEOUT_SECONDS,
    count: int | None = None,
) -> list[Path]:
    # A frame belongs to the first sampling point at or after its input timestamp.
    fps = f"{interval.denominator}/{interval.numerator}"
    padding = f"tpad=stop_mode=clone:stop_duration={min(float(interval) * 2, 3600):.6f}," if count else ""
    video_filter = f"{padding}fps={fps}:start_time=0:round=up,{FRAME_FILTER}"
    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-nostdin", "-hide_banner", "-loglevel", "error",
        "-protocol_whitelist", "file", "-format_whitelist", VIDEO_FORMATS,
        "-threads", "2", "-i", str(source), "-map", "0:V:0",
        "-filter_threads", "2", "-vf", video_filter,
        "-frames:v", str(count or MAX_FRAMES + 1), "-threads", "2",
        "-q:v", "2", "-atomic_writing", "1", str(directory / "frame_%05d.jpg"),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await asyncio.wait_for(process.wait(), timeout=timeout_seconds)
    except (TimeoutError, asyncio.CancelledError) as error:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()
        if isinstance(error, asyncio.CancelledError):
            raise
        raise VideoError("Обработка заняла слишком много времени. Попробуй более короткое видео.") from error

    frames = sorted(directory.glob("frame_*.jpg"))
    if process.returncode != 0 or not frames:
        raise VideoError("Не удалось прочитать видео. Попробуй прислать его в формате MP4.")
    if len(frames) > MAX_FRAMES:
        raise VideoError(f"Получилось больше {MAX_FRAMES} кадров. Укажи интервал побольше.")
    if count is not None and len(frames) != count:
        raise VideoError("Не удалось получить запрошенное количество кадров из этого ролика.")
    return frames


async def probe_duration(source: Path) -> tuple[Fraction, bool, bool]:
    process = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-protocol_whitelist", "file",
        "-format_whitelist", VIDEO_FORMATS, "-select_streams", "V:0",
        "-show_entries", "stream=duration,width,height,avg_frame_rate,r_frame_rate:format=duration,format_name",
        "-of", "json", str(source),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=30)
    except (TimeoutError, asyncio.CancelledError) as error:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()
        if isinstance(error, asyncio.CancelledError):
            raise
        raise VideoError("Не удалось определить длительность видео.") from None
    try:
        info = json.loads(output)
        stream = info["streams"][0]
        if process.returncode:
            raise ValueError
        value = stream.get("duration") or "N/A"
        has_stream_duration = value != "N/A"
        if not has_stream_duration:
            value = info["format"]["duration"]
        duration = Fraction(value).limit_denominator(1_000_000)
        if duration <= 0 or duration > 86400:
            raise ValueError
    except (IndexError, KeyError, TypeError, ValueError, ZeroDivisionError):
        raise VideoError("Не удалось определить длительность видео.") from None
    container = info.get("format", {}).get("format_name", "").split(",")
    rate = stream.get("avg_frame_rate")
    large_frame = (stream.get("width") or 0) * (stream.get("height") or 0) >= 1_920 * 1_080
    indexed = (
        has_stream_duration and "mov" in container and large_frame
        and rate not in {None, "0/0"} and rate == stream.get("r_frame_rate")
    )
    return duration, has_stream_duration, indexed


def frame_path(directory: Path, index: int) -> Path:
    return directory / f"frame_{index:05d}.jpg"


async def extract_sparse_frames(source: Path, directory: Path, interval: Fraction, count: int) -> bool:
    # Each input seek decodes to the requested point from the previous keyframe.
    for index in range(count):
        output = frame_path(directory, index + 1)
        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-protocol_whitelist", "file", "-format_whitelist", VIDEO_FORMATS,
            "-threads", "2", "-ss", f"{float(interval * index):.6f}", "-i", str(source), "-map", "0:V:0",
            "-filter_threads", "1", "-vf", FRAME_FILTER,
            "-frames:v", "1", "-threads", "1", "-q:v", "2", "-atomic_writing", "1",
            "-update", "1", str(output),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            if await process.wait() or not output.is_file():
                return False
        except asyncio.CancelledError:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()
            raise
    return True


async def extract_by_count(
    source: Path, directory: Path, count: int, duration: Fraction, indexed: bool, timeout_seconds: int,
) -> list[Path]:
    interval = duration / count
    if indexed and interval >= 8 and count <= 60:
        try:
            async with asyncio.timeout(timeout_seconds):
                if await extract_sparse_frames(source, directory, interval, count):
                    return [frame_path(directory, index) for index in range(1, count + 1)]
                # Preserve any frames that may already be in the chat.
                with tempfile.TemporaryDirectory(dir=directory) as fallback:
                    frames = await extract_frames(source, Path(fallback), interval, timeout_seconds, count)
                    for frame in frames:
                        output = directory / frame.name
                        if not output.exists():
                            frame.replace(output)
                    return [directory / frame.name for frame in frames]
        except TimeoutError:
            raise VideoError("Обработка заняла слишком много времени. Попробуй более короткое видео.") from None
    return await extract_frames(source, directory, interval, timeout_seconds, count)


async def send_photo_batch(message: Message, frames: list[Path], caption: str) -> None:
    for attempt in range(4):
        try:
            with ExitStack() as files:
                photos = [files.enter_context(frame.open("rb")) for frame in frames]
                if len(photos) == 1:
                    await message.reply_photo(photo=photos[0], caption=caption, disable_notification=True)
                else:
                    media = [InputMediaPhoto(photos[0], caption=caption)]
                    media.extend(InputMediaPhoto(photo) for photo in photos[1:])
                    await message.reply_media_group(media, disable_notification=True)
            return
        except RetryAfter as error:
            delay = error.retry_after
            if not isinstance(delay, int):
                delay = delay.total_seconds()
            if attempt == 3 or delay > 60:
                raise
            await asyncio.sleep(delay + 0.5)


@dataclass(frozen=True)
class VideoDelivery:
    sent: int
    extraction_seconds: float
    send_seconds: float
    first_batch_seconds: float


async def extract_and_deliver(
    message: Message, source: Path, directory: Path, timeout_seconds: int,
    *, interval: Fraction | None = None, count: int | None = None, progress: dict | None = None,
) -> VideoDelivery:
    start = perf_counter()
    if count is not None:
        duration, _, indexed = await probe_duration(source)
        extraction = extract_by_count(source, directory, count, duration, indexed, timeout_seconds)
        progressive = True
    else:
        assert interval is not None
        try:
            duration, has_stream_duration, _ = await probe_duration(source)
            progressive = has_stream_duration and duration <= interval * (MAX_FRAMES - ALBUM_SIZE)
        except VideoError:
            progressive = False
        extraction = extract_frames(source, directory, interval, timeout_seconds)

    async def extract() -> tuple[list[Path], float]:
        frames = await extraction
        return frames, perf_counter() - start

    producer = asyncio.create_task(extract())
    sent = 0
    send_seconds = 0.0
    first_batch_seconds = 0.0
    try:
        while True:
            limit = count or MAX_FRAMES
            requested_end = min(sent + ALBUM_SIZE, limit)
            send_early = progressive and requested_end < limit
            if send_early:
                while not producer.done() and not frame_path(directory, requested_end).is_file():
                    await asyncio.wait((producer,), timeout=0.075)

            total = count
            if producer.done() or not send_early:
                frames, extraction_seconds = await producer
                total = len(frames)
                if sent == total:
                    return VideoDelivery(sent, extraction_seconds, send_seconds, first_batch_seconds)
                batch = frames[sent:sent + ALBUM_SIZE]
            else:
                batch = [frame_path(directory, index) for index in range(sent + 1, requested_end + 1)]

            end = sent + len(batch)
            title = f"Кадр {end}" if len(batch) == 1 else f"Кадры {sent + 1}–{end}"
            caption = f"{title} из {total}." if total is not None else f"{title}."
            if progress is not None:
                progress["state"] = "send"
            sending = perf_counter()
            await send_photo_batch(message, batch, caption)
            sent_at = perf_counter()
            send_seconds += sent_at - sending
            if sent == 0:
                first_batch_seconds = sent_at - start
            sent = end
            if progress is not None:
                progress["sent"] = sent
    except VideoError as error:
        if sent:
            raise AlbumDeliveryError(sent) from error
        raise
    except (OSError, TelegramError) as error:
        raise AlbumDeliveryError(sent) from error
    finally:
        if not producer.done():
            producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)


def video_job_summary(file_bytes: int, intake: float, result: VideoDelivery) -> str:
    def seconds(elapsed: float) -> str:
        value = f"{elapsed:.1f}".replace(".", ",")
        return f"{value} с"

    size = f"{file_bytes / 1_000_000:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    return "\n".join((
        f"Видео обработано · {size} МБ",
        f"Кадры в чате · {result.sent}",
        f"Приём файла · {seconds(intake)}",
        f"Извлечение · {seconds(result.extraction_seconds)}",
        f"Отправка в Telegram · {seconds(result.send_seconds)}",
        f"От начала обработки до первой партии · {seconds(result.first_batch_seconds)}",
    ))


async def show_job_summary(message: Message, summary: str) -> None:
    try:
        try:
            await message.edit_text(summary)
        except RetryAfter as error:
            delay = error.retry_after
            if not isinstance(delay, int):
                delay = delay.total_seconds()
            if delay > 60:
                raise
            await asyncio.sleep(delay + 0.5)
            await message.edit_text(summary)
    except TelegramError as error:
        # Keep the completed delivery result if the status edit fails.
        logger.warning("Video job status update failed (%s)", type(error).__name__)


class FramesBot:
    def __init__(
        self, allowed_user: int | None, local_api: bool, public_url: str = "",
        share_user: int | None = None, share_key: str = "",
    ) -> None:
        self.allowed_user = allowed_user
        self.local_api = local_api
        self.share_user = share_user
        self.share_key = share_key
        self.share_url = f"{public_url}/app/import" if share_key else ""
        self.max_video_bytes = LOCAL_MAX_VIDEO_BYTES if local_api else MAX_VIDEO_BYTES
        self.video_limit_label = "2 ГБ" if local_api else "20 МБ"
        self.large_video_button = (
            InlineKeyboardMarkup([[InlineKeyboardButton("Выбрать большое видео", web_app=WebAppInfo(f"{public_url}/app"))]])
            if public_url else None
        )
        self.busy = False

    async def authorized(self, update: Update) -> bool:
        if self.allowed_user is None or update.effective_user.id == self.allowed_user:
            return True
        await update.effective_message.reply_text("Этот бот настроен для личного пользования.")
        return False

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self.authorized(update):
            await update.effective_message.reply_text(
                f"Пришли видео до {self.video_limit_label}. Я спрошу интервал в секундах "
                "и пришлю кадры фотографиями в этот чат. "
                "Например, интервал 2 даст кадры на отметках 0, 2, 4… секунды."
                + (" Для большого файла нажми кнопку ниже и выбери видео с телефона."
                   if self.large_video_button else ""),
                reply_markup=self.large_video_button,
            )

    async def user_id(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(f"Твой Telegram ID: {update.effective_user.id}")

    async def show_share_key(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.share_key or update.effective_user.id != self.share_user or not await self.authorized(update):
            return
        await update.effective_message.reply_text(
            "В iPhone «Команды» выбери PUT, тело «Файл» и передай «Вход команды». "
            "Ключ вставь в заголовок X-Wooster-Key.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("Копировать адрес загрузки", copy_text=CopyTextButton(self.share_url))],
                [InlineKeyboardButton("Копировать личный ключ", copy_text=CopyTextButton(self.share_key))],
            ]),
            protect_content=True,
        )

    def reserve_job(self) -> bool:
        if self.busy:
            return False
        self.busy = True
        return True

    async def cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self.authorized(update):
            pending = context.user_data.pop("pending_video", None)
            await update.effective_message.reply_text(
                "Видео снято с ожидания. Можешь прислать другое." if pending
                else "Сейчас нет видео, которое ждёт интервал."
            )

    async def receive_video(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update):
            return
        message = update.effective_message
        attachment = message.video or message.document
        if message.document:
            mime_type = attachment.mime_type or ""
            extension = Path(attachment.file_name or "").suffix.lower()
            if not mime_type.startswith("video/") and extension not in VIDEO_EXTENSIONS:
                await message.reply_text("Пришли видео или видеофайл, например MP4.")
                return
        if attachment.file_size is not None and attachment.file_size > self.max_video_bytes:
            await message.reply_text(self.video_size_error(), reply_markup=self.large_video_button)
            return
        context.user_data["pending_video"] = attachment.file_id
        await message.reply_text(INTERVAL_HINT)

    async def receive_interval(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.authorized(update):
            return
        message = update.effective_message
        file_id = context.user_data.get("pending_video")
        if not file_id:
            await message.reply_text("Сначала пришли видео.")
            return

        try:
            interval = parse_interval(message.text)
        except ValueError:
            await message.reply_text(INTERVAL_HINT)
            return
        if not self.reserve_job():
            await message.reply_text("Сейчас обрабатываю другое видео. Повтори интервал чуть позже.")
            return

        context.user_data.pop("pending_video")
        context.application.create_task(self.process_video(message, context, file_id, interval), update=update)

    async def process_video(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE, file_id: str, interval: Fraction
    ) -> None:
        try:
            await message.reply_text("Обрабатываю видео…")
            with tempfile.TemporaryDirectory(prefix="telegram-frames-") as temp:
                directory = Path(temp)
                download_timeout = LOCAL_DOWNLOAD_TIMEOUT_SECONDS if self.local_api else 60
                telegram_file = await context.bot.get_file(file_id, read_timeout=download_timeout)
                if telegram_file.file_size and telegram_file.file_size > self.max_video_bytes:
                    raise VideoError(self.video_size_error())
                if self.local_api:
                    source = Path(telegram_file.file_path or "")
                    if not source.is_absolute() or not source.is_file():
                        raise VideoError("Бот не получил доступ к видео на локальном сервере Telegram.")
                else:
                    source = await telegram_file.download_to_drive(directory / "video", read_timeout=download_timeout)
                if source.stat().st_size > self.max_video_bytes:
                    raise VideoError(self.video_size_error())

                processing_timeout = LOCAL_FFMPEG_TIMEOUT_SECONDS if self.local_api else FFMPEG_TIMEOUT_SECONDS
                await extract_and_deliver(message, source, directory, processing_timeout, interval=interval)
        except VideoError as error:
            context.user_data.setdefault("pending_video", file_id)
            await message.reply_text(str(error))
        except (OSError, TelegramError, AlbumDeliveryError) as error:
            logger.warning("Video job failed (%s)", type(error).__name__)
            if isinstance(error, AlbumDeliveryError) and error.sent:
                await message.reply_text(f"Удалось отправить {error.sent} кадров. Отправка остальных прервалась.")
            else:
                context.user_data.setdefault("pending_video", file_id)
                await message.reply_text("Не удалось скачать видео или отправить кадры. Повтори интервал чуть позже.")
        finally:
            self.busy = False

    async def process_shared_video(
        self, bot, temp: tempfile.TemporaryDirectory, interval: Fraction, count: int | None = None,
        *, intake_seconds: float,
    ) -> None:
        try:
            message = await bot.send_message(self.share_user, "Видео получено с iPhone. Подготавливаю кадры…")
            directory = Path(temp.name)
            source = directory / "video"
            file_bytes = source.stat().st_size
            result = await extract_and_deliver(
                message, source, directory, LOCAL_FFMPEG_TIMEOUT_SECONDS, interval=interval, count=count,
            )
            summary = video_job_summary(file_bytes, intake_seconds, result)
            await show_job_summary(message, summary)
        except VideoError as error:
            await bot.send_message(self.share_user, str(error))
        except (OSError, TelegramError, AlbumDeliveryError) as error:
            logger.warning("iPhone video job failed (%s)", type(error).__name__)
            if isinstance(error, AlbumDeliveryError) and error.sent:
                feedback = f"Удалось отправить {error.sent} кадров. Отправка остальных прервалась."
            else:
                feedback = "Не удалось обработать видео или отправить кадры. Попробуй ещё раз."
            await bot.send_message(self.share_user, feedback)
        finally:
            self.busy = False
            temp.cleanup()

    async def process_remote_video(self, bot, user_id: int, url: str, limit: int, job: dict) -> None:
        from remote_video import RemoteVideoError, download_video
        try:
            with tempfile.TemporaryDirectory(prefix="wooster-url-") as temp:
                directory = Path(temp)
                source = directory / "video"
                download_started = perf_counter()
                await asyncio.wait_for(download_video(url, source, limit, job), timeout=720)
                intake_seconds = perf_counter() - download_started
                job["state"] = "extract"
                message = await bot.send_message(user_id, "Видео по ссылке получено. Готовлю кадры…")
                result = await extract_and_deliver(
                    message, source, directory, LOCAL_FFMPEG_TIMEOUT_SECONDS, count=job["count"], progress=job,
                )
                summary = video_job_summary(job["bytes"], intake_seconds, result)
            job.update(state="done", summary=summary)
            await show_job_summary(message, summary)
        except (RemoteVideoError, VideoError) as error:
            job.update(state="error", error=str(error))
        except AlbumDeliveryError as error:
            job.update(state="error", error=f"Telegram подтвердил {error.sent} кадров. Проверь чат перед повтором.")
        except (OSError, TelegramError, TimeoutError) as error:
            logger.warning("Video link import failed (%s)", type(error).__name__)
            job.update(state="error", error="Не удалось завершить импорт. Проверь ссылку и чат с ботом.")
        finally:
            self.busy = False


    def video_size_error(self) -> str:
        if self.large_video_button:
            return f"В чат можно прислать видео до {self.video_limit_label}. Для большого файла нажми кнопку ниже."
        return f"Лимит для этого бота — {self.video_limit_label} на видео. Пришли файл поменьше."


async def log_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Telegram update failed (%s)", type(context.error).__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Задай переменную окружения TELEGRAM_BOT_TOKEN.")
    if not shutil.which("ffmpeg"):
        raise SystemExit("Установи FFmpeg и добавь его в PATH.")

    allowed_user = os.getenv("TELEGRAM_USER_ID", "").strip()
    if allowed_user and not re.fullmatch(r"[1-9][0-9]*", allowed_user):
        raise SystemExit("TELEGRAM_USER_ID должен содержать числовой ID пользователя.")
    local_api_url = os.getenv("TELEGRAM_LOCAL_API_URL", "").strip().rstrip("/")
    public_url = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    share_user = os.getenv("TELEGRAM_SHARE_USER_ID", "").strip()
    if share_user and not re.fullmatch(r"[1-9][0-9]*", share_user):
        raise SystemExit("TELEGRAM_SHARE_USER_ID должен содержать числовой ID пользователя.")
    allowed_user_id = int(allowed_user) if allowed_user else None
    share_user_id = int(share_user) if public_url and share_user else None
    if allowed_user_id is not None and share_user_id != allowed_user_id:
        share_user_id = None
    share_key = ""
    if share_user_id is not None:
        key_scope = f"wooster-ios-upload:v1:{share_user_id}".encode()
        share_key = hmac.digest(token.encode(), key_scope, "sha256").hex()
    frames_bot = FramesBot(allowed_user_id, local_api=bool(local_api_url), public_url=public_url,
                           share_user=share_user_id, share_key=share_key)
    builder = Application.builder().token(token).media_write_timeout(120)
    if local_api_url:
        builder.base_url(f"{local_api_url}/bot").base_file_url(f"{local_api_url}/file/bot").local_mode(True)
    application = builder.build()
    private_chat = filters.ChatType.PRIVATE
    application.add_handler(CommandHandler("start", frames_bot.start, filters=private_chat))
    application.add_handler(CommandHandler("id", frames_bot.user_id, filters=private_chat))
    if share_user_id:
        application.add_handler(CommandHandler("sharekey", frames_bot.show_share_key, filters=private_chat))
    application.add_handler(CommandHandler("cancel", frames_bot.cancel, filters=private_chat))
    application.add_handler(
        MessageHandler(private_chat & (filters.VIDEO | filters.Document.ALL), frames_bot.receive_video)
    )
    application.add_handler(
        MessageHandler(private_chat & filters.TEXT & ~filters.COMMAND, frames_bot.receive_interval)
    )
    application.add_error_handler(log_error)
    try:
        if public_url:
            from miniapp import serve

            port = int(os.getenv("PORT", "10000"))
            asyncio.run(serve(application, token, public_url, port, allowed_user_id, ALBUM_SIZE, MAX_FRAMES,
                              frames_bot, SHARE_MAX_VIDEO_BYTES, parse_interval))
        else:
            application.run_polling(allowed_updates=["message"], bootstrap_retries=3 if local_api_url else 0)
    except TelegramError as error:
        raise SystemExit(f"Ошибка подключения к Telegram ({type(error).__name__}).") from None


if __name__ == "__main__":
    main()
