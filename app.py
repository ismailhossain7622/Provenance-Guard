"""
Provenance Guard — a pluggable backend for classifying whether submitted creative
content (text, or image metadata) is human- or AI-made, scoring confidence, surfacing
a transparency label, handling creator appeals, issuing verified-human certificates,
and reporting analytics.

Endpoints:
  POST /submit            -> analyze content (text or image_metadata) (rate limited)
  POST /appeal            -> creator contests a classification; status -> under_review
  POST /verify/challenge  -> issue a writing challenge for a verified-human certificate
  POST /verify/complete   -> submit the challenge response; earn the certificate
  GET  /log               -> recent structured audit-log entries
  GET  /queue             -> reviewer view: submissions under review + appeals
  GET  /analytics         -> dashboard: verdict ratios, appeal rate, + more
  GET  /                  -> health check
"""

import os
import uuid
import random

from dotenv import load_dotenv
from flask import Flask, request, jsonify, send_from_directory
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

import signals
import storage

load_dotenv()

app = Flask(__name__)

limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)

storage.init_db()

# Prompts for the verified-human challenge. Writing original prose to a surprise
# prompt on the spot is the verification step that earns the certificate.
CHALLENGE_PROMPTS = [
    "In 3-4 sentences, describe a small, specific memory involving rain.",
    "Write 3-4 sentences about a meal that disappointed you and why.",
    "Describe, in 3-4 sentences, the last time you were genuinely surprised.",
    "In 3-4 sentences, write about a sound you associate with home.",
]


def _verified_badge(creator_id):
    """Return (creator_record) if this creator holds a verified-human certificate."""
    rec = storage.get_creator(creator_id)
    return rec if rec and rec.get("verified") else None


@app.route("/")
def home():
    # Serve the browser UI. The JSON health check moved to /health.
    return send_from_directory("static", "index.html")


@app.route("/health")
def health():
    return jsonify({"service": "Provenance Guard", "status": "running"})


@app.route("/submit", methods=["POST"])
@limiter.limit("10 per minute;100 per day")
def submit():
    data = request.get_json(silent=True) or {}
    creator_id = data.get("creator_id")
    content_type = data.get("content_type", "text")

    if not creator_id:
        return jsonify({"error": "'creator_id' is required."}), 400

    # --- run the right pipeline for the content type (multi-modal) ---
    if content_type == "text":
        text = (data.get("text") or "").strip()
        if not text:
            return jsonify({"error": "'text' is required for content_type 'text'."}), 400
        result = signals.analyze(text)
        stored_text = text
    elif content_type == "image_metadata":
        meta = data.get("metadata")
        if not isinstance(meta, dict) or not meta:
            return jsonify(
                {"error": "'metadata' object is required for content_type 'image_metadata'."}
            ), 400
        result = signals.analyze_metadata(meta)
        stored_text = None
    else:
        return jsonify({"error": f"Unsupported content_type '{content_type}'."}), 400

    content_id = str(uuid.uuid4())
    storage.save_submission(content_id, creator_id, stored_text, result)
    storage.log_event(content_id, creator_id, "classification", result=result,
                      status="classified")

    # --- verified-human certificate badge overrides the standard label ---
    cert = _verified_badge(creator_id)
    label = result["label"]
    if cert:
        label = (
            f"🛡️ VERIFIED HUMAN CREATOR  ·  certificate {cert['certificate_id']}\n"
            "This creator completed Provenance Guard's human-verification step. Their "
            "authorship is credentialed independently of the automated detector below.\n"
            "—\n" + label
        )

    return jsonify({
        "content_id": content_id,
        "creator_id": creator_id,
        "content_type": result["content_type"],
        "attribution": result["attribution"],
        "confidence": result["confidence"],
        "ai_likelihood": result["ai_likelihood"],
        "signals": result["signals"],
        "signal_spread": result["signal_spread"],
        "label": label,
        "verified_creator": bool(cert),
        "certificate_id": cert["certificate_id"] if cert else None,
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
    original = {
        "content_type": sub["content_type"],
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


@app.route("/verify/challenge", methods=["POST"])
def verify_challenge():
    data = request.get_json(silent=True) or {}
    creator_id = data.get("creator_id")
    if not creator_id:
        return jsonify({"error": "'creator_id' is required."}), 400
    prompt = random.choice(CHALLENGE_PROMPTS)
    challenge_id = storage.create_challenge(creator_id, prompt)
    return jsonify({
        "challenge_id": challenge_id,
        "creator_id": creator_id,
        "prompt": prompt,
        "instructions": "Write an original response to the prompt in your own words and "
                        "POST it to /verify/complete with this challenge_id. To earn the "
                        "certificate your response must read as human-written.",
    })


@app.route("/verify/complete", methods=["POST"])
def verify_complete():
    data = request.get_json(silent=True) or {}
    creator_id = data.get("creator_id")
    challenge_id = data.get("challenge_id")
    text = (data.get("text") or "").strip()

    if not creator_id or not challenge_id or not text:
        return jsonify(
            {"error": "'creator_id', 'challenge_id' and 'text' are required."}
        ), 400

    ch = storage.get_challenge(challenge_id)
    if not ch or ch["creator_id"] != creator_id:
        return jsonify({"error": "Unknown challenge for this creator."}), 404
    if ch["used"]:
        return jsonify({"error": "This challenge has already been used."}), 409

    storage.use_challenge(challenge_id)
    result = signals.analyze(text)

    # Earn the certificate only if the on-the-spot writing reads as human.
    if result["attribution"] == "likely_human":
        cert_id = storage.verify_creator(creator_id)
        storage.log_event("verify:" + creator_id, creator_id, "verification",
                          result=result, status="verified")
        return jsonify({
            "verified": True,
            "certificate_id": cert_id,
            "creator_id": creator_id,
            "detector_confidence": result["confidence"],
            "message": "Verification passed. You earned a Verified Human Creator "
                       "certificate; future submissions will carry the verified badge.",
        })

    return jsonify({
        "verified": False,
        "creator_id": creator_id,
        "attribution": result["attribution"],
        "detector_confidence": result["confidence"],
        "message": "Verification not passed: the response did not read as clearly "
                   "human-written. You may request a new challenge and try again.",
    })


@app.route("/log", methods=["GET"])
def view_log():
    return jsonify({"entries": storage.read_log()})


@app.route("/queue", methods=["GET"])
def view_queue():
    return jsonify({"under_review": storage.appeal_queue()})


@app.route("/analytics", methods=["GET"])
def view_analytics():
    return jsonify(storage.analytics())


if __name__ == "__main__":
    # Default 5050 because macOS AirPlay Receiver squats on 5000 (returns 403).
    app.run(port=int(os.environ.get("PORT", 5050)), debug=True)
