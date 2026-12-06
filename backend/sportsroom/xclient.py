"""Posting to X (official API v2): upload one image, create one post. Nothing else
(no replies, reposts, likes or follows).

Authentication (backend only):
  OAuth 2.0 user context, the only option for X apps created on or after Dec 1, 2026:
    X_CLIENT_ID and X_CLIENT_SECRET on the server, then an admin clicks "Connect X account" in
    the Content Studio once (Authorization Code + PKCE, scopes below). X's token generator in the
    developer console can't grant media.write, which image uploads need, so the sign-in is required.
    Tokens are kept in the database (never sent to a browser) and refreshed automatically;
    X rotates the refresh token on every refresh and the newest one is saved each time.
    (X_OAUTH2_REFRESH_TOKEN still works as a fallback for a token obtained elsewhere.)
  OAuth 1.0a user context, older apps only: X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET.
  Reading other accounts' public posts (news sources): X_BEARER_TOKEN (app-only).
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


SCOPES = "tweet.read tweet.write users.read media.write offline.access"
AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
CONNECT_WINDOW = 600          # seconds an admin has to finish the X sign-in


def _saved(db):
    if db is None:
        return {}
    from sportsroom import config
    return config.get_setting(db, "x_oauth2", {}) or {}


def mode(db=None):
    if all(os.getenv(k, "").strip() for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")):
        return "oauth1"
    if os.getenv("X_CLIENT_ID", "").strip() and (_saved(db).get("refresh_token") or os.getenv("X_OAUTH2_REFRESH_TOKEN", "").strip()):
        return "oauth2"
    return None


def status(db=None):
    m = mode(db)
    saved = _saved(db)
    handle = os.getenv("X_ACCOUNT_HANDLE", "").strip().lstrip("@")
    scopes = (saved.get("scope") or "").split()
    return {"connected": m is not None, "auth": m, "handle": handle or None,
            "account": saved.get("username"), "connected_at": saved.get("connected_at"),
            "images": m == "oauth1" or "media.write" in scopes if saved.get("scope") else m == "oauth1" or None,
            "can_connect": bool(os.getenv("X_CLIENT_ID", "").strip()),
            "handle_mismatch": bool(handle and saved.get("username") and saved["username"].lower() != handle.lower()),
            "news_reader": bool(os.getenv("X_BEARER_TOKEN", "").strip())}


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


# ---------- OAuth 2.0: one-time "Connect X account" (Authorization Code + PKCE) ----------

def _client_auth(data, headers):
    client_id = os.getenv("X_CLIENT_ID", "").strip()
    secret = os.getenv("X_CLIENT_SECRET", "").strip()
    if secret:       # confidential client ("Web App, Automated App or Bot"): HTTP Basic
        headers["Authorization"] = "Basic " + base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    else:
        data["client_id"] = client_id


def start_connect(db, redirect_uri, user_id=None):
    """The X sign-in URL. The state and PKCE verifier stay on the server for 10 minutes, single use."""
    from sportsroom import config
    client_id = os.getenv("X_CLIENT_ID", "").strip()
    if not client_id:
        raise XError("Add X_CLIENT_ID and X_CLIENT_SECRET to the backend environment first.")
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    config.put_setting(db, "x_oauth2_pending", {"state": state, "verifier": verifier, "redirect_uri": redirect_uri,
                                                 "at": time.time(), "user_id": user_id})
    db.commit()
    query = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "scope": SCOPES,
             "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote)


def finish_connect(db, code, state):
    """Exchange X's code for tokens and remember which account was connected. Returns the @username."""
    from sportsroom import config
    pending = config.get_setting(db, "x_oauth2_pending", {}) or {}
    if not state or not pending.get("state") or not secrets.compare_digest(str(state), str(pending["state"])):
        raise XError("This X sign-in link isn't valid (it may have been used already). Start again from the Content Studio.")
    config.put_setting(db, "x_oauth2_pending", {})       # single use, whatever happens next
    db.commit()
    if time.time() - float(pending.get("at") or 0) > CONNECT_WINDOW:
        raise XError("The X sign-in took too long. Start again from the Content Studio.")
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": pending["redirect_uri"],
            "code_verifier": pending["verifier"]}
    _client_auth(data, headers)
    try:
        r = requests.post(f"{API}/2/oauth2/token", data=data, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as error:
        raise XError(f"Couldn't reach X to finish connecting: {error}") from error
    if r.status_code != 200:
        raise XError(f"X didn't accept the sign-in ({r.status_code}): {_problem(r)}", status=r.status_code)
    body = r.json()
    if not body.get("refresh_token"):
        raise XError("X didn't return a refresh token (offline.access wasn't granted). Try connecting again.")
    saved = {"access_token": body["access_token"], "refresh_token": body["refresh_token"],
             "expires_at": time.time() + int(body.get("expires_in", 7200)), "scope": body.get("scope") or SCOPES,
             "connected_at": utcnow().isoformat() + "Z", "connected_by": pending.get("user_id")}
    try:
        me = requests.get(f"{API}/2/users/me", headers={"Authorization": f"Bearer {body['access_token']}"}, timeout=TIMEOUT)
        if me.status_code == 200:
            info = (me.json() or {}).get("data") or {}
            saved.update(username=info.get("username"), user_id=info.get("id"))
    except requests.RequestException:
        pass
    config.put_setting(db, "x_oauth2", saved)
    db.commit()
    return saved.get("username")


def disconnect(db):
    """Forget the saved X tokens (and ask X to revoke the refresh token; best effort)."""
    from sportsroom import config
    saved = _saved(db)
    if saved.get("refresh_token"):
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        data = {"token": saved["refresh_token"], "token_type_hint": "refresh_token"}
        _client_auth(data, headers)
        try:
            requests.post(f"{API}/2/oauth2/revoke", data=data, headers=headers, timeout=10)
        except requests.RequestException:
            pass
    config.put_setting(db, "x_oauth2", {})
    db.commit()


# ---------- OAuth 2.0 (refresh-token rotation) ----------

def _oauth2_token(db):
    from sportsroom import config

    saved = config.get_setting(db, "x_oauth2", {}) or {}
    if saved.get("access_token") and saved.get("expires_at", 0) > time.time() + 60:
        return saved["access_token"]
    refresh = saved.get("refresh_token") or os.getenv("X_OAUTH2_REFRESH_TOKEN", "").strip()
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    data = {"grant_type": "refresh_token", "refresh_token": refresh}
    _client_auth(data, headers)
    try:
        r = requests.post(f"{API}/2/oauth2/token", data=data, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as error:
        raise XError(f"Couldn't reach X to refresh the login: {error}") from error
    if r.status_code != 200:
        raise XError(f"X refused the saved login ({r.status_code}). Reconnect the X account in the Content Studio.", status=r.status_code)
    body = r.json()
    config.put_setting(db, "x_oauth2", {**saved, "access_token": body["access_token"], "refresh_token": body.get("refresh_token") or refresh,
                                         "expires_at": time.time() + int(body.get("expires_in", 7200)),
                                         "scope": body.get("scope") or saved.get("scope")})
    db.commit()   # a rotated refresh token must never be lost
    return body["access_token"]


def _auth(db, method, url):
    m = mode(db)
    if m == "oauth1":
        return {"Authorization": oauth1_header(method, url)}
    if m == "oauth2":
        return {"Authorization": f"Bearer {_oauth2_token(db)}"}
    raise XError("X isn't connected. Connect the X account in the Content Studio.")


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


# ---------- Reading public posts (news sources; app-only Bearer Token) ----------

def _bearer():
    token = os.getenv("X_BEARER_TOKEN", "").strip()
    if not token:
        raise XError("Reading news sources needs X_BEARER_TOKEN (the app's Bearer Token) in the backend environment.")
    return {"Authorization": f"Bearer {token}"}


def user_id_for(db, username):
    """X's numeric id for @username (looked up once, then remembered)."""
    from sportsroom import config
    cache = config.get_setting(db, "x_user_ids", {}) or {}
    key = username.lower().lstrip("@")
    if cache.get(key):
        return cache[key]
    try:
        r = requests.get(f"{API}/2/users/by/username/{urllib.parse.quote(key)}", headers=_bearer(), timeout=TIMEOUT)
    except requests.RequestException as error:
        raise XError(f"Couldn't reach X: {error}") from error
    if r.status_code != 200:
        raise XError(f"X couldn't look up @{key} ({r.status_code}): {_problem(r)}", status=r.status_code)
    uid = ((r.json() or {}).get("data") or {}).get("id")
    if not uid:
        raise XError(f"X has no account @{key}.")
    cache[key] = uid
    config.put_setting(db, "x_user_ids", cache)
    return uid


def recent_posts(db, username, since_id=None, max_results=20):
    """New original posts by @username since since_id, oldest first. Replies and reposts are left out.
    X bills per post returned (pay-per-use), so asking only for what's new keeps it cheap."""
    uid = user_id_for(db, username)
    params = {"max_results": max(5, min(100, max_results)), "exclude": "retweets,replies",
              "tweet.fields": "created_at,entities,referenced_tweets,note_tweet"}
    if since_id:
        params["since_id"] = since_id
    try:
        r = requests.get(f"{API}/2/users/{uid}/tweets", headers=_bearer(), params=params, timeout=TIMEOUT)
    except requests.RequestException as error:
        raise XError(f"Couldn't reach X: {error}") from error
    if r.status_code == 429:
        raise XError("X's rate limit for reading posts was reached; Bluff will try again later.", status=429)
    if r.status_code != 200:
        raise XError(f"X refused the timeline request ({r.status_code}): {_problem(r)}", status=r.status_code)
    out = []
    for t in (r.json() or {}).get("data") or []:
        text = ((t.get("note_tweet") or {}).get("text")) or t.get("text") or ""   # long posts carry the full text here
        out.append({"id": str(t["id"]), "text": text, "created_at": t.get("created_at"),
                    "url": f"https://x.com/{username.lstrip('@')}/status/{t['id']}",
                    "quote": any(ref.get("type") == "quoted" for ref in t.get("referenced_tweets") or [])})
    out.sort(key=lambda p: int(p["id"]))
    return out
