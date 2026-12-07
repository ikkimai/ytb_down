"""Thread-safe asynchronous download job manager with automatic temp-disk cleanup."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from services.media_service import (
    PLATFORM_LABELS,
    detect_platform,
    download_media,
    normalize_format_and_quality,
)

JOB_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
JOBS_ROOT = Path(tempfile.gettempdir()) / "ytb_dowl_jobs"


def _get_job_ttl_seconds() -> int:
    try:
        return max(120, int(os.environ.get("JOB_TTL_SECONDS", "900")))
    except ValueError:
        return 900


def _get_max_workers() -> int:
    try:
        return max(1, min(4, int(os.environ.get("MAX_CONCURRENT_JOBS", "2"))))
    except ValueError:
        return 2


def _format_filesize(size_bytes: int) -> str:
    if not size_bytes or size_bytes <= 0:
        return ""
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.0f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


class DownloadJobManager:
    """Executes download jobs asynchronously and cleans expired temporary files."""

    def __init__(self, jobs_root: Optional[Path] = None, max_workers: Optional[int] = None) -> None:
        self.jobs_root = jobs_root or JOBS_ROOT
        self.jobs_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._executor = ThreadPoolExecutor(max_workers=max_workers or _get_max_workers(), thread_name_prefix="dl-worker")
        self._start_cleanup_thread()

    def _start_cleanup_thread(self) -> None:
        def _loop() -> None:
            while True:
                time.sleep(180)
                try:
                    self.cleanup_expired_jobs()
                except Exception:
                    pass

        t = threading.Thread(target=_loop, daemon=True, name="dl-cleanup")
        t.start()

    def create_job(self, url: str, format_type: str = "video", quality: str = "720") -> dict[str, Any]:
        fmt, q = normalize_format_and_quality(format_type, quality)
        platform = detect_platform(url)
        job_id = uuid.uuid4().hex
        now = time.time()

        job_state: dict[str, Any] = {
            "job_id": job_id,
            "url": url,
            "format": fmt,
            "quality_requested": q,
            "status": "queued",
            "progress": 0,
            "stage": "Na fila de processamento...",
            "speed": "",
            "eta": "",
            "title": "",
            "thumbnail": "",
            "duration": "",
            "platform": platform,
            "platform_label": PLATFORM_LABELS.get(platform, "Web"),
            "quality": "MP3 192 kbps" if fmt == "audio" else f"MP4 até {q}p",
            "extension": "mp3" if fmt == "audio" else "mp4",
            "filename": "",
            "filesize": 0,
            "filesize_human": "",
            "source": "",
            "error": None,
            "created_at": now,
            "updated_at": now,
            "_filepath": None,
            "_dir": self.jobs_root / job_id,
        }

        with self._lock:
            self._jobs[job_id] = job_state

        self._executor.submit(self._run_job, job_id)
        return self._public_view(job_state)

    def _update(self, job_id: str, patch: dict[str, Any]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.update(patch)
            job["updated_at"] = time.time()

    def _run_job(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            url = job["url"]
            fmt = job["format"]
            q = job["quality_requested"]
            out_dir: Path = job["_dir"]

        def _on_progress(update: dict[str, Any]) -> None:
            self._update(job_id, update)

        try:
            result = download_media(
                url=url,
                format_type=fmt,
                quality=q,
                output_dir=out_dir,
                progress_cb=_on_progress,
            )
            self._update(
                job_id,
                {
                    "status": "ready",
                    "progress": 100,
                    "stage": "Pronto para salvar!",
                    "title": result["title"],
                    "thumbnail": result["thumbnail"],
                    "duration": result["duration_string"],
                    "platform": result["platform"],
                    "platform_label": result["platform_label"],
                    "quality": result["quality_label"],
                    "extension": result["extension"],
                    "filename": result["filename"],
                    "filesize": result["filesize"],
                    "filesize_human": _format_filesize(result["filesize"]),
                    "source": result["source"],
                    "_filepath": result["filepath"],
                },
            )
        except Exception as exc:
            self._update(
                job_id,
                {
                    "status": "error",
                    "error": str(exc),
                    "stage": "Falha no processamento.",
                },
            )
            shutil.rmtree(out_dir, ignore_errors=True)

    @staticmethod
    def _public_view(job: dict[str, Any]) -> dict[str, Any]:
        ready = job["status"] == "ready" and bool(job.get("_filepath"))
        return {
            "success": job["status"] != "error",
            "job_id": job["job_id"],
            "status": job["status"],
            "ready": ready,
            "progress": job["progress"],
            "stage": job["stage"],
            "speed": job["speed"],
            "eta": job["eta"],
            "title": job["title"],
            "thumbnail": job["thumbnail"],
            "duration": job["duration"],
            "platform": job["platform"],
            "platform_label": job["platform_label"],
            "quality": job["quality"],
            "extension": job["extension"],
            "filename": job["filename"],
            "filesize": job["filesize"],
            "filesize_human": job["filesize_human"],
            "source": job["source"],
            "download_path": f"/api/download/{job['job_id']}" if ready else None,
            "error": job["error"],
        }

    def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        if not job_id or not JOB_ID_PATTERN.match(job_id):
            return None
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            return self._public_view(job)

    def get_job_file(self, job_id: str) -> Optional[tuple[Path, str]]:
        if not job_id or not JOB_ID_PATTERN.match(job_id):
            return None
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job["status"] != "ready":
                return None
            filepath: Optional[Path] = job.get("_filepath")
            filename: str = job.get("filename") or f"midia.{job.get('extension', 'mp4')}"

        if not filepath:
            return None

        resolved_root = self.jobs_root.resolve()
        resolved_file = filepath.resolve()
        if not resolved_file.is_relative_to(resolved_root) or not resolved_file.is_file():
            return None

        return resolved_file, filename

    def cleanup_expired_jobs(self, ttl_seconds: Optional[int] = None) -> int:
        ttl = ttl_seconds if ttl_seconds is not None else _get_job_ttl_seconds()
        now = time.time()
        removed = 0

        with self._lock:
            expired_ids = [
                jid
                for jid, j in self._jobs.items()
                if j["status"] in {"ready", "error"} and (now - j["updated_at"]) > ttl
            ]
            dirs_to_remove: list[Path] = []
            for jid in expired_ids:
                job = self._jobs.pop(jid)
                dirs_to_remove.append(job["_dir"])
                removed += 1

        for d in dirs_to_remove:
            shutil.rmtree(d, ignore_errors=True)

        # Also remove orphan directories left over from previous restarts
        if self.jobs_root.exists():
            for entry in self.jobs_root.iterdir():
                if entry.is_dir():
                    try:
                        age = now - entry.stat().st_mtime
                        if age > ttl and entry.name not in self._jobs:
                            shutil.rmtree(entry, ignore_errors=True)
                    except OSError:
                        pass

        return removed


_default_manager: Optional[DownloadJobManager] = None
_manager_lock = threading.Lock()


def get_job_manager() -> DownloadJobManager:
    global _default_manager
    with _manager_lock:
        if _default_manager is None:
            _default_manager = DownloadJobManager()
        return _default_manager
