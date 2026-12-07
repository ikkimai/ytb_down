FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DENO_INSTALL=/usr/local \
    DENO_DIR=/opt/deno-cache \
    PORT=7860 \
    BGUTIL_BASE_URL=http://127.0.0.1:4416

# System dependencies: ffmpeg (muxing + MP3), curl/unzip/git (Deno + bgutil), ca-certificates
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    unzip \
    git \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install Deno globally for yt-dlp EJS JS-challenge solver + bgutil PO-Token HTTP server
RUN curl -fsSL https://deno.land/install.sh | sh \
    && deno --version

# Install bgutil-ytdlp-pot-provider Deno HTTP server in /opt/bgutil
RUN mkdir -p /opt/deno-cache /opt/bgutil \
    && git clone --depth 1 https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git /opt/bgutil \
    && cd /opt/bgutil/server \
    && (deno install --allow-scripts=npm:canvas --frozen || deno install || true)

WORKDIR /app

# Install Python dependencies (yt-dlp[default] bundles EJS scripts + bgutil plugin)
COPY requirements-docker.txt ./
RUN pip install --no-cache-dir -U pip \
    && pip install --no-cache-dir -r requirements-docker.txt

# Copy application source
COPY app.py downloader_engine.py entrypoint.sh ./
COPY services ./services
COPY templates ./templates

# Ensure LF endings and executable entrypoint (safe even if checked out on Windows)
RUN sed -i 's/\r$//' /app/entrypoint.sh \
    && chmod +x /app/entrypoint.sh

# Create non-root user UID 1000 (required by Hugging Face Spaces and good Docker practice)
RUN useradd -m -u 1000 appuser \
    && mkdir -p /tmp/ytb_dowl_jobs /tmp/ytb_dowl_cookies \
    && chown -R appuser:appuser /app /opt/deno-cache /opt/bgutil /tmp/ytb_dowl_jobs /tmp/ytb_dowl_cookies

USER appuser

EXPOSE 7860

ENTRYPOINT ["/app/entrypoint.sh"]
