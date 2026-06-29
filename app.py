"""
Provenance Guard — a pluggable backend for classifying whether submitted creative
text is human- or AI-written, scoring confidence, surfacing a transparency label,
and handling creator appeals.

Endpoints:
  POST /submit  -> analyze text, return attribution + confidence + label (rate limited)
  POST /appeal  -> creator contests a classification; status -> under_review, logged
  GET  /log     -> recent structured audit-log entries (documentation/grading view)
  GET  /queue   -> what a human reviewer sees: submissions under review + appeals
  GET  /        -> health check
"""

import os
import uuid

from dotenv import load_dotenv
from flask import Flask, request, jsonify
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

import signals
import storage

load_dotenv()

app = Flask(__name__)

# Rate limiter — in-memory storage is fine for local/dev (resets on restart).
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)

storage.init_db()


@app.route("/")
def home():
    return jsonify({"service": "Provenance Guard", "status": "running"})


@app.route("/submit", methods=["POST"])
@limiter.limit("10 per minute;100 per day")
def submit():
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    creator_id = data.get("creator_id")

    if not text or not creator_id:
        return jsonify({"error": "Both 'text' and 'creator_id' are required."}), 400

    content_id = str(uuid.uuid4())
    result = signals.analyze(text)

    storage.save_submission(content_id, creator_id, text, result)
    storage.log_event(content_id, creator_id, "classification", result=result,
                      status="classified")

    return jsonify({
        "content_id": content_id,
        "creator_id": creator_id,
        "attribution": result["attribution"],
        "confidence": result["confidence"],
        "ai_likelihood": result["ai_likelihood"],
        "signals": result["signals"],
        "label": result["label"],
        "status": "classified",
    })


@app.route("/appeal", methods=["POST"])
def appeal():
    data = request.get_json(silent=True) or {}
    content_id = data.get("content_id")
    reasoning = (data.get("creator_reasoning") or "").strip()

    if not content_id or not reasoning:
        return jsonify(
            {"error": "Both 'content_id' and 'creator_reasoning' are required."}
        ), 400

    sub = storage.get_submission(content_id)
    if not sub:
        return jsonify({"error": f"No submission found for content_id {content_id}."}), 404

    storage.set_status(content_id, "under_review")
    # Log the appeal alongside the original decision (carry the original scores).
    original = {
        "attribution": sub["attribution"],
        "confidence": sub["confidence"],
        "ai_likelihood": sub["ai_likelihood"],
        "signals": {
            "llm": sub["llm_score"],
            "stylometry": sub["stylo_score"],
            "markers": sub["marker_score"],
        },
    }
    storage.log_event(content_id, sub["creator_id"], "appeal", result=original,
                      status="under_review", appeal_reasoning=reasoning)

    return jsonify({
        "content_id": content_id,
        "status": "under_review",
        "original_attribution": sub["attribution"],
        "original_confidence": sub["confidence"],
        "message": "Your appeal was received and logged. A human will review it. "
                   "Your content is now marked 'under review' and no AI label is "
                   "shown to readers while it is contested.",
    })


@app.route("/log", methods=["GET"])
def view_log():
    return jsonify({"entries": storage.read_log()})


@app.route("/queue", methods=["GET"])
def view_queue():
    return jsonify({"under_review": storage.appeal_queue()})


if __name__ == "__main__":
    # Default 5050 because macOS AirPlay Receiver squats on 5000 (returns 403).
    # Override with PORT=xxxx if needed.
    app.run(port=int(os.environ.get("PORT", 5050)), debug=True)
