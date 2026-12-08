#!/usr/bin/env python3
"""Flask telemetry collector for the DASH ABR experiment.

Run:
    python3 logger_server.py

Environment variables:
    LOG_FILE=/path/to/telemetry.csv
    LOGGER_HOST=0.0.0.0
    LOGGER_PORT=5001
"""

from __future__ import annotations

import csv
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request

app = Flask(__name__)

LOG_FILE = Path(os.getenv("LOG_FILE", "logs/telemetry.csv")).expanduser().resolve()
LOCK = threading.Lock()
MAX_BODY_BYTES = 256 * 1024
app.config['MAX_CONTENT_LENGTH'] = MAX_BODY_BYTES

CSV_FIELDS = [
    "server_received_utc",
    "client_timestamp_utc",
    "client_monotonic_ms",
    "run_id",
    "abr_strategy",
    "profile",
    "run_number",
    "dash_version",
    "manifest_url",
    "event_type",
    "media_type",
    "playback_time_s",
    "buffer_level_s",
    "bitrate_kbps",
    "quality_index",
    "representation_id",
    "throughput_kbps",
    "stall_duration_s",
    "segment_index",
    "segment_type",
    "http_protocol",
    "details_json",
    "remote_addr",
]

REQUIRED_FIELDS = {"run_id", "abr_strategy", "profile", "event_type"}
ALLOWED_STRATEGIES = {"throughput", "bola", "dynamic"}
ALLOWED_PROFILES = {"A", "B", "C"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def clean_text(value: Any, max_len: int = 2048) -> str:
    if value is None:
        return ""
    return str(value).replace("\x00", "")[:max_len]


def clean_number(value: Any) -> str:
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number != number or number in (float("inf"), float("-inf")):
        return ""
    return f"{number:.6f}".rstrip("0").rstrip(".")


def validate_payload(payload: dict[str, Any]) -> tuple[bool, str]:
    missing = sorted(field for field in REQUIRED_FIELDS if not payload.get(field))
    if missing:
        return False, f"missing required fields: {', '.join(missing)}"

    if payload.get("abr_strategy") not in ALLOWED_STRATEGIES:
        return False, "abr_strategy must be throughput, bola, or dynamic"

    if payload.get("profile") not in ALLOWED_PROFILES:
        return False, "profile must be A, B, or C"

    run_number = payload.get("run_number")
    if run_number is not None:
        try:
            n = int(run_number)
        except (TypeError, ValueError):
            return False, "run_number must be an integer"
        if n < 1 or n > 5:
            return False, "run_number must be between 1 and 5"

    return True, ""


def normalize_row(payload: dict[str, Any]) -> dict[str, str]:
    details = payload.get("details")
    try:
        details_json = json.dumps(details, ensure_ascii=False, separators=(",", ":")) if details is not None else ""
    except (TypeError, ValueError):
        details_json = json.dumps(str(details), ensure_ascii=False)

    return {
        "server_received_utc": utc_now_iso(),
        "client_timestamp_utc": clean_text(payload.get("client_timestamp_utc"), 64),
        "client_monotonic_ms": clean_number(payload.get("client_monotonic_ms")),
        "run_id": clean_text(payload.get("run_id"), 128),
        "abr_strategy": clean_text(payload.get("abr_strategy"), 32),
        "profile": clean_text(payload.get("profile"), 8),
        "run_number": clean_number(payload.get("run_number")),
        "dash_version": clean_text(payload.get("dash_version"), 64),
        "manifest_url": clean_text(payload.get("manifest_url"), 2048),
        "event_type": clean_text(payload.get("event_type"), 128),
        "media_type": clean_text(payload.get("media_type"), 32),
        "playback_time_s": clean_number(payload.get("playback_time_s")),
        "buffer_level_s": clean_number(payload.get("buffer_level_s")),
        "bitrate_kbps": clean_number(payload.get("bitrate_kbps")),
        "quality_index": clean_number(payload.get("quality_index")),
        "representation_id": clean_text(payload.get("representation_id"), 128),
        "throughput_kbps": clean_number(payload.get("throughput_kbps")),
        "stall_duration_s": clean_number(payload.get("stall_duration_s")),
        "segment_index": clean_number(payload.get("segment_index")),
        "segment_type": clean_text(payload.get("segment_type"), 128),
        "http_protocol": clean_text(payload.get("http_protocol"), 32),
        "details_json": details_json,
        "remote_addr": clean_text(request.headers.get("X-Forwarded-For") or request.remote_addr, 128),
    }


def append_row(row: dict[str, str]) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOCK:
        new_file = not LOG_FILE.exists() or LOG_FILE.stat().st_size == 0
        with LOG_FILE.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
            if new_file:
                writer.writeheader()
            writer.writerow(row)
            handle.flush()
            os.fsync(handle.fileno())


@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "POST, GET, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "log_file": str(LOG_FILE)})


@app.route("/log", methods=["OPTIONS"])
def log_options():
    return ("", 204)


@app.route("/log", methods=["POST"])
def log_event():
    if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
        return jsonify({"ok": False, "error": "payload too large"}), 413

    if not request.is_json:
        return jsonify({"ok": False, "error": "Content-Type must be application/json"}), 415

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "JSON body must be an object"}), 400

    valid, error = validate_payload(payload)
    if not valid:
        return jsonify({"ok": False, "error": error}), 400

    row = normalize_row(payload)
    append_row(row)
    return jsonify({"ok": True}), 201


if __name__ == "__main__":
    host = os.getenv("LOGGER_HOST", "0.0.0.0")
    port = int(os.getenv("LOGGER_PORT", "5001"))
    threads = int(os.getenv("LOGGER_THREADS", "8"))

    try:
        from waitress import serve
    except ImportError as exc:
        raise SystemExit(
            "waitress is required to run the telemetry service. "
            "Install dependencies with: pip install -r requirements.txt"
        ) from exc

    print(f"Telemetry logger listening on http://{host}:{port} using Waitress")
    print(f"Writing CSV telemetry to {LOG_FILE}")
    serve(app, host=host, port=port, threads=threads)
