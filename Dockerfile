FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chmod=644 bot.py miniapp.py job_store.py remote_video.py miniapp.html ./

COPY assets/ ./assets/

USER 65534:65534
CMD ["python", "-u", "bot.py"]
