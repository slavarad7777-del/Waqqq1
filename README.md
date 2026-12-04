# Telegram-бот для кадров из видео

Пришли боту видео или видеофайл. В обычном чате на Render бот может скачать файлы до 20 МБ. Для более крупных видео на Render есть кнопка «Выбрать большое видео». При запуске вместе с локальным Telegram Bot API в чат можно отправлять файлы до 2 ГБ. В ответ на вопрос об интервале отправь число в секундах, например `2` или `0,5`. Отсчёт начинается с начала видео. При интервале в 2 секунды бот сохранит кадры на отметках 0, 2, 4 и далее до конца ролика.

Кадры приходят фотографиями прямо в чат с ботом. Если кадров несколько, бот объединяет их в альбомы по 10 фотографий. Последний альбом может быть меньше. За один раз можно получить до 500 кадров. Изображения со стороной длиннее 1920 пикселей уменьшаются с сохранением пропорций.

## Создание бота в Telegram

1. Открой [@BotFather](https://t.me/BotFather) и отправь `/newbot`.
2. Укажи имя и уникальный username с окончанием `bot`.
3. Сохрани токен из ответа. Вводи его только в настройках своего хостинга или на устройстве, на котором запускаешь бота.

## Большие видео с телефона через бесплатный Render

Мини-приложение открывается кнопкой в чате с ботом. Оно берёт кадры из файла на телефоне и отправляет на сервер только фотографии, поэтому размер исходного видео не ограничен 20 МБ. Нужен токен BotFather. Поддержка форматов зависит от телефона, начни с MP4 (H.264).

1. Распакуй архив. Через **Add file → Upload files** в GitHub загрузи в корень репозитория `bot.py`, `requirements.txt`, `Dockerfile`, `miniapp.py` и `miniapp.html`. Если сервис Render уже создан, подтверди коммит и дождись обновления. Если запускаешь с нуля, загрузи ещё и `render.yaml`, затем выбери **New → Blueprint** в Render и подключи репозиторий. [Развёртывание Blueprint](https://render.com/docs/infrastructure-as-code).
2. В Render в сервисе **Web Service** должен быть выбран тариф **Free** и задан `TELEGRAM_BOT_TOKEN`. По желанию для личного доступа отправь боту `/id` и добавь число из ответа в переменную `TELEGRAM_USER_ID`. [Переменные Render](https://render.com/docs/configure-environment-variables).
3. Когда сервис запустится, отправь боту `/start` и нажми **«Выбрать большое видео»**. Выбери ролик из «Файлов» или медиатеки телефона, укажи интервал и нажми **«Отправить кадры»**. Держи мини-приложение открытым до завершения. Уже отправленные фотографии появятся в том же чате.
4. Когда появится число отправленных фотографий, нажми **«Вернуться в чат»**. За один запуск можно получить до 500 кадров.

Для **импорта по ссылке** открой Mini App в Telegram, затем «Из Telegram» → «Импорт по прямой ссылке». Поддерживается до 600 000 000 байт по прямой HTTPS-ссылке Cloudflare R2, в том числе подписанной. Для другого доверенного хранилища укажи его точное имя хоста в `WOOSTER_VIDEO_HOSTS` через запятую. Сервер принимает ответ 200 с содержимым видео без перенаправления. Обычная ссылка на пост Telegram для этого режима не подходит. Подписанную ссылку считай секретной до истечения её срока.

В Mini App можно продолжить отправку выбранных кадров после повторного открытия, пока iOS хранит локальное состояние задачи. При прямой отправке может понадобиться заново выбрать тот же исходник. Сервер хранит подтверждённые альбомы в SQLite. При наличии постоянного диска укажи его каталог в `WOOSTER_DATA_DIR`, чтобы журнал переживал замену контейнера. В iOS-команде можно указать заголовок `X-Wooster-Count: 40`, если нужны ровно 40 кадров вместо отбора по интервалу.

Render приостанавливает бесплатный сервис после 15 минут простоя. Первый ответ после паузы может занять около минуты. [Лимиты бесплатного тарифа](https://render.com/docs/free).

## Видео до 2 ГБ без компьютера через Northflank

Northflank Developer Sandbox позволяет запустить Docker-контейнер на бесплатном тарифе. В контейнере будут работать бот и локальный Telegram Bot API. Для настройки достаточно браузера телефона. В документации Northflank указано, что для создания ресурсов может понадобиться подтверждение платёжного метода. Выбери **Developer Sandbox** и проверь цену в панели перед созданием сервиса. [Тариф](https://northflank.com/pricing), [платёжный метод](https://northflank.com/docs/v1/application/billing/pricing-on-northflank).

1. В своём репозитории GitHub замени `bot.py` и `requirements.txt` версиями из этого архива. Добавь `Dockerfile.northflank`, `run_large_bot.py` и `.dockerignore` из архива. Загрузи их в корень репозитория. Если браузер не даёт выбрать файл с точкой в начале, создай `.dockerignore` через **Add file → Create new file** и скопируй его содержимое из архива.
2. Получи `api_id` и `api_hash` в **API development tools** на сайте Telegram. Это отдельные параметры приложения. [Настройки API Telegram](https://my.telegram.org/apps).
3. В Northflank создай проект **Developer Sandbox**, затем **Combined Service**. Подключи репозиторий и нужную ветку. Выбери Dockerfile, укажи `/Dockerfile.northflank`, а для контекста сборки оставь `/`. Используй один экземпляр. Если панель предлагает добавить порты 8081 или 8082, убери их из списка. [Запуск из GitHub](https://northflank.com/docs/v1/application/getting-started/build-and-deploy-your-code).
4. В **Runtime variables** укажи `TELEGRAM_BOT_TOKEN`, `TELEGRAM_API_ID` и `TELEGRAM_API_HASH`. Для личного режима можешь также скопировать `TELEGRAM_USER_ID` из Render.
5. Если этот токен уже использовался с облачным Bot API, сначала задай в **Advanced → Docker CMD override** команду `sleep 86400` и создай сервис. Дождись запущенного контейнера, приостанови старый сервис Render и открой **Shell** нового контейнера. Выполни:

   ```sh
   /opt/venv/bin/python /app/run_large_bot.py --logout-cloud
   ```

   После сообщения об успешном выходе убери **Docker CMD override**, чтобы запустить бота. Telegram позволяет сразу перейти на локальный API, а вернуться на облачный можно через 10 минут. Для токена, который ещё ни разу не подключался к облачному API, оставь **Docker CMD override** пустым с самого начала. [Консоль в браузере](https://northflank.com/docs/v1/application/run/access-running-containers-locally), [метод logOut](https://core.telegram.org/bots/api#logout).
6. В Telegram отправь `/start`. Бот должен написать, что принимает видео до **2 ГБ**. Пришли видео чуть больше 20 МБ и задай интервал. Бот вернёт кадры фотографиями в тот же чат.

## Видео до 2 ГБ на своём компьютере

Бесплатный Render использует облачный Telegram Bot API, который скачивает только файлы до 20 МБ. Для видео большего размера запусти бота и локальный Telegram Bot API вместе через Docker Compose на компьютере, который может оставаться включённым. Бот по-прежнему принимает видео и возвращает фотографии в Telegram. [Локальный Bot API](https://core.telegram.org/bots/api#using-a-local-bot-api-server).

1. Установи Docker с Compose и распакуй архив.
2. Получи `api_id` и `api_hash` в разделе **API development tools** на сайте Telegram. [Настройки API](https://my.telegram.org/apps).
3. Создай рядом с `compose.yaml` файл `.env`. Укажи в нём свои значения. Для личного режима можно добавить `TELEGRAM_USER_ID`.

   ```dotenv
   TELEGRAM_BOT_TOKEN=токен_от_BotFather
   TELEGRAM_API_ID=твой_api_id
   TELEGRAM_API_HASH=твой_api_hash
   ```

4. Собери контейнер бота из папки проекта.

   ```bash
   docker compose build bot
   ```

5. Перед переходом останови прежний сервис Render, если он запущен. Один раз выполни команду выхода из облачного Bot API. После неё бот сможет сразу подключиться к локальному серверу. Возврат к облачному API будет недоступен в течение 10 минут. [Метод logOut](https://core.telegram.org/bots/api#logout).

   ```bash
   docker compose run --rm --no-deps bot python -c 'import asyncio, os; from telegram import Bot; print(asyncio.run(Bot(os.environ["TELEGRAM_BOT_TOKEN"]).log_out()))'
   ```

6. Запусти оба сервиса и проверь `/start` в Telegram.

   ```bash
   docker compose up -d
   docker compose logs -f bot
   ```

Для уже запущенного сервиса Render достаточно заменить `bot.py` в репозитории, чтобы получить фото в чат. Поддержка входящих файлов до 2 ГБ включается при запуске через Docker Compose.

## Видео больше 500 МБ с телефона через GitHub Codespaces

В этом режиме бот принимает видео до **2 ГБ**. Он присылает до **500 фотографий** на одно видео, альбомами до 10 фото в тот же чат Telegram. Бот работает, пока запущен Codespace. На GitHub Free доступно до 60 часов в месяц на двухъядерной машине. [Квота GitHub](https://docs.github.com/en/billing/concepts/product-billing/github-codespaces#free-quota).

### Файлы и секреты

1. Распакуй архив. Открой репозиторий в Safari. Через **Add file → Upload files** загрузи в его корень `bot.py`, `Dockerfile`, `requirements.txt` и `compose.yaml`, заменив прежние версии этих файлов. Нажми **Commit changes**.
2. Открой **API development tools** и получи `api_id` и `api_hash`. Токен бота бери из чата с BotFather. [Настройки API Telegram](https://my.telegram.org/apps).
3. В настройках GitHub Codespaces нажми **New secret** и добавь каждый секрет отдельно. В **Repository access** для каждого выбери репозиторий бота. Если Codespace открыт, останови и снова запусти его, чтобы он получил секреты. [Настройки Codespaces](https://github.com/settings/codespaces).

   | Name | Value |
   | --- | --- |
   | `TELEGRAM_BOT_TOKEN` | Токен BotFather |
   | `TELEGRAM_API_ID` | Число `api_id` |
   | `TELEGRAM_API_HASH` | Значение `api_hash` |

### Терминал и запуск

1. В репозитории нажми **Code → Codespaces → Create codespace on main** или открой существующий Codespace. В редакторе открой меню **☰ → Terminal → New Terminal**. На телефоне при необходимости включи версию сайта для компьютера. [Создание Codespace](https://docs.github.com/en/codespaces/developing-in-a-codespace/creating-a-codespace-for-a-repository).
2. Если Codespace уже был создан до загрузки новых файлов, обнови код командой `git pull --ff-only`. Затем собери контейнер.

   ```bash
   docker compose build bot
   ```

3. Если этот токен уже использовался на Render и бот ещё работает там, приостанови сервис Render. Если токен уже использовался на Render, один раз перед переводом в Codespaces выполни команду ниже. Дождись `True`. При следующих запусках Codespace повторять эту команду не нужно. [Переход на локальный Bot API](https://core.telegram.org/bots/api#logout).

   ```bash
   docker compose run --rm --no-deps bot python -c 'import asyncio, os; from telegram import Bot; print(asyncio.run(Bot(os.environ["TELEGRAM_BOT_TOKEN"]).log_out()))'
   ```

4. Запусти бота.

   ```bash
   docker compose up -d
   ```

### Отправка большого видео

В Telegram отправь своему боту `/start`. В ответе должно быть **«до 2 ГБ»**. Нажми **скрепка → Файл** и выбери исходное видео размером от 500 МБ до 2 ГБ. Когда бот спросит интервал, отправь его в секундах, например `5`. Для часового видео интервал `10` даст примерно 360 кадров.

Оставь Codespace запущенным, пока бот скачивает видео и присылает кадры. Если бот не отвечает, выполни `docker compose logs --tail=40 bot telegram-api` в терминале Codespace. После обработки останови Codespace. Для следующего сеанса возобнови Codespace и выполни `docker compose up -d`. [Управление Codespaces](https://github.com/codespaces).

## Запуск на Android без облачного хостинга

Сохрани `telegram-frame-bot.zip` в папку «Загрузки». Установи Termux и выполни команды ниже. Когда Android запросит доступ к файлам, разреши его. Бот отвечает, пока Termux и процесс Python работают. [Установка Termux](https://github.com/termux/termux-app#installation).

```bash
pkg update
pkg install python python-pip ffmpeg unzip
termux-setup-storage
mkdir -p ~/telegram-frame-bot
unzip ~/storage/downloads/telegram-frame-bot.zip -d ~/telegram-frame-bot
cd ~/telegram-frame-bot
python -m pip install -r requirements.txt
printf 'Токен бота: '
read -rs TELEGRAM_BOT_TOKEN
printf '\n'
export TELEGRAM_BOT_TOKEN
python bot.py
```

## Запуск на компьютере

Установи Python 3.10+ и FFmpeg. В папке с файлами бота запусти следующие команды в Linux или macOS.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
printf 'Токен бота: '
read -rs TELEGRAM_BOT_TOKEN
printf '\n'
export TELEGRAM_BOT_TOKEN
python bot.py
```

Можно также собрать контейнер, предварительно задав `TELEGRAM_BOT_TOKEN` в окружении. Для личного режима передай контейнеру и переменную `TELEGRAM_USER_ID`.

```bash
docker build -t telegram-frame-bot .
docker run --rm -e TELEGRAM_BOT_TOKEN -e TELEGRAM_USER_ID telegram-frame-bot
```
