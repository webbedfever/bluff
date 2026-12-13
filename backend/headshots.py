"""
Custom player headshots: a picture one person picks for a player they follow.

Safety, in order:
  1. Only signed-in users, only for players they follow, at most 10 uploads an
     hour (per account and per network address) and 60 stored pictures.
  2. The upload is read with a hard 5 MB cap; the filename and the declared
     type are ignored.
  3. Pillow identifies the real format from the bytes (JPEG, PNG or WebP only),
     checks the dimensions (64–4000 px, no more than 16 megapixels) before
     decoding, and then decodes it fully.
  4. The picture is redrawn: rotated upright, cropped square, resized to
     480×480 and saved as a fresh WebP. Nothing from the original file (EXIF,
     GPS, hidden data, scripts) survives.
  5. Image moderation must approve it before it's stored. The checker is
     pluggable (IMAGE_MODERATION):
       "azure"  Azure AI Content Safety (free F0 tier: 5,000 images a month, no
                overage charges; needs AZURE_CONTENT_SAFETY_ENDPOINT and
                AZURE_CONTENT_SAFETY_KEY)
       "openai" OpenAI's moderation endpoint (needs OPENAI_API_KEY)
       "off"    skips it (local development only)
     With none set, uploads are turned off. If the checker can't be reached,
     answers with an error or the free quota is used up, the upload is refused
     (it fails closed): nothing is ever approved without a check.
  6. Pictures live in the database and are only ever sent to their owner,
     with an authenticated request. There are no public file URLs.
"""

import base64
import hashlib
import io
import os

import requests
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from accounts import current_user, iso
from db import get_db
from models import CustomHeadshot, Follow, User, utcnow
from rate_limit import enforce

router = APIRouter(prefix="/api/headshots", tags=["headshots"])

MAX_BYTES = 5 * 1024 * 1024
MIN_SIDE, MAX_SIDE, MAX_PIXELS = 64, 4000, 16_000_000
OUTPUT_SIDE = 480
MAX_STORED = 60
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}


class ImageRejected(Exception):
    pass


# ---------- Moderation (pluggable) ----------

def moderation_mode():
    mode = os.getenv("IMAGE_MODERATION", "").strip().lower()
    if mode == "azure" and os.getenv("AZURE_CONTENT_SAFETY_ENDPOINT", "").strip() and os.getenv("AZURE_CONTENT_SAFETY_KEY", "").strip():
        return "azure"
    if mode == "openai" and os.getenv("OPENAI_API_KEY", "").strip():
        return "openai"
    if mode == "off":
        return "off"
    return None


def _openai_check(image_bytes):
    """True if OpenAI's moderation model flags the picture. Raises if it can't be checked."""

    url = "data:image/webp;base64," + base64.b64encode(image_bytes).decode()
    response = requests.post(
        "https://api.openai.com/v1/moderations",
        headers={"Authorization": f"Bearer {os.getenv('OPENAI_API_KEY', '').strip()}"},
        json={"model": "omni-moderation-latest", "input": [{"type": "image_url", "image_url": {"url": url}}]},
        timeout=15,
    )
    response.raise_for_status()
    result = (response.json().get("results") or [{}])[0]
    return bool(result.get("flagged"))


# Azure severities for images are 0, 2, 4 or 6. A profile picture is held to a strict bar: any sexual,
# hateful or self-harm content, or clearly violent content, is refused.
AZURE_LIMITS = {"Sexual": 2, "Hate": 2, "SelfHarm": 2, "Violence": 4}


def _azure_check(image_bytes):
    """True if Azure AI Content Safety flags the picture. Raises if it can't be checked."""

    endpoint = os.getenv("AZURE_CONTENT_SAFETY_ENDPOINT", "").strip().rstrip("/")
    response = requests.post(
        f"{endpoint}/contentsafety/image:analyze?api-version=2024-09-01",
        headers={"Ocp-Apim-Subscription-Key": os.getenv("AZURE_CONTENT_SAFETY_KEY", "").strip(),
                 "Content-Type": "application/json"},
        json={"image": {"content": base64.b64encode(image_bytes).decode()},
              "categories": list(AZURE_LIMITS), "outputType": "FourSeverityLevels"},
        timeout=15,
    )
    response.raise_for_status()                       # 401/403 bad key, 429 quota or rate limit: not checked
    found = {c.get("category"): int(c.get("severity") or 0) for c in response.json().get("categoriesAnalysis") or []}
    if set(AZURE_LIMITS) - set(found):
        raise ValueError("incomplete moderation answer")
    return any(found[cat] >= limit for cat, limit in AZURE_LIMITS.items())


def flagged(image_bytes):
    """Is this picture inappropriate? Tests replace this function."""

    mode = moderation_mode()
    if mode == "off":
        return False
    if mode in ("azure", "openai"):
        try:
            return (_azure_check if mode == "azure" else _openai_check)(image_bytes)
        except Exception:  # noqa: BLE001  fail closed
            raise ImageRejected("We couldn't check that picture right now. Please try again in a few minutes.")
    raise ImageRejected("Custom headshots aren't turned on yet.")


# ---------- Validation and re-encoding ----------

def process(raw):
    """Uploaded bytes -> a clean 480×480 WebP, or raises ImageRejected."""

    from PIL import Image, ImageOps, UnidentifiedImageError

    if not raw:
        raise ImageRejected("Choose a picture to upload.")
    if len(raw) > MAX_BYTES:
        raise ImageRejected("That picture is over 5 MB.")
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        probe = Image.open(io.BytesIO(raw))
        fmt = probe.format
        width, height = probe.size
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ImageRejected("That file isn't a picture Bluff can use. Use a JPG, PNG or WebP.")
    if fmt not in ALLOWED_FORMATS:
        raise ImageRejected("Use a JPG, PNG or WebP picture.")
    if width < MIN_SIDE or height < MIN_SIDE:
        raise ImageRejected("That picture is too small (at least 64×64).")
    if width > MAX_SIDE or height > MAX_SIDE or width * height > MAX_PIXELS:
        raise ImageRejected("That picture is too large (at most 4000×4000).")
    try:
        probe.verify()
        image = Image.open(io.BytesIO(raw))
        image.load()
        if getattr(image, "n_frames", 1) > 1:
            image.seek(0)
        image = ImageOps.exif_transpose(image)
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGBA" if "A" in image.getbands() or image.mode == "P" else "RGB")
        side = min(image.size)
        left, top = (image.width - side) // 2, max(0, (image.height - side) // 4)   # keep faces: bias upward
        image = image.crop((left, top, left + side, top + side)).resize((OUTPUT_SIDE, OUTPUT_SIDE), Image.LANCZOS)
        out = io.BytesIO()
        image.save(out, format="WEBP", quality=85, method=4)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ImageRejected("That picture looks damaged. Try another one.")
    return out.getvalue()


def _process_and_check(raw):
    clean = process(raw)
    if flagged(clean):
        raise ImageRejected("That picture can't be used. Please choose a different one.")
    return clean


async def checked_image(raw):
    """Resize and moderate an upload in a worker thread, so the moderation call (up to 15 s)
    never stalls other requests. Raises a 400 with the reason if the picture can't be used."""
    from starlette.concurrency import run_in_threadpool
    try:
        return await run_in_threadpool(_process_and_check, raw)
    except ImageRejected as error:
        raise HTTPException(status_code=400, detail=str(error))


async def _read_limited(request: Request):
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="That picture is over 5 MB.")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BYTES:
            raise HTTPException(status_code=413, detail="That picture is over 5 MB.")
        chunks.append(chunk)
    return b"".join(chunks)


def _player_id_or_404(player_id):
    player_id = str(player_id)
    if not player_id.isdigit() or len(player_id) > 20:
        raise HTTPException(status_code=404, detail="Player not found.")
    return player_id


# ---------- API ----------

@router.get("")
def my_headshots(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.execute(select(CustomHeadshot.player_id, CustomHeadshot.sha256).where(CustomHeadshot.user_id == user.id)).all()
    return {"enabled": moderation_mode() is not None, "headshots": {pid: sha[:12] for pid, sha in rows}}


@router.get("/{player_id}")
def get_headshot(player_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    row = db.scalar(select(CustomHeadshot).where(CustomHeadshot.user_id == user.id,
                                                 CustomHeadshot.player_id == _player_id_or_404(player_id)))
    if row is None:
        raise HTTPException(status_code=404, detail="No custom headshot.")
    return Response(content=row.image, media_type="image/webp", headers={
        "Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline", "Content-Security-Policy": "default-src 'none'",
    })


@router.put("/{player_id}")
async def upload_headshot(player_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    player_id = _player_id_or_404(player_id)
    enforce(request, "headshot-upload", limit=10, window_seconds=3600)
    enforce(request, "headshot-upload-user", limit=10, window_seconds=3600, extra=user.id)
    follows = db.scalar(select(Follow).where(Follow.user_id == user.id, Follow.kind == "player", Follow.target_id == player_id))
    if follows is None:
        raise HTTPException(status_code=403, detail="Follow this player to give them a custom headshot.")
    if moderation_mode() is None:
        raise HTTPException(status_code=503, detail="Custom headshots aren't turned on yet.")
    raw = await _read_limited(request)
    clean = await checked_image(raw)
    row = db.scalar(select(CustomHeadshot).where(CustomHeadshot.user_id == user.id, CustomHeadshot.player_id == player_id))
    if row is None:
        stored = db.scalar(select(func.count()).select_from(CustomHeadshot).where(CustomHeadshot.user_id == user.id)) or 0
        if stored >= MAX_STORED:
            raise HTTPException(status_code=400, detail=f"You can keep up to {MAX_STORED} custom headshots. Remove one first.")
        row = CustomHeadshot(user_id=user.id, player_id=player_id)
        db.add(row)
    row.image = clean
    row.content_type = "image/webp"
    row.sha256 = hashlib.sha256(clean).hexdigest()
    row.updated_at = utcnow()
    db.commit()
    return {"player_id": player_id, "version": row.sha256[:12], "updated_at": iso(row.updated_at)}


@router.delete("/{player_id}", status_code=204)
def revert_headshot(player_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    row = db.scalar(select(CustomHeadshot).where(CustomHeadshot.user_id == user.id,
                                                 CustomHeadshot.player_id == _player_id_or_404(player_id)))
    if row is not None:
        db.delete(row)
        db.commit()
    return None
