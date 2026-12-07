"""Central facade for media inspection and asynchronous downloads."""

from __future__ import annotations

from services.job_manager import get_job_manager
from services.media_service import (
    detect_platform,
    extract_media_info,
    get_system_capabilities,
)
from services.security import validate_media_url


def inspect_media(url: str) -> dict:
    clean_url = validate_media_url(url)
    return extract_media_info(clean_url)


def start_download_job(url: str, format_type: str = "video", quality: str = "720") -> dict:
    clean_url = validate_media_url(url)
    return get_job_manager().create_job(clean_url, format_type=format_type, quality=quality)


def get_download_job(job_id: str) -> dict | None:
    return get_job_manager().get_job(job_id)


def get_download_file(job_id: str):
    return get_job_manager().get_job_file(job_id)


__all__ = [
    "detect_platform",
    "get_download_file",
    "get_download_job",
    "get_system_capabilities",
    "inspect_media",
    "start_download_job",
]
