import asyncio
import hmac
import json
import logging
import os
import re
import signal
import shutil
import tempfile
import time
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qsl
from typing import Callable, TYPE_CHECKING

from telegram import InputFile, InputMediaPhoto, Update
from telegram.error import RetryAfter, TelegramError
from telegram.ext import Application
from tornado.httpserver import HTTPServer

from job_store import AlbumReceipts
from remote_video import RemoteVideoError, video_url
from tornado.web import Application as WebApplication
from tornado.web import HTTPError, RequestHandler, StaticFileHandler, stream_request_body

if TYPE_CHECKING:
    from bot import FramesBot

MAX_REQUEST_BYTES = 8_000_000
MAX_PHOTO_BYTES = 2_000_000
logger = logging.getLogger(__name__)


def authenticated_user(init_data: str, token: str) -> int | None:
    if not init_data:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True, max_num_fields=32)
        fields = dict(pairs)
        if len(pairs) != len(fields):
            return None
        received = fields.pop("hash")
        check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        signing_key = hmac.digest(b"WebAppData", token.encode(), "sha256")
        expected = hmac.digest(signing_key, check_string.encode(), "sha256").hex()
        if not hmac.compare_digest(received, expected):
            return None
        age = time.time() - int(fields["auth_date"])
        if not -60 <= age <= 6 * 60 * 60:
            return None
        user_id = json.loads(fields["user"])["id"]
        return user_id if type(user_id) is int and user_id > 0 else None
    except (KeyError, TypeError, ValueError):
        return None


class TelegramWebhook(RequestHandler):
    async def post(self) -> None:
        supplied = self.request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(supplied.encode(), self.settings["webhook_secret"].encode()):
            self.set_status(403)
            return
        app = self.settings["telegram_app"]
        try:
            data = json.loads(self.request.body)
            if not isinstance(data, dict) or type(data.get("update_id")) is not int:
                raise ValueError
            update = Update.de_json(data, app.bot)
        except (TypeError, ValueError):
            self.set_status(400)
            return
        await app.update_queue.put(update)
        self.set_status(204)


class TelegramUserHandler(RequestHandler):
    def respond(self, status: int, error: str, **values: object) -> None:
        self.set_status(status)
        self.finish({"error": error, **values})

    def current_user(self) -> int | None:
        user_id = authenticated_user(self.request.headers.get("X-Telegram-Init-Data", ""), self.settings["token"])
        if user_id is None:
            self.respond(401, "Открой заново кнопку в чате Telegram.")
            return None
        allowed_user = self.settings["allowed_user"]
        if allowed_user is not None and user_id != allowed_user:
            self.respond(403, "Этот бот настроен для личного пользования.")
            return None
        return user_id


class PhotoUpload(TelegramUserHandler):
    def get(self) -> None:
        user_id = self.current_user()
        if user_id is None:
            return
        job = self.get_query_argument("job", "")
        first = self.get_query_argument("first", "")
        if not re.fullmatch(r"[a-f0-9-]{36}", job) or not re.fullmatch(r"[1-9][0-9]{0,2}", first):
            self.respond(400, "Не удалось определить альбом.")
            return
        receipt = self.settings["receipts"].get(user_id, job, int(first))
        if receipt and receipt[2] == "sent":
            self.finish({"sent": receipt[0], "state": "sent"})
        else:
            state = "sending" if receipt and user_id in self.settings["sending"] else (
                "uncertain" if receipt else "unknown"
            )
            self.finish({"state": state})

    async def post(self) -> None:
        user_id = self.current_user()
        if user_id is None:
            return
        job = self.get_body_argument("job", "")
        resolution = self.get_body_argument("resolution", "")
        if ((job and not re.fullmatch(r"[a-f0-9-]{36}", job))
                or resolution not in {"", "confirmed", "retry"} or (resolution and not job)):
            self.respond(400, "Не удалось определить задачу отправки.")
            return

        frames = self.request.files.get("frame", [])
        try:
            first = int(self.get_body_argument("first", ""))
            total = int(self.get_body_argument("total", ""))
            count = int(self.get_body_argument("count", "")) if resolution == "confirmed" else len(frames)
        except ValueError:
            self.respond(400, "Не удалось определить номера кадров.")
            return
        last = first + count - 1
        if not 1 <= count <= self.settings["album_size"] or not 1 <= first <= last <= total <= self.settings["max_frames"]:
            self.respond(400, "Не удалось определить номера кадров.")
            return
        if resolution != "confirmed" and any(
            len(frame.body) > MAX_PHOTO_BYTES
            or not frame.body.startswith(b"\xff\xd8\xff")
            or not frame.body.endswith(b"\xff\xd9")
            for frame in frames
        ):
            self.respond(400, "Не удалось прочитать фотографии.")
            return

        receipts = self.settings["receipts"]
        previous = receipts.get(user_id, job, first) if job else None
        if previous and previous[:2] != (count, total):
            self.respond(409, "Размер этого альбома изменился. Проверь чат перед повтором.")
            return
        if previous and previous[2] == "sent":
            self.finish({"sent": count})
            return
        sending = self.settings["sending"]
        if user_id in sending:
            self.respond(429, "Предыдущий альбом ещё отправляется.", retry_after=2)
            return
        if resolution == "confirmed":
            receipts.save(user_id, job, first, count, total, "sent")
            self.finish({"sent": count})
            return
        if previous and resolution != "retry":
            self.respond(409, "Проверь этот альбом в чате перед повтором.", state="uncertain")
            return

        if job:
            receipts.save(user_id, job, first, count, total, "sending")
        sending.add(user_id)
        try:
            bot = self.settings["telegram_app"].bot
            photos = [
                InputFile(frame.body, filename=f"frame_{index:05d}.jpg", attach=len(frames) > 1)
                for index, frame in enumerate(frames, start=first)
            ]
            if len(photos) == 1:
                message = await bot.send_photo(user_id, photos[0], caption=f"Кадр {first} из {total}.",
                                               disable_notification=True, write_timeout=25, read_timeout=25)
                message_ids = [message.message_id]
            else:
                caption = f"Кадры {first}–{last} из {total}."
                media = [InputMediaPhoto(photos[0], caption=caption)]
                media.extend(InputMediaPhoto(photo) for photo in photos[1:])
                messages = await bot.send_media_group(user_id, media, disable_notification=True,
                                                      write_timeout=25, read_timeout=25)
                message_ids = [message.message_id for message in messages]
            if job:
                receipts.save(user_id, job, first, count, total, "sent", message_ids)
        except RetryAfter as error:
            if job:
                receipts.remove(user_id, job, first)
            delay = error.retry_after
            self.respond(429, "Telegram просит подождать.",
                         retry_after=delay if isinstance(delay, int) else delay.total_seconds())
            return
        except TelegramError as error:
            if job:
                receipts.save(user_id, job, first, count, total, "uncertain")
            logger.warning("Mini App photo upload failed (%s)", type(error).__name__)
            self.respond(502, "Telegram не подтвердил отправку. Проверь последние кадры в чате.")
            return
        finally:
            sending.remove(user_id)
        self.finish({"sent": len(photos)})


class Health(RequestHandler):
    def get(self) -> None:
        self.write("OK")


@stream_request_body
class SharedVideoUpload(RequestHandler):
    def initialize(self) -> None:
        self.temp = None
        self.file = None
        self.reserved = False
        self.received = 0
        self.intake_started = time.perf_counter()

    def write_error(self, status_code: int, **kwargs) -> None:
        error = kwargs.get("exc_info")
        reason = error[1].reason if error and isinstance(error[1], HTTPError) else None
        self.set_header("Content-Type", "text/plain; charset=UTF-8")
        self.finish(reason or "Не удалось принять видео.")

    def prepare(self) -> None:
        if self.request.method != "PUT":
            raise HTTPError(405, reason="Для загрузки видео нужен метод PUT.")
        self.frames_bot = self.settings["frames_bot"]
        key = self.request.headers.get("X-Wooster-Key", "")
        if not self.frames_bot or not self.frames_bot.share_key:
            raise HTTPError(404, reason="Импорт с iPhone пока не настроен.")
        if not hmac.compare_digest(key.encode(), self.frames_bot.share_key.encode()):
            raise HTTPError(401, reason="Проверь ключ X-Wooster-Key из команды /sharekey.")

        self.limit = self.settings["share_max_bytes"]
        length_header = self.request.headers.get("Content-Length")
        try:
            length = int(length_header) if length_header is not None else None
        except ValueError:
            raise HTTPError(400, reason="Размер файла указан неверно.") from None
        if length is not None and not 0 < length <= self.limit:
            raise HTTPError(413, reason="Выбери видео размером до 600 МБ.")
        if self.request.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise HTTPError(415, reason="Передай исходный файл без дополнительного сжатия.")
        media_type = self.request.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if media_type and not media_type.startswith("video/") and media_type != "application/octet-stream":
            raise HTTPError(415, reason="Выбери тип тела запроса «Файл» и передай видео.")
        count = self.request.headers.get("X-Wooster-Count")
        if count is not None and (
            not re.fullmatch(r"[1-9][0-9]{0,2}", count) or int(count) > self.settings["max_frames"]
        ):
            raise HTTPError(400, reason="Укажи от 1 до 500 кадров.") from None
        self.count = int(count) if count else None
        try:
            self.interval = self.settings["parse_interval"](self.request.headers.get("X-Wooster-Interval", "2"))
        except ValueError:
            raise HTTPError(400, reason="Укажи интервал от 0,1 до 86400 секунд.") from None

        if not self.frames_bot.reserve_job():
            raise HTTPError(409, reason="Wooster уже обрабатывает другое видео.")
        self.reserved = True
        try:
            incoming_bytes = self.limit if length is None else length
            free = shutil.disk_usage(tempfile.gettempdir()).free
            if free < incoming_bytes + 128 * 1024 * 1024:
                raise HTTPError(507, reason="На сервере мало свободного места для видео.")
            self.temp = tempfile.TemporaryDirectory(prefix="wooster-share-")
            self.file = (Path(self.temp.name) / "video").open("xb")
        except OSError:
            raise HTTPError(507, reason="Не удалось открыть временное хранилище.") from None

        self.request.connection.set_max_body_size(self.limit)
        self.request.connection.set_body_timeout(600)

    def data_received(self, chunk: bytes) -> None:
        self.received += len(chunk)
        if self.received > self.limit:
            raise HTTPError(413, reason="Выбери видео размером до 600 МБ.")
        try:
            self.file.write(chunk)
        except OSError:
            raise HTTPError(507, reason="На сервере не хватило места для видео.") from None

    def put(self) -> None:
        if not self.received:
            raise HTTPError(400, reason="Команда не передала видеофайл.")
        try:
            self.file.close()
        except OSError:
            raise HTTPError(507, reason="Не удалось сохранить временный файл.") from None
        self.file = None
        app = self.settings["telegram_app"]
        app.create_task(self.frames_bot.process_shared_video(
            app.bot, self.temp, self.interval, self.count,
            intake_seconds=time.perf_counter() - self.intake_started,
        ))
        self.temp = None
        self.reserved = False
        self.set_status(202)
        self.set_header("Content-Type", "text/plain; charset=UTF-8")
        self.write("Видео получено. Wooster пришлёт кадры в чат Telegram.")

    def cleanup(self) -> None:
        try:
            try:
                if self.file is not None:
                    self.file.close()
            finally:
                if self.temp is not None:
                    self.temp.cleanup()
        except OSError as error:
            logger.warning("iPhone video upload cleanup failed (%s)", type(error).__name__)
        finally:
            self.file = self.temp = None
            if self.reserved:
                self.frames_bot.busy = False
                self.reserved = False

    def on_finish(self) -> None:
        self.cleanup()

    def on_connection_close(self) -> None:
        super().on_connection_close()
        self.cleanup()


class RemoteVideo(TelegramUserHandler):
    def get(self) -> None:
        user_id = self.current_user()
        if user_id is not None:
            job = self.settings["remote_jobs"].get(user_id)
            expired = not job or time.time() - job["created"] > 3600
            self.finish({"state": "none"} if expired else job)

    async def post(self) -> None:
        user_id = self.current_user()
        if user_id is None:
            return
        frames_bot = self.settings["frames_bot"]
        owner_id = self.settings["allowed_user"] or frames_bot.share_user
        if owner_id and owner_id != user_id:
            self.respond(403, "Загрузка по ссылке доступна владельцу бота.")
            return
        jobs = self.settings["remote_jobs"]
        now = time.time()
        previous = jobs.get(user_id)
        if previous and now - previous["created"] < 15:
            self.respond(429, "Подожди несколько секунд перед новым импортом.")
            return
        try:
            url = video_url(self.get_body_argument("url", "").strip())
            count_text = self.get_body_argument("count", "40")
            if not re.fullmatch(r"[1-9][0-9]{0,2}", count_text):
                raise ValueError
            count = int(count_text)
            if count > self.settings["max_frames"]:
                raise ValueError
        except RemoteVideoError as error:
            self.respond(400, str(error))
            return
        except ValueError:
            self.respond(400, "Укажи от 1 до 500 кадров.")
            return
        limit = self.settings["share_max_bytes"]
        if shutil.disk_usage(tempfile.gettempdir()).free < limit + 128 * 1024 * 1024:
            self.respond(507, "На сервере мало свободного места для видео.")
            return
        if not frames_bot.reserve_job():
            self.respond(409, "Wooster уже обрабатывает другое видео.")
            return
        for stale in [key for key, job in jobs.items() if now - job["created"] > 3600]:
            del jobs[stale]
        job = {"state": "download", "bytes": 0, "bytes_total": None, "count": count, "sent": 0, "created": now}
        jobs[user_id] = job
        app = self.settings["telegram_app"]
        app.create_task(frames_bot.process_remote_video(app.bot, user_id, url, limit, job))
        self.set_status(202)
        self.finish(job)



class MiniAppPage(RequestHandler):
    def get(self) -> None:
        self.set_header("Content-Type", "text/html; charset=UTF-8")
        self.set_header("Cache-Control", "no-cache")
        self.set_header("Referrer-Policy", "no-referrer")
        self.set_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self' 'unsafe-inline' https://telegram.org; "
            "style-src 'self' 'unsafe-inline'; connect-src 'self'; media-src blob:; img-src blob:; "
            "base-uri 'none'; form-action 'none'",
        )
        self.write(Path(__file__).with_name("miniapp.html").read_bytes())


def make_web_app(
    app: Application, token: str, allowed_user: int | None, album_size: int, max_frames: int,
    frames_bot: "FramesBot", share_max_bytes: int, parse_interval: Callable[[str], Fraction],
) -> WebApplication:
    data_dir = Path(os.getenv("WOOSTER_DATA_DIR", tempfile.gettempdir()))
    receipt_name = "wooster-" + sha256(token.encode()).hexdigest()[:16] + ".sqlite3"
    return WebApplication(
        [
            (r"/", Health),
            (r"/telegram", TelegramWebhook),
            (r"/app/frames", PhotoUpload),
            (r"/app/import", SharedVideoUpload),
            (r"/app/remote", RemoteVideo),
            (r"/app/assets/([^/]+)", StaticFileHandler, {"path": str(Path(__file__).with_name("assets"))}),
            (r"/app", MiniAppPage),
        ],
        telegram_app=app,
        token=token,
        webhook_secret=sha256(f"telegram-frames-webhook:{token}".encode()).hexdigest(),
        allowed_user=allowed_user,
        album_size=album_size,
        max_frames=max_frames,
        frames_bot=frames_bot,
        share_max_bytes=share_max_bytes,
        parse_interval=parse_interval,
        sending=set(),
        remote_jobs={},
        receipts=AlbumReceipts(data_dir / receipt_name),
    )


async def serve(
    app: Application, token: str, public_url: str, port: int, allowed_user: int | None,
    album_size: int, max_frames: int, frames_bot: "FramesBot", share_max_bytes: int,
    parse_interval: Callable[[str], Fraction],
) -> None:
    web_app = make_web_app(app, token, allowed_user, album_size, max_frames,
                           frames_bot, share_max_bytes, parse_interval)
    server = HTTPServer(web_app, max_body_size=MAX_REQUEST_BYTES, max_buffer_size=MAX_REQUEST_BYTES)
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stopped.set)
    async with app:
        await app.start()
        try:
            server.listen(port, address="0.0.0.0")
            await app.bot.set_webhook(
                url=f"{public_url}/telegram",
                secret_token=web_app.settings["webhook_secret"],
                allowed_updates=["message"],
                max_connections=1,
            )
            await stopped.wait()
        finally:
            server.stop()
            await server.close_all_connections()
            await app.stop()
            web_app.settings["receipts"].close()
