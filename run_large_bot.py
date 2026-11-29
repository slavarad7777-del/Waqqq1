import asyncio
import os
import signal
import socket
import subprocess
import sys
import time

from telegram import Bot
from telegram.error import TelegramError

API_HOST = "127.0.0.1"
API_PORT = 8081


async def leave_cloud_api() -> None:
    async with Bot(os.environ["TELEGRAM_BOT_TOKEN"]) as bot:
        await bot.log_out()
    print("Бот вышел из облачного Bot API.")


def listen_for_shutdown(signum: int, frame: object) -> None:
    raise SystemExit(0)


def stop_process(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main() -> None:
    if not os.getenv("TELEGRAM_BOT_TOKEN"):
        raise SystemExit("Задай TELEGRAM_BOT_TOKEN.")
    if sys.argv[1:] == ["--logout-cloud"]:
        try:
            asyncio.run(leave_cloud_api())
        except TelegramError as error:
            raise SystemExit(f"Не удалось выйти из облачного API ({type(error).__name__}).") from None
        return

    for key in ("TELEGRAM_API_ID", "TELEGRAM_API_HASH"):
        if not os.getenv(key):
            raise SystemExit(f"Задай {key}.")

    signal.signal(signal.SIGTERM, listen_for_shutdown)
    signal.signal(signal.SIGINT, listen_for_shutdown)
    server = subprocess.Popen([
        "telegram-bot-api",
        "--local",
        f"--http-ip-address={API_HOST}",
        f"--http-port={API_PORT}",
        "--dir=/var/lib/telegram-bot-api",
        "--temp-dir=/tmp/telegram-bot-api",
        "--verbosity=1",
    ])
    app = None
    try:
        deadline = time.monotonic() + 20
        while server.poll() is None and time.monotonic() < deadline:
            try:
                with socket.create_connection((API_HOST, API_PORT), timeout=1):
                    break
            except OSError:
                time.sleep(0.25)
        else:
            raise SystemExit("Локальный Telegram Bot API не запустился.")

        app = subprocess.Popen([sys.executable, "-u", "bot.py"])
        while app.poll() is None and server.poll() is None:
            time.sleep(0.5)
        if server.returncode is not None:
            raise SystemExit("Локальный Telegram Bot API завершился.")
        raise SystemExit(app.returncode)
    finally:
        if app is not None:
            stop_process(app)
        stop_process(server)


if __name__ == "__main__":
    main()
