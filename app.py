"""Universal Media Downloader — Unified Flask App (Vercel Frontend Gateway + Docker Worker Backend)."""

from __future__ import annotations

import os
from typing import Any

from flask import Flask, jsonify, render_template, request, send_file
from flask_cors import CORS

from services.security import InMemoryRateLimiter, get_client_ip


def _parse_allowed_origins() -> list[str] | str:
    if os.environ.get("CORS_ALLOW_ALL", "").strip() == "1":
        return "*"

    raw = os.environ.get("ALLOWED_ORIGINS", "").strip()
    if raw:
        origins = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
        if origins:
            return origins

    return [
        "http://localhost:5000",
        "http://127.0.0.1:5000",
        "http://localhost:7860",
        "http://127.0.0.1:7860",
    ]


def _get_backend_url() -> str:
    return os.environ.get("BACKEND_URL", "").strip().rstrip("/")


def _is_gateway_mode() -> bool:
    return bool(_get_backend_url())


def _extract_payload() -> dict[str, Any]:
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict()


def create_app() -> Flask:
    flask_app = Flask(__name__)
    flask_app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(24).hex()

    allowed_origins = _parse_allowed_origins()
    CORS(
        flask_app,
        resources={r"/api/*": {"origins": allowed_origins}},
        methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
        expose_headers=["Content-Disposition", "Content-Length"],
        max_age=3600,
    )

    info_limiter = InMemoryRateLimiter(
        max_requests=int(os.environ.get("INFO_RATE_LIMIT", "20")),
        window_seconds=60,
    )
    job_limiter = InMemoryRateLimiter(
        max_requests=int(os.environ.get("JOB_RATE_LIMIT", "6")),
        window_seconds=60,
    )

    @flask_app.after_request
    def _security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @flask_app.route("/")
    def index():
        return render_template(
            "index.html",
            backend_url=_get_backend_url(),
            is_vercel=bool(os.environ.get("VERCEL")),
        )

    @flask_app.route("/api/health", methods=["GET"])
    def health():
        backend_url = _get_backend_url()
        if backend_url:
            return jsonify(
                {
                    "status": "ok",
                    "mode": "gateway",
                    "backend_url_configured": True,
                }
            )

        if os.environ.get("VERCEL"):
            return jsonify(
                {
                    "status": "degraded",
                    "mode": "vercel-unconfigured",
                    "backend_url_configured": False,
                    "message": "Defina a variável BACKEND_URL na Vercel apontando para o backend Docker.",
                }
            )

        from downloader_engine import get_system_capabilities

        return jsonify(
            {
                "status": "ok",
                "mode": "worker",
                "capabilities": get_system_capabilities(),
            }
        )

    def _reject_if_gateway():
        if _is_gateway_mode():
            return (
                jsonify(
                    {
                        "success": False,
                        "error": "Esta instância opera em modo Gateway (Vercel). Envie requisições de mídia para o BACKEND_URL configurado.",
                    }
                ),
                400,
            )
        if os.environ.get("VERCEL"):
            return (
                jsonify(
                    {
                        "success": False,
                        "error": "Backend Docker não configurado. Defina a variável BACKEND_URL nas configurações do projeto na Vercel.",
                    }
                ),
                503,
            )
        return None

    @flask_app.route("/api/info", methods=["POST"])
    def api_info():
        gateway_err = _reject_if_gateway()
        if gateway_err:
            return gateway_err

        client_ip = get_client_ip(request.headers, request.remote_addr)
        allowed, retry_after = info_limiter.is_allowed(client_ip)
        if not allowed:
            res = jsonify(
                {
                    "success": False,
                    "error": f"Muitas requisições seguidas. Aguarde {retry_after}s e tente novamente.",
                }
            )
            res.status_code = 429
            res.headers["Retry-After"] = str(retry_after)
            return res

        payload = _extract_payload()
        url = payload.get("url", "")

        try:
            from downloader_engine import inspect_media

            data = inspect_media(url)
            return jsonify(data), 200
        except ValueError as exc:
            return jsonify({"success": False, "error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 502

    @flask_app.route("/api/jobs", methods=["POST"])
    def api_create_job():
        gateway_err = _reject_if_gateway()
        if gateway_err:
            return gateway_err

        client_ip = get_client_ip(request.headers, request.remote_addr)
        allowed, retry_after = job_limiter.is_allowed(client_ip)
        if not allowed:
            res = jsonify(
                {
                    "success": False,
                    "error": f"Limite temporário de downloads atingido. Aguarde {retry_after}s e tente novamente.",
                }
            )
            res.status_code = 429
            res.headers["Retry-After"] = str(retry_after)
            return res

        payload = _extract_payload()
        url = payload.get("url", "")
        format_type = payload.get("format", "video")
        quality = payload.get("quality", "720")

        try:
            from downloader_engine import start_download_job

            job = start_download_job(url=url, format_type=format_type, quality=quality)
            return jsonify(job), 202
        except ValueError as exc:
            return jsonify({"success": False, "error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"success": False, "error": str(exc)}), 500

    @flask_app.route("/api/jobs/<job_id>", methods=["GET"])
    def api_get_job(job_id: str):
        gateway_err = _reject_if_gateway()
        if gateway_err:
            return gateway_err

        from downloader_engine import get_download_job

        job = get_download_job(job_id)
        if not job:
            return jsonify({"success": False, "error": "Tarefa não encontrada ou já expirada."}), 404
        return jsonify(job), 200

    @flask_app.route("/api/download/<job_id>", methods=["GET"])
    def api_download_file(job_id: str):
        gateway_err = _reject_if_gateway()
        if gateway_err:
            return gateway_err

        from downloader_engine import get_download_file

        file_info = get_download_file(job_id)
        if not file_info:
            return jsonify({"success": False, "error": "Arquivo não encontrado ou expirado. Gere o download novamente."}), 404

        filepath, download_name = file_info
        response = send_file(
            filepath,
            as_attachment=True,
            download_name=download_name,
            conditional=True,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    return flask_app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7860"))
    debug = os.environ.get("FLASK_DEBUG", "0").strip() == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
