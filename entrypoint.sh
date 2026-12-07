#!/bin/sh
set -e

# Optional auto-update of yt-dlp on startup (set AUTO_UPDATE_YTDLP=1 if desired)
if [ "${AUTO_UPDATE_YTDLP:-0}" = "1" ]; then
    echo "[entrypoint] Updating yt-dlp..."
    pip install --no-cache-dir --user -U "yt-dlp[default]" || true
fi

# Start bgutil PO-Token HTTP server in the background (best-effort, non-fatal)
if [ "${ENABLE_BGUTIL:-1}" = "1" ] && [ -f "/opt/bgutil/server/src/main.ts" ]; then
    echo "[entrypoint] Starting bgutil PO-Token server on 127.0.0.1:4416..."
    (
        cd /opt/bgutil/server
        exec deno run -A src/main.ts --port 4416
    ) &
    BGUTIL_PID=$!
    sleep 2
    if kill -0 "$BGUTIL_PID" 2>/dev/null; then
        echo "[entrypoint] bgutil PO-Token server running (PID $BGUTIL_PID)"
    else
        echo "[entrypoint] Warning: bgutil server exited early; continuing with yt-dlp fallback"
    fi
else
    echo "[entrypoint] bgutil PO-Token server disabled (ENABLE_BGUTIL=${ENABLE_BGUTIL:-1})"
fi

PORT_TO_USE="${PORT:-7860}"
THREADS_TO_USE="${GUNICORN_THREADS:-4}"
echo "[entrypoint] Starting Gunicorn on 0.0.0.0:${PORT_TO_USE} (threads=${THREADS_TO_USE})..."
exec gunicorn \
    --bind "0.0.0.0:${PORT_TO_USE}" \
    --workers 1 \
    --threads "${THREADS_TO_USE}" \
    --timeout 300 \
    --graceful-timeout 30 \
    --access-logfile - \
    --error-logfile - \
    app:app
