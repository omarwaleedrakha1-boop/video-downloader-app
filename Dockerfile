FROM python:3.12-slim

# ffmpeg is needed to merge separate video+audio streams and to make mp3 files
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py netguard.py sitecustomize.py ./
COPY static ./static

# Files land here; on most free hosts this disk is wiped on redeploy/restart
ENV DOWNLOAD_DIR=/data \
    PORT=8000 \
    MAX_CONCURRENT_JOBS=1 \
    MAX_FILESIZE_MB=120 \
    JOB_TTL_SECONDS=1800
RUN mkdir -p /data && useradd -m appuser && chown -R appuser /data /app
# ACCESS_PASSPHRASE must be supplied at run time (12+ characters) or the app
# refuses to start, so a deployed instance is never open to the world.
USER appuser

EXPOSE 8000
CMD ["python3", "app.py"]
