import hashlib
import json
import logging

from cryptography.exceptions import UnsupportedAlgorithm
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from app.connectors.pingpong import verify_webhook_signature
from app.core.config import settings

router = APIRouter(tags=["webhooks"])
logger = logging.getLogger("uvicorn.error")

_TOPICS = {
    "vcc-transfer": ("transfer", ("transfer_in_id",)),
    "vcc-auth-transaction": ("auth_transaction", ("authorization_id", "authorizationId")),
    "vcc-card-operate": ("card_operate", ("record_id",)),
    "vcc-open-card": ("open_card", ("order_id",)),
}
_MAX_BODY_BYTES = 256 * 1024


@router.post("/webhooks/pingpong", response_class=PlainTextResponse)
async def pingpong_webhook(request: Request) -> str:
    public_key = settings.pingpong_webhook_public_key.strip()
    if not public_key:
        raise HTTPException(503, "PingPong webhook is not configured")

    signatures = request.headers.getlist("sign")
    if len(signatures) != 1 or not signatures[0].strip():
        raise HTTPException(401, "Invalid PingPong signature")
    topics = request.headers.getlist("topic")
    if len(topics) != 1 or topics[0] not in _TOPICS:
        raise HTTPException(400, "Unsupported PingPong topic")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_BODY_BYTES:
            raise HTTPException(413, "PingPong payload is too large")
        body.extend(chunk)
    raw_body = bytes(body)
    try:
        valid = verify_webhook_signature(public_key, raw_body, signatures[0].strip())
    except (ValueError, UnsupportedAlgorithm):
        raise HTTPException(503, "PingPong webhook verification is unavailable") from None
    if not valid:
        raise HTTPException(401, "Invalid PingPong signature")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid PingPong payload") from None
    event, reference_fields = _TOPICS[topics[0]]
    if not isinstance(payload, dict) or not any(
        isinstance(payload.get(field), str) and payload[field].strip()
        for field in reference_fields
    ):
        raise HTTPException(400, "Invalid PingPong payload")

    logger.info("PingPong webhook accepted event=%s body_sha256=%s", event, hashlib.sha256(raw_body).hexdigest())
    return "success"
