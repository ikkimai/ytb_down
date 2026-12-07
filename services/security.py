"""Security, URL validation (SSRF protection), filename sanitization, cookie loading, and rate limiting."""

from __future__ import annotations

import base64
import ipaddress
import os
import re
import socket
import tempfile
import threading
import time
import unicodedata
from collections import defaultdict, deque
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

ALLOWED_SCHEMES = {"http", "https"}
BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
}

_COOKIE_LOCK = threading.Lock()
_PREPARED_COOKIES: dict[str, Optional[str]] = {}


def _is_forbidden_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_media_url(url: str, resolve_dns: bool = True) -> str:
    """Validate and normalize a user-submitted media URL against SSRF and invalid schemes.

    Raises ValueError with a user-friendly Portuguese message when invalid.
    """
    if not url or not isinstance(url, str):
        raise ValueError("Por favor, forneça o link do vídeo.")

    cleaned = url.strip()
    if len(cleaned) > 2048:
        raise ValueError("O link fornecido é muito longo.")

    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise ValueError("O link contém caracteres inválidos.")

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise ValueError("URL inválida. Use um link começando com http:// ou https://.")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ValueError("URL inválida: domínio não encontrado.")

    if hostname in BLOCKED_HOSTNAMES or hostname.endswith(".local") or hostname.endswith(".internal"):
        raise ValueError("Endereço não permitido.")

    # Direct IP literal check
    try:
        ipaddress.ip_address(hostname)
        if _is_forbidden_ip(hostname):
            raise ValueError("Endereços de rede privada ou local não são permitidos.")
    except ValueError as exc:
        if "não são permitidos" in str(exc):
            raise
        # Not an IP literal; proceed to optional DNS check
        if "." not in hostname:
            raise ValueError("Domínio inválido.")

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
            for info in infos:
                resolved_ip = info[4][0]
                if _is_forbidden_ip(resolved_ip):
                    raise ValueError("O destino do link resolve para um endereço não permitido.")
        except socket.gaierror:
            raise ValueError("Não foi possível encontrar o domínio informado. Verifique o link.")

    return cleaned


def sanitize_filename(title: str, extension: str = "mp4", max_length: int = 90) -> str:
    """Create a safe cross-platform filename for HTTP Content-Disposition downloads."""
    raw_title = (title or "midia").strip()
    normalized = unicodedata.normalize("NFKD", raw_title)
    ascii_safe = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9_ -]+", " ", ascii_safe)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-_")
    if not cleaned:
        cleaned = "midia"
    cleaned = cleaned[:max_length].strip(" .-_") or "midia"

    clean_ext = re.sub(r"[^A-Za-z0-9]+", "", (extension or "mp4").lower()) or "mp4"
    return f"{cleaned}.{clean_ext}"


def get_client_ip(headers: dict, remote_addr: Optional[str]) -> str:
    """Extract the originating client IP behind reverse proxies (HF Spaces / Render / Vercel)."""
    forwarded = headers.get("X-Forwarded-For") or headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    real_ip = headers.get("X-Real-IP") or headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    return remote_addr or "unknown"


class InMemoryRateLimiter:
    """Thread-safe sliding-window per-IP rate limiter."""

    def __init__(self, max_requests: int, window_seconds: int = 60) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(1, int(window_seconds))
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def is_allowed(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - bucket[0])) + 1)
                return False, retry_after

            bucket.append(now)
            # Periodic pruning of idle keys to bound memory
            if len(self._hits) > 2000:
                stale = [k for k, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
                for k in stale:
                    del self._hits[k]
            return True, 0


def prepare_cookies_file(platform: str) -> Optional[str]:
    """Decode and cache a Netscape cookies file from environment variables safely (0600).

    Supported env vars:
      - YOUTUBE_COOKIES_B64 / YOUTUBE_COOKIES
      - INSTAGRAM_COOKIES_B64 / INSTAGRAM_COOKIES
    Also falls back to local `cookies.txt` (YouTube) or `instagram_cookies.txt` if present.
    """
    key = platform.lower().strip()
    with _COOKIE_LOCK:
        if key in _PREPARED_COOKIES:
            existing = _PREPARED_COOKIES[key]
            if existing and os.path.exists(existing):
                return existing

        env_prefix = "YOUTUBE" if key == "youtube" else "INSTAGRAM" if key == "instagram" else key.upper()
        raw_b64 = os.environ.get(f"{env_prefix}_COOKIES_B64", "").strip()
        raw_text = os.environ.get(f"{env_prefix}_COOKIES", "").strip()

        cookie_content: Optional[str] = None
        if raw_b64:
            try:
                cookie_content = base64.b64decode(raw_b64).decode("utf-8")
            except Exception:
                cookie_content = None
        elif raw_text:
            cookie_content = raw_text

        if cookie_content:
            cookies_dir = Path(tempfile.gettempdir()) / "ytb_dowl_cookies"
            cookies_dir.mkdir(parents=True, exist_ok=True)
            target = cookies_dir / f"{key}_cookies.txt"
            target.write_text(cookie_content, encoding="utf-8")
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
            _PREPARED_COOKIES[key] = str(target)
            return str(target)

        # Optional local file fallback (never committed to git)
        project_root = Path(__file__).resolve().parent.parent
        local_name = "cookies.txt" if key == "youtube" else f"{key}_cookies.txt"
        local_path = project_root / local_name
        if local_path.exists():
            _PREPARED_COOKIES[key] = str(local_path)
            return str(local_path)

        _PREPARED_COOKIES[key] = None
        return None


def reset_cookies_cache() -> None:
    """Reset cached cookie file paths (useful for tests)."""
    with _COOKIE_LOCK:
        _PREPARED_COOKIES.clear()
