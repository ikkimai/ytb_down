"""Automated unit and API tests for Universal Media Downloader."""

from __future__ import annotations

import base64
import time
from pathlib import Path

import pytest

from app import create_app
from services.job_manager import DownloadJobManager
from services.media_service import build_format_selector, detect_platform
from services.security import (
    InMemoryRateLimiter,
    prepare_cookies_file,
    reset_cookies_cache,
    sanitize_filename,
    validate_media_url,
)


# ---------------------------------------------------------------------------
# Security & Validation Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "file:///etc/passwd",
        "ftp://example.com/video.mp4",
        "javascript:alert(1)",
        "http://localhost:8000/secret",
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://192.168.1.1/router",
        "http://[::1]/loopback",
        "http://metadata.google.internal/computeMetadata/v1/",
        "https://youtube.com/watch?v=abc\r\nX-Injected: 1",
    ],
)
def test_validate_media_url_blocks_ssrf_and_invalid(bad_url):
    with pytest.raises(ValueError):
        validate_media_url(bad_url, resolve_dns=False)


@pytest.mark.parametrize(
    "good_url",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://www.youtube.com/shorts/abcdefghijk",
        "https://www.instagram.com/reel/Cx123456789/",
        "https://www.instagram.com/reels/Cx123456789/",
        "https://www.tiktok.com/@user/video/7123456789012345678",
        "https://x.com/user/status/1234567890",
        "https://fb.watch/abc12345/",
    ],
)
def test_validate_media_url_accepts_public_urls(good_url):
    assert validate_media_url(good_url, resolve_dns=False) == good_url


def test_sanitize_filename():
    assert sanitize_filename("Vídeo: Teste / Legal?! #1", "mp4") == "Video Teste Legal 1.mp4"
    assert sanitize_filename("   ...   ", "mp3") == "midia.mp3"
    assert sanitize_filename("../../../etc/passwd", "mp4") == "etc passwd.mp4"


def test_rate_limiter_blocks_after_threshold():
    limiter = InMemoryRateLimiter(max_requests=2, window_seconds=60)
    assert limiter.is_allowed("1.2.3.4")[0] is True
    assert limiter.is_allowed("1.2.3.4")[0] is True
    allowed, retry = limiter.is_allowed("1.2.3.4")
    assert allowed is False
    assert retry >= 1
    assert limiter.is_allowed("5.6.7.8")[0] is True


def test_prepare_cookies_file_from_b64(monkeypatch):
    reset_cookies_cache()
    sample = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tTEST\t1\n"
    encoded = base64.b64encode(sample.encode("utf-8")).decode("ascii")
    monkeypatch.setenv("YOUTUBE_COOKIES_B64", encoded)

    path = prepare_cookies_file("youtube")
    assert path is not None
    assert Path(path).read_text(encoding="utf-8") == sample
    reset_cookies_cache()


# ---------------------------------------------------------------------------
# Platform Detection & Format Selector Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube"),
        ("https://youtu.be/dQw4w9WgXcQ", "youtube"),
        ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "youtube"),
        ("https://www.instagram.com/reels/Cx9999/", "instagram"),
        ("https://www.tiktok.com/@creator/video/7234567890123456789", "tiktok"),
        ("https://x.com/someone/status/12345", "twitter"),
        ("https://twitter.com/someone/status/12345", "twitter"),
        ("https://www.facebook.com/watch/?v=123456", "facebook"),
        ("https://fb.watch/xyz/", "facebook"),
        ("https://vimeo.com/123456789", "other"),
    ],
)
def test_detect_platform(url, expected):
    assert detect_platform(url) == expected


def test_build_format_selector_video_and_audio():
    v1080 = build_format_selector("video", "1080", ffmpeg_available=True)
    assert "height<=1080" in v1080["format"]
    assert v1080["merge_output_format"] == "mp4"
    assert v1080["expected_ext"] == "mp4"

    v480_no_ff = build_format_selector("video", "480", ffmpeg_available=False)
    assert "height<=480" in v480_no_ff["format"]
    assert v480_no_ff["merge_output_format"] is None

    mp3 = build_format_selector("audio", "720", ffmpeg_available=True)
    assert mp3["expected_ext"] == "mp3"
    assert mp3["convert_to_mp3"] is True
    assert mp3["postprocessors"] == []

    m4a = build_format_selector("audio", "720", ffmpeg_available=False)
    assert m4a["expected_ext"] == "m4a"
    assert m4a["convert_to_mp3"] is False
    assert m4a["postprocessors"] == []


# ---------------------------------------------------------------------------
# Job Manager Lifecycle Tests
# ---------------------------------------------------------------------------


def test_job_manager_lifecycle_and_cleanup(tmp_path, monkeypatch):
    def fake_download(url, format_type, quality, output_dir, progress_cb=None):
        output_dir.mkdir(parents=True, exist_ok=True)
        out_file = output_dir / "media.mp4"
        out_file.write_bytes(b"FAKE_MP4_BINARY_CONTENT")
        if progress_cb:
            progress_cb({"status": "downloading", "progress": 50, "stage": "Baixando..."})
        return {
            "filepath": out_file,
            "filename": "Video Teste.mp4",
            "extension": "mp4",
            "filesize": out_file.stat().st_size,
            "title": "Video Teste",
            "thumbnail": "https://example.com/thumb.jpg",
            "duration": 90,
            "duration_string": "1:30",
            "platform": "tiktok",
            "platform_label": "TikTok",
            "quality_label": "MP4 até 720p",
            "source": "TikTok (yt-dlp/default)",
        }

    monkeypatch.setattr("services.job_manager.download_media", fake_download)
    manager = DownloadJobManager(jobs_root=tmp_path, max_workers=1)

    created = manager.create_job("https://www.tiktok.com/@a/video/1234567890123", "video", "720")
    job_id = created["job_id"]

    # Wait briefly for worker thread to finish
    for _ in range(50):
        status = manager.get_job(job_id)
        if status and status["status"] == "ready":
            break
        time.sleep(0.05)

    final = manager.get_job(job_id)
    assert final is not None
    assert final["ready"] is True
    assert final["download_path"] == f"/api/download/{job_id}"
    assert final["platform"] == "tiktok"

    file_tuple = manager.get_job_file(job_id)
    assert file_tuple is not None
    fpath, fname = file_tuple
    assert fname == "Video Teste.mp4"
    assert fpath.read_bytes() == b"FAKE_MP4_BINARY_CONTENT"

    # Reject malformed/path-traversal job IDs
    assert manager.get_job("../etc/passwd") is None
    assert manager.get_job_file("../../secret") is None

    # Force immediate expiry cleanup
    removed = manager.cleanup_expired_jobs(ttl_seconds=-1)
    assert removed == 1
    assert manager.get_job(job_id) is None
    assert not fpath.exists()


# ---------------------------------------------------------------------------
# Flask API Integration Tests
# ---------------------------------------------------------------------------


def test_flask_worker_routes_and_security(tmp_path, monkeypatch):
    monkeypatch.delenv("BACKEND_URL", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("JOB_RATE_LIMIT", "3")

    def fake_download(url, format_type, quality, output_dir, progress_cb=None):
        output_dir.mkdir(parents=True, exist_ok=True)
        out = output_dir / "media.mp3"
        out.write_bytes(b"ID3_FAKE_MP3")
        return {
            "filepath": out,
            "filename": "Musica Teste.mp3",
            "extension": "mp3",
            "filesize": out.stat().st_size,
            "title": "Musica Teste",
            "thumbnail": "",
            "duration": 180,
            "duration_string": "3:00",
            "platform": "youtube",
            "platform_label": "YouTube",
            "quality_label": "MP3 192 kbps",
            "source": "YouTube (yt-dlp/default)",
        }

    monkeypatch.setattr("services.job_manager.download_media", fake_download)
    test_manager = DownloadJobManager(jobs_root=tmp_path, max_workers=1)
    monkeypatch.setattr("downloader_engine.get_job_manager", lambda: test_manager)
    monkeypatch.setattr("downloader_engine.validate_media_url", lambda u: validate_media_url(u, resolve_dns=False))

    app = create_app()
    client = app.test_client()

    # 1. Home page renders
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert b"Universal Downloader" in r_home.data
    assert b"1080p" in r_home.data

    # 2. Legacy open-redirect /stream must not exist
    assert client.get("/stream?url=https://evil.example").status_code == 404

    # 3. Health check returns worker capabilities
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.get_json()["mode"] == "worker"

    # 4. SSRF URL blocked
    r_bad = client.post("/api/jobs", json={"url": "http://127.0.0.1:8080/secret", "format": "video"})
    assert r_bad.status_code == 400

    # 5. Valid job creation -> polling -> file download
    r_job = client.post(
        "/api/jobs",
        json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "format": "audio", "quality": "720"},
    )
    assert r_job.status_code == 202
    job_id = r_job.get_json()["job_id"]

    for _ in range(50):
        r_status = client.get(f"/api/jobs/{job_id}")
        if r_status.get_json().get("ready"):
            break
        time.sleep(0.05)

    r_dl = client.get(f"/api/download/{job_id}")
    assert r_dl.status_code == 200
    assert "attachment" in r_dl.headers.get("Content-Disposition", "")
    assert r_dl.data == b"ID3_FAKE_MP3"


def test_flask_gateway_mode(monkeypatch):
    monkeypatch.setenv("BACKEND_URL", "https://example-space.hf.space")
    app = create_app()
    client = app.test_client()

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert b"https://example-space.hf.space" in r_home.data

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.get_json()["mode"] == "gateway"

    r_jobs = client.post("/api/jobs", json={"url": "https://youtu.be/dQw4w9WgXcQ"})
    assert r_jobs.status_code == 400


def test_ytdlp_opts_youtube_headers_and_bgutil_toggle(monkeypatch):
    from services.media_service import _build_ytdlp_opts

    monkeypatch.setenv("ENABLE_BGUTIL", "1")
    yt_opts = _build_ytdlp_opts(platform="youtube", strategy="android_vr")
    assert "http_headers" not in yt_opts
    assert yt_opts["extractor_args"]["youtube"]["player_client"] == ["android_vr"]
    assert "youtubepot-bgutilhttp" in yt_opts["extractor_args"]

    monkeypatch.setenv("ENABLE_BGUTIL", "0")
    yt_no_bgutil = _build_ytdlp_opts(platform="youtube", strategy="default")
    assert "youtubepot-bgutilhttp" not in yt_no_bgutil.get("extractor_args", {})

    ig_opts = _build_ytdlp_opts(platform="instagram", strategy="default")
    assert "User-Agent" in ig_opts.get("http_headers", {})


def test_youtube_candidate_strategies_with_and_without_cookies(monkeypatch):
    from services.media_service import _candidate_strategies

    reset_cookies_cache()
    monkeypatch.delenv("YOUTUBE_COOKIES_B64", raising=False)
    monkeypatch.delenv("YOUTUBE_COOKIES", raising=False)
    no_cookies = _candidate_strategies("youtube")
    assert no_cookies == ["default", "mweb", "tv_embedded", "android_vr"]

    sample = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tTEST\t1\n"
    monkeypatch.setenv("YOUTUBE_COOKIES_B64", base64.b64encode(sample.encode()).decode())
    with_cookies = _candidate_strategies("youtube")
    assert with_cookies[0] == "cookies"
    assert "mweb_cookies" in with_cookies
    reset_cookies_cache()


def test_audio_mp3_progressive_fallback_on_dash_failure(tmp_path, monkeypatch):
    from services import media_service

    monkeypatch.setattr(media_service, "has_ffmpeg", lambda: True)
    seen_formats = []

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            seen_formats.append(self.opts["format"])
            out_dir = Path(self.opts["outtmpl"]).parent
            if len(seen_formats) == 1:
                (out_dir / "media.m4a").write_bytes(b"BROKEN_DASH_M4A")
            else:
                (out_dir / "media.mp4").write_bytes(b"VALID_MUXED_MP4")
            return {"title": "Reel Com Audio", "thumbnail": "", "duration": 15}

    calls = []

    def fake_convert(src: Path, dst: Path):
        calls.append(src.name)
        if src.suffix == ".m4a":
            return False, "invalid data found when processing input"
        dst.write_bytes(b"ID3_VALID_MP3_BYTES")
        return True, ""

    monkeypatch.setattr(media_service.yt_dlp, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(media_service, "_convert_to_mp3", fake_convert)

    result = media_service.download_media(
        url="https://www.instagram.com/reel/DgkXfh6OfoZ/",
        format_type="audio",
        quality="720",
        output_dir=tmp_path,
    )
    assert calls == ["media.m4a", "media.mp4"]
    assert seen_formats[1] == "best[ext=mp4]/best"
    assert result["extension"] == "mp3"
    assert result["filename"] == "Reel Com Audio.mp3"
    assert result["filepath"].read_bytes() == b"ID3_VALID_MP3_BYTES"
