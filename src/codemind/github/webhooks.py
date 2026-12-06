"""GitHub webhook signature verification, replay protection, and event ingestion."""

import hashlib
import hmac
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from codemind.config import get_settings
from codemind.models import WebhookDelivery

ALLOWED_GITHUB_EVENTS = frozenset(
    {
        "ping",
        "installation",
        "installation_repositories",
        "push",
        "pull_request",
        "issues",
        "release",
        "check_run",
        "check_suite",
        "workflow_run",
    }
)


class WebhookVerificationError(Exception):
    """Raised when a GitHub webhook request fails authentication or validation."""

    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.status_code = status_code


def compute_webhook_signature(secret: str, raw_body: bytes) -> str:
    """Compute a X-Hub-Signature-256 header value."""
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_webhook_signature(secret: str, raw_body: bytes, signature_header: str | None) -> bool:
    """Constant-time validation of GitHub X-Hub-Signature-256."""
    if not secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = compute_webhook_signature(secret, raw_body)
    return hmac.compare_digest(expected, signature_header.strip())


def ingest_webhook_event(
    db: Session,
    *,
    event_name: str,
    delivery_id: str,
    raw_body: bytes,
    signature_header: str | None = None,
    simulated: bool = False,
) -> tuple[WebhookDelivery, bool]:
    """Verify, deduplicate, persist, and enqueue a GitHub webhook event."""
    settings = get_settings()
    clean_event = (event_name or "").strip().lower()
    if clean_event not in ALLOWED_GITHUB_EVENTS:
        raise WebhookVerificationError(
            f"Unsupported GitHub event type: {clean_event or '(empty)'}", status_code=400
        )

    clean_delivery = (delivery_id or "").strip()
    if not clean_delivery or len(clean_delivery) > 128:
        raise WebhookVerificationError(
            "Missing or invalid X-GitHub-Delivery header", status_code=400
        )

    if not simulated:
        secret = settings.github_webhook_secret.strip()
        if not secret:
            raise WebhookVerificationError(
                "CODEMIND_GITHUB_WEBHOOK_SECRET is not configured", status_code=503
            )
        if not verify_webhook_signature(secret, raw_body, signature_header):
            raise WebhookVerificationError("Invalid GitHub webhook signature", status_code=401)
        signature_valid = True
    else:
        secret = settings.github_webhook_secret.strip()
        signature_valid = (
            verify_webhook_signature(secret, raw_body, signature_header) if secret else False
        )

    existing = db.scalar(
        select(WebhookDelivery).where(WebhookDelivery.delivery_id == clean_delivery)
    )
    if existing is not None:
        return existing, True

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise WebhookVerificationError(
            f"Invalid JSON webhook payload: {exc}", status_code=400
        ) from exc
    if not isinstance(payload, dict):
        raise WebhookVerificationError("Webhook payload must be a JSON object", status_code=400)

    installation_obj = payload.get("installation") or {}
    repo_obj = payload.get("repository") or {}
    delivery = WebhookDelivery(
        delivery_id=clean_delivery,
        event_name=clean_event,
        action=payload.get("action"),
        installation_id=(
            int(installation_obj["id"])
            if isinstance(installation_obj, dict) and installation_obj.get("id") is not None
            else None
        ),
        repository_full_name=(
            str(repo_obj["full_name"])
            if isinstance(repo_obj, dict) and repo_obj.get("full_name")
            else None
        ),
        signature_valid=signature_valid,
        payload_sha256=hashlib.sha256(raw_body).hexdigest(),
        payload_json=raw_body.decode("utf-8"),
        status="accepted",
    )
    db.add(delivery)
    db.flush()

    from codemind.worker import enqueue_job

    job = enqueue_job(
        db,
        job_type="github_webhook_sync",
        payload={"delivery_id": delivery.id, "event_name": clean_event},
        idempotency_key=f"webhook:{clean_delivery}",
    )
    delivery.job_id = job.id
    db.commit()
    db.refresh(delivery)
    return delivery, False
