"""Posting to X (official API v2): upload one image, create one post. Nothing else
(no replies, reposts, likes or follows).

Authentication, chosen by which environment variables are set (backend only):
  OAuth 1.0a user context (recommended for one Bluff account; tokens don't expire):
    X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET
  OAuth 2.0 user context (scopes tweet.write users.read media.write offline.access):
    X_CLIENT_ID, X_CLIENT_SECRET (only for confidential clients), X_OAUTH2_REFRESH_TOKEN
    X rotates the refresh token on every refresh, so the newest one is kept in the database.
Optional: X_ACCOUNT_HANDLE (without @) for post links.

Pricing checked Dec 2026 (pay-per-use): a post is $0.015; a post containing a URL is $0.20,
so Bluff never puts links in captions. X lists no separate charge for the image upload.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse
from datetime import timedelta

import requests

from models import utcnow

API = "https://api.x.com"
TIMEOUT = 30


class XError(Exception):
    """definite=True: X certainly did not create anything (safe to retry).
    definite=False: the outcome is unknown (timeout, connection drop, 5xx after sending)."""

    def __init__(self, message, definite=True, status=None):
        super().__init__(message)
        self.definite = definite
        self.status = status


def mode():
    if all(os.getenv(k, "").strip() for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")):
        return "oauth1"
    if os.getenv("X_CLIENT_ID", "").strip() and os.getenv("X_OAUTH2_REFRESH_TOKEN", "").strip():
        return "oauth2"
    return None


def status():
    m = mode()
    handle = os.getenv("X_ACCOUNT_HANDLE", "").strip().lstrip("@")
    return {"connected": m is not None, "auth": m, "handle": handle or None}


def post_url(post_id):
    handle = os.getenv("X_ACCOUNT_HANDLE", "").strip().lstrip("@")
    return f"https://x.com/{handle}/status/{post_id}" if handle else f"https://x.com/i/web/status/{post_id}"


# ---------- OAuth 1.0a (HMAC-SHA1) ----------

def _pct(s):
    return urllib.parse.quote(str(s), safe="~")


def oauth1_header(method, url, query=None, form=None, nonce=None, timestamp=None):
    """The Authorization header for one request. Only query and urlencoded form params are signed
    (JSON and multipart bodies are not part of the signature)."""
    oauth = {
        "oauth_consumer_key": os.getenv("X_API_KEY", "").strip(),
        "oauth_nonce": nonce or secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(timestamp or int(time.time())),
        "oauth_token": os.getenv("X_ACCESS_TOKEN", "").strip(),
        "oauth_version": "1.0",
    }
    params = {**(query or {}), **(form or {}), **oauth}
    encoded = "&".join(f"{k}={v}" for k, v in sorted((_pct(k), _pct(v)) for k, v in params.items()))
    base = "&".join([method.upper(), _pct(url.split("?")[0]), _pct(encoded)])
    key = f"{_pct(os.getenv('X_API_SECRET', '').strip())}&{_pct(os.getenv('X_ACCESS_TOKEN_SECRET', '').strip())}"
    oauth["oauth_signature"] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(oauth.items()))


# ---------- OAuth 2.0 (refresh-token rotation) ----------

def _oauth2_token(db):
    from sportsroom import config

    saved = config.get_setting(db, "x_oauth2", {}) or {}
    if saved.get("access_token") and saved.get("expires_at", 0) > time.time() + 60:
        return saved["access_token"]
    refresh = saved.get("refresh_token") or os.getenv("X_OAUTH2_REFRESH_TOKEN", "").strip()
    client_id = os.getenv("X_CLIENT_ID", "").strip()
    secret = os.getenv("X_CLIENT_SECRET", "").strip()
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    data = {"grant_type": "refresh_token", "refresh_token": refresh}
    if secret:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    else:
        data["client_id"] = client_id
    try:
        r = requests.post(f"{API}/2/oauth2/token", data=data, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as error:
        raise XError(f"Couldn't reach X to refresh the login: {error}") from error
    if r.status_code != 200:
        raise XError(f"X refused the saved login ({r.status_code}). Reconnect the X account and update X_OAUTH2_REFRESH_TOKEN.", status=r.status_code)
    body = r.json()
    config.put_setting(db, "x_oauth2", {"access_token": body["access_token"], "refresh_token": body.get("refresh_token") or refresh,
                                         "expires_at": time.time() + int(body.get("expires_in", 7200))})
    db.commit()   # a rotated refresh token must never be lost
    return body["access_token"]


def _auth(db, method, url):
    m = mode()
    if m == "oauth1":
        return {"Authorization": oauth1_header(method, url)}
    if m == "oauth2":
        return {"Authorization": f"Bearer {_oauth2_token(db)}"}
    raise XError("X isn't connected. Add the X credentials to the backend environment.")


def _problem(r):
    try:
        body = r.json()
    except ValueError:
        return r.text[:300]
    detail = body.get("detail") or body.get("title") or ""
    errors = body.get("errors") or []
    if errors:
        detail = "; ".join(str(e.get("message") or e.get("detail") or e) for e in errors[:3]) or detail
    return str(detail)[:300] or json.dumps(body)[:300]


# ---------- The two calls Bluff makes ----------

def upload_image(db, data, mime="image/jpeg"):
    url = f"{API}/2/media/upload"
    try:
        r = requests.post(url, headers=_auth(db, "POST", url), timeout=TIMEOUT,
                          files={"media": ("poster.jpg", data, mime)}, data={"media_category": "tweet_image"})
    except requests.RequestException as error:
        # Nothing is public until the post is created, so an unknown upload is safe to retry.
        raise XError(f"Couldn't upload the poster to X: {error}") from error
    if r.status_code >= 300:
        raise XError(f"X refused the poster upload ({r.status_code}): {_problem(r)}", status=r.status_code)
    media = (r.json() or {}).get("data") or {}
    media_id = media.get("id") or media.get("media_id_string")
    if not media_id:
        raise XError("X didn't return a media id for the poster.")
    return str(media_id)


def create_post(db, text, media_id):
    url = f"{API}/2/tweets"
    try:
        r = requests.post(url, headers={**_auth(db, "POST", url), "Content-Type": "application/json"}, timeout=TIMEOUT,
                          data=json.dumps({"text": text, "media": {"media_ids": [media_id]}}))
    except requests.Timeout as error:
        raise XError("X didn't answer in time. The post may or may not exist.", definite=False) from error
    except requests.ConnectionError as error:
        raise XError(f"The connection to X dropped: {error}. The post may or may not exist.", definite=False) from error
    if r.status_code >= 500:
        raise XError(f"X had a server error ({r.status_code}). The post may or may not exist.", definite=False, status=r.status_code)
    if r.status_code >= 300:
        raise XError(f"X refused the post ({r.status_code}): {_problem(r)}", status=r.status_code)
    post = (r.json() or {}).get("data") or {}
    if not post.get("id"):
        raise XError("X accepted the request but returned no post id. Check the account before retrying.", definite=False)
    return str(post["id"])
