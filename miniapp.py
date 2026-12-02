import asyncio
import hmac
import json
import logging
import signal
import time
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qsl

from telegram import InputFile, InputMediaPhoto, Update
from telegram.error import RetryAfter, TelegramError
from telegram.ext import Application
from tornado.httpserver import HTTPServer
from tornado.web import Application as WebApplication
from tornado.web import RequestHandler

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


class PhotoUpload(RequestHandler):
    def respond(self, status: int, error: str, **values: object) -> None:
        self.set_status(status)
        self.finish({"error": error, **values})

    async def post(self) -> None:
        user_id = authenticated_user(self.request.headers.get("X-Telegram-Init-Data", ""), self.settings["token"])
        if user_id is None:
            self.respond(401, "Открой заново кнопку в чате Telegram.")
            return
        allowed_user = self.settings["allowed_user"]
        if allowed_user is not None and user_id != allowed_user:
            self.respond(403, "Этот бот настроен для личного пользования.")
            return

        frames = self.request.files.get("frame", [])
        if not 1 <= len(frames) <= self.settings["album_size"] or any(
            len(frame.body) > MAX_PHOTO_BYTES
            or not frame.body.startswith(b"\xff\xd8\xff")
            or not frame.body.endswith(b"\xff\xd9")
            for frame in frames
        ):
            self.respond(400, "Не удалось прочитать фотографии.")
            return
        try:
            first = int(self.get_body_argument("first", ""))
            total = int(self.get_body_argument("total", ""))
        except ValueError:
            self.respond(400, "Не удалось определить номера кадров.")
            return
        last = first + len(frames) - 1
        if not 1 <= first <= last <= total <= self.settings["max_frames"]:
            self.respond(400, "Не удалось определить номера кадров.")
            return

        sending = self.settings["sending"]
        if user_id in sending:
            self.respond(429, "Предыдущий альбом ещё отправляется.", retry_after=2)
            return
        sending.add(user_id)
        try:
            bot = self.settings["telegram_app"].bot
            photos = [
                InputFile(frame.body, filename=f"frame_{index:05d}.jpg", attach=len(frames) > 1)
                for index, frame in enumerate(frames, start=first)
            ]
            if len(photos) == 1:
                await bot.send_photo(user_id, photos[0], caption=f"Кадр {first} из {total}.",
                                     disable_notification=True, write_timeout=25, read_timeout=25)
            else:
                caption = f"Кадры {first}–{last} из {total}."
                media = [InputMediaPhoto(photos[0], caption=caption)]
                media.extend(InputMediaPhoto(photo) for photo in photos[1:])
                await bot.send_media_group(user_id, media, disable_notification=True,
                                           write_timeout=25, read_timeout=25)
        except RetryAfter as error:
            delay = error.retry_after
            self.respond(429, "Telegram просит подождать.",
                         retry_after=delay if isinstance(delay, int) else delay.total_seconds())
            return
        except TelegramError as error:
            logger.warning("Mini App photo upload failed (%s)", type(error).__name__)
            self.respond(502, "Telegram не подтвердил отправку. Проверь последние кадры в чате.")
            return
        finally:
            sending.remove(user_id)
        self.finish({"sent": len(photos)})


class Health(RequestHandler):
    def get(self) -> None:
        self.write("OK")


class MiniAppPage(RequestHandler):
    def get(self) -> None:
        self.set_header("Content-Type", "text/html; charset=UTF-8")
        self.set_header("Cache-Control", "no-cache")
        self.set_header("Referrer-Policy", "no-referrer")
        self.set_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline' https://telegram.org; "
            "style-src 'unsafe-inline'; connect-src 'self'; media-src blob:; img-src blob:; "
            "base-uri 'none'; form-action 'none'",
        )
        self.write(Path(__file__).with_name("miniapp.html").read_bytes())


def make_web_app(
    app: Application, token: str, allowed_user: int | None, album_size: int, max_frames: int
) -> WebApplication:
    return WebApplication(
        [
            (r"/", Health),
            (r"/telegram", TelegramWebhook),
            (r"/app/frames", PhotoUpload),
            (r"/app", MiniAppPage),
        ],
        telegram_app=app,
        token=token,
        webhook_secret=sha256(f"telegram-frames-webhook:{token}".encode()).hexdigest(),
        allowed_user=allowed_user,
        album_size=album_size,
        max_frames=max_frames,
        sending=set(),
    )


async def serve(
    app: Application, token: str, public_url: str, port: int, allowed_user: int | None, album_size: int, max_frames: int
) -> None:
    web_app = make_web_app(app, token, allowed_user, album_size, max_frames)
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
