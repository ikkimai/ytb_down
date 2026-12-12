"""Universal media extraction and download engine powered by yt-dlp, Deno, bgutil PO-Token, and FFmpeg."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import requests
import yt_dlp

from services.security import prepare_cookies_file, sanitize_filename

VALID_QUALITIES = {"1080", "720", "480"}
VALID_FORMATS = {"video", "audio"}

PLATFORM_LABELS = {
    "youtube": "YouTube",
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "twitter": "X / Twitter",
    "facebook": "Facebook",
    "other": "Web",
}

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Safari/537.36"
)


def get_max_duration_seconds() -> int:
    try:
        return max(60, int(os.environ.get("MAX_DURATION_SECONDS", "7200")))
    except ValueError:
        return 7200


def get_max_filesize_bytes() -> int:
    try:
        mb = max(25, int(os.environ.get("MAX_FILESIZE_MB", "500")))
    except ValueError:
        mb = 500
    return mb * 1024 * 1024


def get_bgutil_base_url() -> str:
    return os.environ.get("BGUTIL_BASE_URL", "http://127.0.0.1:4416").strip().rstrip("/")


def has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def has_deno() -> bool:
    return shutil.which("deno") is not None


def is_bgutil_reachable(timeout: float = 0.6) -> bool:
    base_url = get_bgutil_base_url()
    if not base_url:
        return False
    for path in ("/ping", "/"):
        try:
            res = requests.get(f"{base_url}{path}", timeout=timeout)
            if res.status_code < 500:
                return True
        except Exception:
            continue
    return False


def get_system_capabilities() -> dict[str, Any]:
    """Return non-sensitive diagnostic capabilities for /api/health."""
    return {
        "yt_dlp_version": getattr(yt_dlp.version, "__version__", "unknown"),
        "ffmpeg": has_ffmpeg(),
        "deno": has_deno(),
        "bgutil_pot": is_bgutil_reachable(),
        "youtube_cookies_configured": bool(prepare_cookies_file("youtube")),
        "instagram_cookies_configured": bool(prepare_cookies_file("instagram")),
        "proxy_configured": bool(os.environ.get("PROXY_URL", "").strip()),
        "cobalt_fallback_configured": bool(os.environ.get("COBALT_API_URL", "").strip()),
        "max_duration_seconds": get_max_duration_seconds(),
        "max_filesize_mb": get_max_filesize_bytes() // (1024 * 1024),
    }


def detect_platform(url: str) -> str:
    """Detect source platform strictly from the URL hostname without mutating the URL."""
    hostname = (urlparse(url).hostname or "").lower()
    if hostname.startswith("www."):
        hostname = hostname[4:]

    if hostname == "youtu.be" or hostname == "youtube.com" or hostname.endswith(".youtube.com"):
        return "youtube"
    if hostname == "instagram.com" or hostname.endswith(".instagram.com") or hostname == "instagr.am":
        return "instagram"
    if hostname == "tiktok.com" or hostname.endswith(".tiktok.com"):
        return "tiktok"
    if hostname in {"x.com", "twitter.com", "t.co"} or hostname.endswith(".twitter.com") or hostname.endswith(".x.com"):
        return "twitter"
    if hostname in {"facebook.com", "fb.watch", "fb.com"} or hostname.endswith(".facebook.com"):
        return "facebook"
    return "other"


def normalize_format_and_quality(format_type: str, quality: str) -> tuple[str, str]:
    fmt = (format_type or "video").strip().lower()
    if fmt not in VALID_FORMATS:
        fmt = "video"

    q = (quality or "720").strip().lower().replace("p", "")
    if q not in VALID_QUALITIES:
        q = "720"
    return fmt, q


def build_format_selector(format_type: str, quality: str, ffmpeg_available: Optional[bool] = None) -> dict[str, Any]:
    """Return yt-dlp format selector, postprocessors, merge format, and expected extension."""
    fmt, q = normalize_format_and_quality(format_type, quality)
    use_ffmpeg = has_ffmpeg() if ffmpeg_available is None else ffmpeg_available

    if fmt == "audio":
        if use_ffmpeg:
            return {
                "format": "bestaudio[acodec!=none]/best[acodec!=none]/bestaudio/best",
                "postprocessors": [],
                "convert_to_mp3": True,
                "merge_output_format": None,
                "expected_ext": "mp3",
                "quality_label": "MP3 192 kbps",
            }
        return {
            "format": "bestaudio[ext=m4a]/bestaudio[acodec!=none]/bestaudio/best",
            "postprocessors": [],
            "convert_to_mp3": False,
            "merge_output_format": None,
            "expected_ext": "m4a",
            "quality_label": "Áudio M4A",
        }

    height = int(q)
    if use_ffmpeg:
        selector = (
            f"bestvideo[height<={height}][vcodec^=avc1][ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo[height<={height}]+bestaudio/"
            f"best[height<={height}][ext=mp4]/"
            f"best[height<={height}]/best"
        )
        return {
            "format": selector,
            "postprocessors": [],
            "convert_to_mp3": False,
            "merge_output_format": "mp4",
            "expected_ext": "mp4",
            "quality_label": f"MP4 até {height}p",
        }

    return {
        "format": f"best[height<={height}][ext=mp4]/best[height<={height}]/best",
        "postprocessors": [],
        "convert_to_mp3": False,
        "merge_output_format": None,
        "expected_ext": "mp4",
        "quality_label": f"MP4 até {height}p",
    }


def _format_duration(seconds: Optional[float | int]) -> str:
    if not seconds or seconds <= 0:
        return "—"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def _build_ytdlp_opts(
    platform: str,
    strategy: str = "default",
    output_template: Optional[str] = None,
    format_spec: Optional[dict[str, Any]] = None,
    progress_hooks: Optional[list[Callable]] = None,
    postprocessor_hooks: Optional[list[Callable]] = None,
) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 25,
        "retries": 3,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 4,
        "max_filesize": get_max_filesize_bytes(),
        "geo_bypass": True,
    }

    # Avoid overriding YouTube per-client User-Agent (e.g. android_vr requires its native UA)
    if platform != "youtube":
        opts["http_headers"] = {"User-Agent": DEFAULT_USER_AGENT}

    proxy_url = os.environ.get("PROXY_URL", "").strip()
    if proxy_url:
        opts["proxy"] = proxy_url

    if output_template:
        opts["outtmpl"] = output_template
    else:
        opts["skip_download"] = True

    if format_spec:
        opts["format"] = format_spec["format"]
        if format_spec.get("merge_output_format"):
            opts["merge_output_format"] = format_spec["merge_output_format"]
        if format_spec.get("postprocessors"):
            opts["postprocessors"] = format_spec["postprocessors"]

    if progress_hooks:
        opts["progress_hooks"] = progress_hooks
    if postprocessor_hooks:
        opts["postprocessor_hooks"] = postprocessor_hooks

    extractor_args: dict[str, dict[str, list[str]]] = {}

    if platform == "youtube":
        if not has_deno() and shutil.which("node") is not None:
            opts["js_runtimes"] = {"node": {}}

        bgutil_enabled = os.environ.get("ENABLE_BGUTIL", "1").strip() != "0"
        bgutil_url = get_bgutil_base_url()
        if bgutil_enabled and bgutil_url:
            extractor_args["youtubepot-bgutilhttp"] = {"base_url": [bgutil_url]}

        yt_cookies = prepare_cookies_file("youtube")

        if strategy == "cookies":
            if yt_cookies:
                opts["cookiefile"] = yt_cookies
        elif strategy == "mweb_cookies":
            extractor_args["youtube"] = {"player_client": ["mweb"]}
            if yt_cookies:
                opts["cookiefile"] = yt_cookies
        elif strategy == "mweb":
            extractor_args["youtube"] = {"player_client": ["mweb"]}
        elif strategy == "tv_embedded":
            extractor_args["youtube"] = {"player_client": ["tv_embedded", "web_embedded"]}
        elif strategy == "android_vr":
            extractor_args["youtube"] = {"player_client": ["android_vr"]}
            if yt_cookies:
                opts["cookiefile"] = yt_cookies

    elif platform == "instagram":
        ig_cookies = prepare_cookies_file("instagram")
        if ig_cookies:
            opts["cookiefile"] = ig_cookies

    if extractor_args:
        opts["extractor_args"] = extractor_args

    return opts


def _candidate_strategies(platform: str) -> list[str]:
    if platform == "youtube":
        has_cookies = bool(prepare_cookies_file("youtube"))
        use_cookies_first = os.environ.get("USE_COOKIES_FIRST", "1").strip() != "0"
        strategies: list[str] = []
        if has_cookies and use_cookies_first:
            strategies.extend(["cookies", "mweb_cookies"])
        strategies.extend(["default", "mweb", "tv_embedded"])
        if has_cookies and not use_cookies_first:
            strategies.extend(["cookies", "mweb_cookies"])
        strategies.append("android_vr")
        return strategies
    return ["default"]


def _humanize_error(error: Exception, platform: str) -> str:
    msg = str(error)
    lower = msg.lower()

    if "sign in to confirm" in lower or "not a bot" in lower:
        return (
            "O YouTube bloqueou temporariamente o IP do servidor (verificação anti-bot). "
            "Tente novamente em instantes ou configure a variável YOUTUBE_COOKIES_B64 no servidor."
        )
    if "login required" in lower or "rate-limit reached" in lower or "please wait a few minutes" in lower:
        if platform == "instagram":
            return (
                "O Instagram exigiu autenticação ou aplicou limite temporário ao IP do servidor. "
                "Tente novamente ou configure INSTAGRAM_COOKIES_B64 nas variáveis do servidor."
            )
        return "A plataforma exigiu login ou limitou temporariamente as requisições."
    if "private video" in lower or "video unavailable" in lower or "this video is unavailable" in lower:
        return "Este vídeo é privado, foi removido ou não está disponível publicamente."
    if "age" in lower and "sign in" in lower:
        return "Este vídeo possui restrição de idade e requer cookies configurados no servidor."
    if "file is larger than max-filesize" in lower or "filesize" in lower and "larger" in lower:
        max_mb = get_max_filesize_bytes() // (1024 * 1024)
        return f"O arquivo excede o limite máximo permitido de {max_mb} MB."
    if "unsupported url" in lower:
        return "Link não suportado ou não contém um vídeo/áudio público válido."
    if "timed out" in lower or "timeout" in lower:
        return "Tempo limite excedido ao comunicar com a plataforma. Tente novamente."

    clean = msg.replace("ERROR:", "").strip()
    return f"Não foi possível processar este link: {clean[:220]}"


def extract_media_info(url: str) -> dict[str, Any]:
    """Extract fast metadata (title, thumbnail, duration, platform) without downloading."""
    platform = detect_platform(url)
    last_error: Optional[Exception] = None

    for strategy in _candidate_strategies(platform):
        opts = _build_ytdlp_opts(platform=platform, strategy=strategy)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if not info:
                    raise RuntimeError("Nenhuma informação retornada para este link.")
                if "entries" in info and info["entries"]:
                    info = next((e for e in info["entries"] if e), info)

                duration = info.get("duration") or 0
                max_dur = get_max_duration_seconds()
                if duration and duration > max_dur:
                    raise ValueError(
                        f"O vídeo tem {_format_duration(duration)}, acima do limite de {_format_duration(max_dur)}."
                    )

                return {
                    "success": True,
                    "platform": platform,
                    "platform_label": PLATFORM_LABELS.get(platform, "Web"),
                    "title": info.get("title") or "Mídia",
                    "uploader": info.get("uploader") or info.get("channel") or "",
                    "thumbnail": info.get("thumbnail") or "",
                    "duration": duration,
                    "duration_string": info.get("duration_string") or _format_duration(duration),
                    "strategy": strategy,
                }
        except ValueError:
            raise
        except Exception as exc:
            last_error = exc

    raise RuntimeError(_humanize_error(last_error or RuntimeError("Falha desconhecida"), platform))


def _find_downloaded_file(output_dir: Path) -> Optional[Path]:
    candidates = [
        p
        for p in output_dir.iterdir()
        if p.is_file()
        and not p.name.endswith((".part", ".ytdl", ".temp", ".tmp"))
        and p.stat().st_size > 0
    ]
    if not candidates:
        return None
    # Prefer final muxed/converted media extensions if multiple files exist
    candidates.sort(key=lambda p: (p.suffix.lower() in {".mp4", ".mp3", ".m4a", ".mkv", ".webm"}, p.stat().st_size), reverse=True)
    return candidates[0]


def _convert_to_mp3(source_file: Path, target_file: Path) -> tuple[bool, str]:
    """Convert any downloaded audio/video container to 192 kbps MP3 directly with FFmpeg.

    Bypasses yt-dlp's ffprobe-based FFmpegExtractAudioPP, which fails on certain DASH/CMAF
    audio containers (e.g., Instagram Reels).
    """
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source_file),
        "-vn",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "192k",
        str(target_file),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    except Exception as exc:
        return False, str(exc)

    if proc.returncode == 0 and target_file.exists() and target_file.stat().st_size > 0:
        return True, ""

    if target_file.exists():
        try:
            target_file.unlink()
        except OSError:
            pass
    return False, (proc.stderr or proc.stdout or f"ffmpeg exit code {proc.returncode}").strip()


def _try_cobalt_fallback(
    url: str,
    format_type: str,
    quality: str,
    output_dir: Path,
    progress_cb: Optional[Callable[[dict[str, Any]], None]] = None,
) -> Optional[dict[str, Any]]:
    """Optional fallback to a configured Cobalt v10 API instance (COBALT_API_URL)."""
    cobalt_url = os.environ.get("COBALT_API_URL", "").strip()
    if not cobalt_url:
        return None

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": DEFAULT_USER_AGENT,
    }
    cobalt_key = os.environ.get("COBALT_API_KEY", "").strip()
    if cobalt_key:
        headers["Authorization"] = f"Api-Key {cobalt_key}"

    payload: dict[str, Any] = {
        "url": url,
        "downloadMode": "audio" if format_type == "audio" else "auto",
        "videoQuality": quality,
        "audioFormat": "mp3",
        "filenameStyle": "basic",
    }

    if progress_cb:
        progress_cb({"status": "downloading", "progress": 10, "stage": "Tentando motor reserva (Cobalt)..."})

    res = requests.post(cobalt_url, json=payload, headers=headers, timeout=25)
    if res.status_code != 200:
        return None

    data = res.json()
    if data.get("status") not in {"tunnel", "redirect"} or not data.get("url"):
        return None

    media_url = data["url"]
    filename = data.get("filename") or f"midia.{'mp3' if format_type == 'audio' else 'mp4'}"
    ext = Path(filename).suffix.lstrip(".") or ("mp3" if format_type == "audio" else "mp4")
    safe_name = sanitize_filename(Path(filename).stem, ext)
    dest = output_dir / safe_name

    max_bytes = get_max_filesize_bytes()
    downloaded = 0
    with requests.get(media_url, stream=True, timeout=120, headers={"User-Agent": DEFAULT_USER_AGENT}) as stream_res:
        stream_res.raise_for_status()
        total = int(stream_res.headers.get("Content-Length") or 0)
        if total and total > max_bytes:
            raise ValueError(f"Arquivo excede o limite de {max_bytes // (1024 * 1024)} MB.")

        with open(dest, "wb") as f:
            for chunk in stream_res.iter_content(chunk_size=1024 * 256):
                if not chunk:
                    continue
                downloaded += len(chunk)
                if downloaded > max_bytes:
                    raise ValueError(f"Arquivo excede o limite de {max_bytes // (1024 * 1024)} MB.")
                f.write(chunk)
                if progress_cb and total:
                    pct = min(98, int((downloaded / total) * 100))
                    progress_cb({"status": "downloading", "progress": pct, "stage": f"Baixando via fallback ({pct}%)..."})

    return {
        "filepath": dest,
        "filename": safe_name,
        "extension": ext,
        "filesize": dest.stat().st_size,
        "title": Path(safe_name).stem,
        "thumbnail": "",
        "duration": 0,
        "duration_string": "—",
        "platform": detect_platform(url),
        "platform_label": PLATFORM_LABELS.get(detect_platform(url), "Web"),
        "quality_label": "MP3" if format_type == "audio" else f"MP4 {quality}p",
        "source": "Cobalt Fallback",
    }


def download_media(
    url: str,
    format_type: str,
    quality: str,
    output_dir: Path,
    progress_cb: Optional[Callable[[dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    """Download and mux/convert media into output_dir with real-time progress callbacks."""
    output_dir.mkdir(parents=True, exist_ok=True)
    platform = detect_platform(url)
    fmt, q = normalize_format_and_quality(format_type, quality)
    format_spec = build_format_selector(fmt, q)

    last_emit = 0.0

    def _emit(payload: dict[str, Any], force: bool = False) -> None:
        nonlocal last_emit
        if not progress_cb:
            return
        now = time.monotonic()
        if force or (now - last_emit) >= 0.4:
            last_emit = now
            progress_cb(payload)

    def _progress_hook(d: dict[str, Any]) -> None:
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            pct = int(min(95, (downloaded / total) * 95)) if total else 15
            speed = d.get("speed")
            speed_str = f"{speed / (1024 * 1024):.1f} MB/s" if speed and speed > 0 else ""
            eta = d.get("eta")
            eta_str = f"{int(eta)}s" if eta is not None else ""
            detail = " • ".join(p for p in (f"{pct}%", speed_str, f"ETA {eta_str}" if eta_str else "") if p)
            _emit(
                {
                    "status": "downloading",
                    "progress": pct,
                    "speed": speed_str,
                    "eta": eta_str,
                    "stage": f"Baixando mídia ({detail})...",
                }
            )
        elif status == "finished":
            _emit(
                {
                    "status": "processing",
                    "progress": 96,
                    "stage": "Finalizando arquivo com FFmpeg..." if has_ffmpeg() else "Preparando arquivo...",
                },
                force=True,
            )

    def _postprocessor_hook(d: dict[str, Any]) -> None:
        if d.get("status") == "started":
            _emit(
                {
                    "status": "processing",
                    "progress": 97,
                    "stage": "Convertendo áudio para MP3..." if fmt == "audio" else "Unindo vídeo e áudio em MP4...",
                },
                force=True,
            )

    last_error: Optional[Exception] = None
    output_template = str(output_dir / "media.%(ext)s")
    max_dur = get_max_duration_seconds()

    for idx, strategy in enumerate(_candidate_strategies(platform)):
        # Clean partial files from any previous failed strategy attempt
        for leftover in output_dir.iterdir():
            if leftover.is_file():
                try:
                    leftover.unlink()
                except OSError:
                    pass

        _emit(
            {
                "status": "downloading",
                "progress": 5,
                "stage": (
                    f"Conectando ao {PLATFORM_LABELS.get(platform, 'servidor')}..."
                    if idx == 0
                    else "Tentando rota alternativa de extração..."
                ),
            },
            force=True,
        )

        rejected_reason: Optional[str] = None
        captured_meta: dict[str, Any] = {}

        def _match_filter(info_dict: dict[str, Any], *, incomplete: bool = False) -> Optional[str]:
            nonlocal rejected_reason
            duration = info_dict.get("duration") or 0
            if duration and duration > max_dur:
                rejected_reason = (
                    f"Este vídeo tem {_format_duration(duration)}, acima do limite máximo de {_format_duration(max_dur)}."
                )
                return rejected_reason

            title = info_dict.get("title") or "Mídia"
            thumbnail = info_dict.get("thumbnail") or ""
            duration_str = info_dict.get("duration_string") or _format_duration(duration)
            captured_meta.update(
                {
                    "title": title,
                    "thumbnail": thumbnail,
                    "duration": duration,
                    "duration_string": duration_str,
                }
            )
            _emit(
                {
                    "status": "downloading",
                    "progress": 10,
                    "title": title,
                    "thumbnail": thumbnail,
                    "duration": duration_str,
                    "platform_label": PLATFORM_LABELS.get(platform, "Web"),
                    "quality": format_spec["quality_label"],
                    "stage": "Iniciando download...",
                },
                force=True,
            )
            return None

        opts = _build_ytdlp_opts(
            platform=platform,
            strategy=strategy,
            output_template=output_template,
            format_spec=format_spec,
            progress_hooks=[_progress_hook],
            postprocessor_hooks=[_postprocessor_hook],
        )
        opts["match_filter"] = _match_filter

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)

            if rejected_reason:
                raise ValueError(rejected_reason)

            if info and "entries" in info and info["entries"]:
                info = next((e for e in info["entries"] if e), info)

            title = captured_meta.get("title") or (info.get("title") if info else None) or "Mídia"
            thumbnail = captured_meta.get("thumbnail") or (info.get("thumbnail") if info else None) or ""
            duration = captured_meta.get("duration") or (info.get("duration") if info else 0) or 0
            duration_str = captured_meta.get("duration_string") or _format_duration(duration)

            final_file = _find_downloaded_file(output_dir)
            if not final_file:
                raise RuntimeError("O arquivo final não foi encontrado após o download.")

            if format_spec.get("convert_to_mp3") and final_file.suffix.lower() != ".mp3":
                _emit(
                    {
                        "status": "processing",
                        "progress": 97,
                        "stage": "Convertendo áudio para MP3...",
                    },
                    force=True,
                )
                mp3_target = output_dir / "audio_final.mp3"
                ok, ff_err = _convert_to_mp3(final_file, mp3_target)

                if not ok:
                    # Fallback: download progressive muxed MP4 (e.g. Instagram DASH audio failure) and extract MP3
                    _emit(
                        {
                            "status": "processing",
                            "progress": 90,
                            "stage": "Extraindo áudio a partir do vídeo completo...",
                        },
                        force=True,
                    )
                    for leftover in output_dir.iterdir():
                        if leftover.is_file():
                            try:
                                leftover.unlink()
                            except OSError:
                                pass

                    fallback_spec = {
                        "format": "best[ext=mp4]/best",
                        "postprocessors": [],
                        "merge_output_format": None,
                    }
                    fb_opts = _build_ytdlp_opts(
                        platform=platform,
                        strategy=strategy,
                        output_template=output_template,
                        format_spec=fallback_spec,
                        progress_hooks=[_progress_hook],
                    )
                    with yt_dlp.YoutubeDL(fb_opts) as ydl_fb:
                        ydl_fb.extract_info(url, download=True)

                    fb_file = _find_downloaded_file(output_dir)
                    if not fb_file:
                        raise RuntimeError("Não foi possível baixar o arquivo alternativo para extração de áudio.")

                    ok, ff_err = _convert_to_mp3(fb_file, mp3_target)
                    if not ok:
                        err_lower = ff_err.lower()
                        if "does not contain any stream" in err_lower or "matches no streams" in err_lower:
                            raise ValueError(
                                "Este vídeo não possui faixa de áudio para converter em MP3. Tente baixar como Vídeo (MP4)."
                            )
                        raise RuntimeError(f"Falha ao converter áudio para MP3: {ff_err[:180]}")

                    final_file = fb_file

                try:
                    final_file.unlink()
                except OSError:
                    pass
                final_file = mp3_target

            ext = final_file.suffix.lstrip(".") or format_spec["expected_ext"]
            safe_name = sanitize_filename(title, ext)
            return {
                "filepath": final_file,
                "filename": safe_name,
                "extension": ext,
                "filesize": final_file.stat().st_size,
                "title": title,
                "thumbnail": thumbnail,
                "duration": duration,
                "duration_string": duration_str,
                "platform": platform,
                "platform_label": PLATFORM_LABELS.get(platform, "Web"),
                "quality_label": format_spec["quality_label"],
                "source": f"{PLATFORM_LABELS.get(platform, 'Web')} (yt-dlp/{strategy})",
            }

        except ValueError:
            raise
        except Exception as exc:
            last_error = exc

    # Optional Cobalt fallback if configured via COBALT_API_URL
    try:
        cobalt_result = _try_cobalt_fallback(url, fmt, q, output_dir, progress_cb=progress_cb)
        if cobalt_result:
            return cobalt_result
    except ValueError:
        raise
    except Exception:
        pass

    raise RuntimeError(_humanize_error(last_error or RuntimeError("Falha ao baixar mídia"), platform))
