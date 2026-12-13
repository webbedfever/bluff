"""
People on Bluff: profiles, friends, group invitations and the Inbox.

- Profile: a display name and a picture. The picture goes through the same
  checks as custom player headshots (headshots.process: real format, size and
  dimension limits, re-drawn as a clean 480×480 WebP; then image moderation).
  Usernames never change here: they stay the account's identity.
- Private nicknames: a name you give a friend or group member. Only you see it.
- Friends: requests need the other person's yes. One pending request per pair
  (the database refuses a second); if they'd already asked you, asking them
  back simply accepts. "Block all requests" stops new requests and invitations.
- Presence: the page sends a heartbeat every minute while it's open; someone
  is "online" if Bluff heard from them in the last 150 seconds.
- Group invitations: a member invites a friend; the friend joins only by
  accepting. One pending invitation per person per group; they expire after
  seven days.
- Inbox: every notification, including requests you can accept or decline
  right there. A request's notification and the Friends tab read the same
  rows, so answering in one place updates the other.
"""

import hashlib
from datetime import timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import headshots
import moderation
import notify as notify_module
import activity
from accounts import StrictModel, current_user, iso, verified_user
from security import hash_token
from db import get_db
from groups import MAX_GROUP_MEMBERS, MAX_GROUPS_PER_USER, event, hub
from models import (FriendRequest, Friendship, Group, GroupInvite, GroupMember, Notification, PersonNickname, User,
                    UserProfile, UserSetting, utcnow)
from rate_limit import enforce

router = APIRouter(prefix="/api", tags=["social"])

ONLINE_SECONDS = 150
INVITE_DAYS = 7
MAX_FRIENDS = 300


# =========================================================
# Names and pictures
# =========================================================

def avatar_url(user_id, version):
    return f"/api/avatars/{user_id}/{version}" if version else None


def people(db, viewer_id, ids):
    """{user_id: {"id", "username", "display_name", "nickname", "name", "avatar", "online"}} for a set of people."""

    ids = {i for i in ids if i}
    if not ids:
        return {}
    rows = db.execute(
        select(User.id, User.username, UserProfile.display_name, UserProfile.avatar_version, UserProfile.last_seen_at)
        .outerjoin(UserProfile, UserProfile.user_id == User.id).where(User.id.in_(ids))
    ).all()
    nicks = {}
    if viewer_id:
        nicks = dict(db.execute(select(PersonNickname.target_id, PersonNickname.nickname)
                                .where(PersonNickname.owner_id == viewer_id, PersonNickname.target_id.in_(ids))).all())
    now = utcnow()
    out = {}
    for uid, username, display, version, seen in rows:
        nickname = nicks.get(uid)
        out[uid] = {
            "id": uid, "username": username, "display_name": display, "nickname": nickname,
            "name": nickname or display or username,
            "avatar": avatar_url(uid, version),
            "online": bool(seen and (now - seen).total_seconds() <= ONLINE_SECONDS),
        }
    return out


def labels(db, viewer_id, ids):
    """{user_id: the name this viewer sees} (their private nickname, else the display name, else the username)."""
    return {uid: p["name"] for uid, p in people(db, viewer_id, ids).items()}


def _profile(db, user_id, create=False):
    row = db.get(UserProfile, user_id)
    if row is None and create:
        row = UserProfile(user_id=user_id)
        db.add(row)
    return row


def are_friends(db, a, b):
    lo, hi = sorted((a, b))
    return db.scalar(select(Friendship.id).where(Friendship.user_a == lo, Friendship.user_b == hi)) is not None


def friend_ids(db, user_id):
    rows = db.execute(select(Friendship.user_a, Friendship.user_b)
                      .where(or_(Friendship.user_a == user_id, Friendship.user_b == user_id))).all()
    return [b if a == user_id else a for a, b in rows]


def blocks_requests(db, user_id):
    row = db.get(UserSetting, user_id)
    return bool(row and row.block_requests)


# =========================================================
# My profile
# =========================================================

class DisplayNameBody(StrictModel):
    display_name: str = Field(max_length=60)


class NicknameBody(StrictModel):
    nickname: str = Field(max_length=60)


@router.get("/profile")
def my_profile(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    row = _profile(db, user.id)
    return {"id": user.id, "username": user.username, "display_name": row.display_name if row else None,
            "avatar": avatar_url(user.id, row.avatar_version if row else None),
            "avatar_uploads": headshots.moderation_mode() is not None}


@router.put("/profile/display-name")
def set_display_name(body: DisplayNameBody, request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    enforce(request, "display-name", limit=10, window_seconds=600, extra=user.id)
    text = body.display_name.strip()
    row = _profile(db, user.id, create=True)
    if not text:
        row.display_name = None
    else:
        try:
            row.display_name = moderation.clean(text)
        except moderation.NicknameError as error:
            raise HTTPException(status_code=422, detail=str(error))
    row.updated_at = utcnow()
    db.commit()
    return my_profile(user, db)


@router.put("/profile/avatar")
async def upload_avatar(request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    enforce(request, "avatar-upload", limit=10, window_seconds=3600)
    enforce(request, "avatar-upload-user", limit=10, window_seconds=3600, extra=user.id)
    if headshots.moderation_mode() is None:
        raise HTTPException(status_code=503, detail="Profile pictures are turned off on the server right now (image checking isn't set up).")
    raw = await headshots._read_limited(request)
    clean = await headshots.checked_image(raw)
    row = _profile(db, user.id, create=True)
    row.avatar = clean
    row.avatar_version = hashlib.sha256(clean).hexdigest()[:16]
    row.updated_at = utcnow()
    db.commit()
    return my_profile(user, db)


@router.delete("/profile/avatar")
def revert_avatar(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    row = _profile(db, user.id)
    if row is not None and row.avatar is not None:
        row.avatar = None
        row.avatar_version = None
        row.updated_at = utcnow()
        db.commit()
    return my_profile(user, db)


@router.get("/avatars/{user_id}/{version}")
def get_avatar(user_id: str, version: str, db: Session = Depends(get_db)):
    """A profile picture. The address includes the picture's fingerprint, so it only works for the current one."""
    row = db.get(UserProfile, user_id) if len(user_id) <= 32 else None
    if row is None or row.avatar is None or row.avatar_version != version:
        raise HTTPException(status_code=404, detail="No picture.")
    return Response(content=row.avatar, media_type="image/webp", headers={
        "Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'",
    })


@router.post("/presence", status_code=204)
def heartbeat(user: User = Depends(current_user), db: Session = Depends(get_db),
              authorization: str | None = Header(default=None)):
    """Once a minute while a Bluff page is open and visible. Friends' online dot, plus admin Analytics
    activity (activity.py): writes only what's due, so at most a few small writes a minute per person.
    Accounts that haven't verified their email send it too now (they still can't see or be seen online
    by anyone: Friends needs a verified account)."""
    token_hash = hash_token(authorization[7:].strip()) if authorization and authorization.lower().startswith("bearer ") else None
    if activity.record_heartbeat(db, user, token_hash):
        db.commit()
    return Response(status_code=204)


# =========================================================
# Other people
# =========================================================

def relationship(db, viewer_id, other_id):
    if viewer_id == other_id:
        return {"state": "self"}
    if are_friends(db, viewer_id, other_id):
        return {"state": "friends"}
    lo, hi = sorted((viewer_id, other_id))
    pending = db.scalar(select(FriendRequest).where(FriendRequest.pending_key == f"{lo}:{hi}"))
    if pending is not None:
        return {"state": "sent" if pending.sender_id == viewer_id else "received", "request_id": pending.id}
    return {"state": "none"}


@router.get("/users/search")
def search_users(q: str, request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    enforce(request, "user-search", limit=60, window_seconds=60, extra=user.id)
    text = q.strip()
    if len(text) < 2:
        return {"users": []}
    key = text.lower().lstrip("@")
    rows = db.scalars(
        select(User.id).where(User.email_verified_at.is_not(None), User.id != user.id,
                              or_(User.id == text, User.username_key.like(f"{key.replace('%', '').replace('_', '')}%")))
        .order_by(func.length(User.username_key)).limit(8)
    ).all()
    found = people(db, user.id, rows)
    return {"users": [{**found[uid], "relationship": relationship(db, user.id, uid)} for uid in rows if uid in found]}


@router.get("/users/{user_id}")
def public_profile(user_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    other = db.get(User, user_id)
    if other is None or other.email_verified_at is None:
        raise HTTPException(status_code=404, detail="That account doesn't exist.")
    info = people(db, user.id, [user_id])[user_id]
    groups_in_common = db.scalar(
        select(func.count()).select_from(GroupMember).where(
            GroupMember.user_id == user_id,
            GroupMember.group_id.in_(select(GroupMember.group_id).where(GroupMember.user_id == user.id)))
    ) or 0
    rel = relationship(db, user.id, user_id)
    return {**info, "member_since": iso(other.created_at), "relationship": rel,
            "online": info["online"] if rel["state"] in ("friends", "self") else None,   # only friends see this
            "groups_in_common": groups_in_common if user_id != user.id else None}


@router.put("/users/{user_id}/nickname")
def set_person_nickname(user_id: str, body: NicknameBody, request: Request, user: User = Depends(verified_user),
                        db: Session = Depends(get_db)):
    enforce(request, "person-nickname", limit=20, window_seconds=300, extra=user.id)
    if user_id == user.id or db.get(User, user_id) is None:
        raise HTTPException(status_code=404, detail="That account doesn't exist.")
    shares_group = db.scalar(select(GroupMember.id).where(
        GroupMember.user_id == user_id,
        GroupMember.group_id.in_(select(GroupMember.group_id).where(GroupMember.user_id == user.id))).limit(1))
    if not are_friends(db, user.id, user_id) and not shares_group:
        raise HTTPException(status_code=403, detail="You can give nicknames to friends and people in your groups.")
    text = body.nickname.strip()
    row = db.scalar(select(PersonNickname).where(PersonNickname.owner_id == user.id, PersonNickname.target_id == user_id))
    if not text:
        if row is not None:
            db.delete(row)
    else:
        try:
            text = moderation.clean(text)
        except moderation.NicknameError as error:
            raise HTTPException(status_code=422, detail=str(error))
        if row is None:
            db.add(PersonNickname(owner_id=user.id, target_id=user_id, nickname=text))
        else:
            row.nickname = text
            row.updated_at = utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return people(db, user.id, [user_id])[user_id]


@router.delete("/users/{user_id}/nickname")
def clear_person_nickname(user_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    db.execute(delete(PersonNickname).where(PersonNickname.owner_id == user.id, PersonNickname.target_id == user_id))
    db.commit()
    info = people(db, user.id, [user_id])
    return info.get(user_id) or {}


# =========================================================
# Friends
# =========================================================

class FriendRequestBody(StrictModel):
    user_id: str | None = Field(default=None, max_length=32)
    username: str | None = Field(default=None, max_length=30)


def _request_payload(db, viewer_id, row, others):
    other_id = row.recipient_id if row.sender_id == viewer_id else row.sender_id
    return {"id": row.id, "direction": "outgoing" if row.sender_id == viewer_id else "incoming",
            "user": others.get(other_id), "created_at": iso(row.created_at)}


def friends_payload(db, user):
    ids = friend_ids(db, user.id)
    pending = db.scalars(select(FriendRequest).where(
        FriendRequest.status == "pending",
        or_(FriendRequest.sender_id == user.id, FriendRequest.recipient_id == user.id)).order_by(FriendRequest.id.desc())).all()
    others = people(db, user.id, set(ids) | {r.sender_id for r in pending} | {r.recipient_id for r in pending})
    friends = sorted((others[i] for i in ids if i in others),
                     key=lambda p: (not p["online"], p["name"].lower(), p["username"].lower()))
    return {
        "friends": friends,
        "incoming": [_request_payload(db, user.id, r, others) for r in pending if r.recipient_id == user.id],
        "outgoing": [_request_payload(db, user.id, r, others) for r in pending if r.sender_id == user.id],
        "online_seconds": ONLINE_SECONDS,
    }


@router.get("/friends")
def my_friends(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    return friends_payload(db, user)


def _accept_friend(db, row):
    lo, hi = sorted((row.sender_id, row.recipient_id))
    row.status = "accepted"
    row.pending_key = None
    row.responded_at = utcnow()
    if not db.scalar(select(Friendship.id).where(Friendship.user_a == lo, Friendship.user_b == hi)):
        db.add(Friendship(user_a=lo, user_b=hi))
    notify_module.resolve_action(db, "friend_request", row.id, "accepted")


@router.post("/friends/requests", status_code=201)
def send_friend_request(body: FriendRequestBody, request: Request, user: User = Depends(verified_user),
                        db: Session = Depends(get_db)):
    enforce(request, "friend-request", limit=20, window_seconds=3600, extra=user.id)
    other = None
    if body.user_id:
        other = db.get(User, body.user_id.strip())
    elif body.username:
        other = db.scalar(select(User).where(User.username_key == body.username.strip().lstrip("@").lower()))
    if other is None or other.email_verified_at is None:
        raise HTTPException(status_code=404, detail="No Bluff account matches that.")
    if other.id == user.id:
        raise HTTPException(status_code=400, detail="That's you.")
    if are_friends(db, user.id, other.id):
        raise HTTPException(status_code=409, detail="You're already friends.")
    lo, hi = sorted((user.id, other.id))
    pending = db.scalar(select(FriendRequest).where(FriendRequest.pending_key == f"{lo}:{hi}"))
    if pending is not None and pending.sender_id == user.id:
        raise HTTPException(status_code=409, detail="Your friend request is already pending.")
    if pending is not None:
        # They'd already asked you: asking back is a yes.
        _accept_friend(db, pending)
        notify_module.notify(db, other.id, "friend_requests", f"{user.username} accepted your friend request",
                             link=f"#users/{user.id}", actor_id=user.id, kind="friend_accepted")
        db.commit()
        return {"status": "friends", **friends_payload(db, user)}
    if blocks_requests(db, other.id):
        raise HTTPException(status_code=403, detail=f"{other.username} isn't accepting friend requests right now.")
    if len(friend_ids(db, user.id)) >= MAX_FRIENDS:
        raise HTTPException(status_code=409, detail=f"You can have up to {MAX_FRIENDS} friends.")
    row = FriendRequest(sender_id=user.id, recipient_id=other.id, pending_key=f"{lo}:{hi}")
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A friend request between you two is already pending.")
    notify_module.notify(db, other.id, "friend_requests", f"{user.username} wants to be your friend",
                         link="#friends", actor_id=user.id, action_kind="friend_request", action_id=row.id)
    db.commit()
    return {"status": "sent", **friends_payload(db, user)}


def _pending_request(db, request_id, user, as_recipient=True):
    row = db.get(FriendRequest, request_id)
    if row is None or (row.recipient_id if as_recipient else row.sender_id) != user.id:
        raise HTTPException(status_code=404, detail="That request isn't there anymore.")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail=f"That request was already {row.status}.")
    return row


@router.post("/friends/requests/{request_id}/accept")
def accept_friend_request(request_id: int, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    row = _pending_request(db, request_id, user)
    changed = db.execute(update(FriendRequest).where(FriendRequest.id == row.id, FriendRequest.status == "pending")
                         .values(status="accepting")).rowcount
    if changed != 1:
        raise HTTPException(status_code=409, detail="That request was already answered.")
    _accept_friend(db, row)
    notify_module.notify(db, row.sender_id, "friend_requests", f"{user.username} accepted your friend request",
                         link=f"#users/{user.id}", actor_id=user.id, kind="friend_accepted")
    db.commit()
    return friends_payload(db, user)


@router.post("/friends/requests/{request_id}/decline")
def decline_friend_request(request_id: int, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    row = _pending_request(db, request_id, user)
    changed = db.execute(update(FriendRequest).where(FriendRequest.id == row.id, FriendRequest.status == "pending")
                         .values(status="declined", pending_key=None, responded_at=utcnow())).rowcount
    if changed != 1:
        raise HTTPException(status_code=409, detail="That request was already answered.")
    notify_module.resolve_action(db, "friend_request", row.id, "declined")
    db.commit()
    return friends_payload(db, user)


@router.delete("/friends/requests/{request_id}")
def cancel_friend_request(request_id: int, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    row = _pending_request(db, request_id, user, as_recipient=False)
    db.execute(update(FriendRequest).where(FriendRequest.id == row.id, FriendRequest.status == "pending")
               .values(status="canceled", pending_key=None, responded_at=utcnow()))
    notify_module.resolve_action(db, "friend_request", row.id, "canceled")
    db.commit()
    return friends_payload(db, user)


@router.delete("/friends/{user_id}")
def remove_friend(user_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    lo, hi = sorted((user.id, user_id))
    db.execute(delete(Friendship).where(Friendship.user_a == lo, Friendship.user_b == hi))
    db.commit()
    return friends_payload(db, user)


# =========================================================
# Group invitations
# =========================================================

class InviteBody(StrictModel):
    user_id: str = Field(max_length=32)


def expire_invites(db, now=None):
    now = now or utcnow()
    expired = db.scalars(select(GroupInvite.id).where(GroupInvite.status == "pending", GroupInvite.expires_at <= now)).all()
    if expired:
        db.execute(update(GroupInvite).where(GroupInvite.id.in_(expired))
                   .values(status="expired", pending_key=None, responded_at=now))
        for invite_id in expired:
            notify_module.resolve_action(db, "group_invite", invite_id, "expired")
        db.commit()
    return len(expired)


def _member(db, group_id, user_id):
    return db.scalar(select(GroupMember.id).where(GroupMember.group_id == group_id, GroupMember.user_id == user_id)) is not None


@router.get("/groups/{group_id}/invitable")
def invitable_friends(group_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    group = db.get(Group, group_id)
    if group is None or not _member(db, group_id, user.id):
        raise HTTPException(status_code=404, detail="Group not found, or you're not a member.")
    expire_invites(db)
    ids = friend_ids(db, user.id)
    found = people(db, user.id, ids)
    members = set(db.scalars(select(GroupMember.user_id).where(GroupMember.group_id == group_id)).all())
    pending = dict(db.execute(select(GroupInvite.invitee_id, GroupInvite.id)
                              .where(GroupInvite.group_id == group_id, GroupInvite.status == "pending")).all())
    size = len(members)
    rows = []
    for uid in ids:
        if uid not in found:
            continue
        state = "member" if uid in members else "invited" if uid in pending else "blocked" if blocks_requests(db, uid) else "available"
        rows.append({**found[uid], "invite": state})
    rows.sort(key=lambda p: (not p["online"], p["name"].lower()))
    return {"friends": rows, "group": {"id": group.id, "name": group.name, "members": size, "max_members": MAX_GROUP_MEMBERS},
            "full": size >= MAX_GROUP_MEMBERS}


@router.post("/groups/{group_id}/invites", status_code=201)
def invite_friend(group_id: str, body: InviteBody, request: Request, user: User = Depends(verified_user),
                  db: Session = Depends(get_db)):
    enforce(request, "group-invite", limit=30, window_seconds=3600, extra=user.id)
    group = db.get(Group, group_id)
    if group is None or not _member(db, group_id, user.id):
        raise HTTPException(status_code=404, detail="Group not found, or you're not a member.")
    if body.user_id == user.id:
        raise HTTPException(status_code=400, detail="You're already in this group.")
    if not are_friends(db, user.id, body.user_id):
        raise HTTPException(status_code=403, detail="You can invite your friends.")
    if _member(db, group_id, body.user_id):
        raise HTTPException(status_code=409, detail="They're already in this group.")
    size = db.scalar(select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group_id)) or 0
    if size >= MAX_GROUP_MEMBERS:
        raise HTTPException(status_code=409, detail=f"This group is full ({MAX_GROUP_MEMBERS} members).")
    if blocks_requests(db, body.user_id):
        raise HTTPException(status_code=403, detail="They aren't accepting group invitations right now.")
    expire_invites(db)
    row = GroupInvite(group_id=group_id, inviter_id=user.id, invitee_id=body.user_id,
                      pending_key=f"{group_id}:{body.user_id}", expires_at=utcnow() + timedelta(days=INVITE_DAYS))
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="An invitation is already pending for them.")
    notify_module.notify(db, body.user_id, "group_invites", f"{user.username} invited you to {group.name}",
                         f"Group: {group.name}", link="#notifications", actor_id=user.id,
                         action_kind="group_invite", action_id=row.id)
    db.commit()
    return invitable_friends(group_id, user, db)


def _my_invite(db, invite_id, user):
    row = db.get(GroupInvite, invite_id)
    if row is None or row.invitee_id != user.id:
        raise HTTPException(status_code=404, detail="That invitation isn't there anymore.")
    if row.status == "pending" and row.expires_at <= utcnow():
        expire_invites(db)
        db.refresh(row)
    if row.status != "pending":
        raise HTTPException(status_code=409, detail=f"That invitation was already {row.status}.")
    return row


@router.post("/invites/{invite_id}/accept")
def accept_invite(invite_id: int, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    row = _my_invite(db, invite_id, user)
    group = db.get(Group, row.group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="That group no longer exists.")
    if _member(db, group.id, user.id):
        db.execute(update(GroupInvite).where(GroupInvite.id == row.id).values(status="accepted", pending_key=None, responded_at=utcnow()))
        notify_module.resolve_action(db, "group_invite", row.id, "accepted")
        db.commit()
        return {"group_id": group.id, "name": group.name, "already_member": True}
    mine = db.scalar(select(func.count()).select_from(GroupMember).where(GroupMember.user_id == user.id)) or 0
    if mine >= MAX_GROUPS_PER_USER:
        raise HTTPException(status_code=409, detail=f"You can be in up to {MAX_GROUPS_PER_USER} groups.")
    size = db.scalar(select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group.id)) or 0
    if size >= MAX_GROUP_MEMBERS:
        raise HTTPException(status_code=409, detail=f"This group is full ({MAX_GROUP_MEMBERS} members).")
    changed = db.execute(update(GroupInvite).where(GroupInvite.id == row.id, GroupInvite.status == "pending")
                         .values(status="accepted", pending_key=None, responded_at=utcnow())).rowcount
    if changed != 1:
        raise HTTPException(status_code=409, detail="That invitation was already answered.")
    db.add(GroupMember(group_id=group.id, user_id=user.id))
    if group.owner_id is None:
        group.owner_id = user.id
    event(db, group.id, "joined", f"{user.username} joined the group", user.id)
    notify_module.resolve_action(db, "group_invite", row.id, "accepted")
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"group_id": group.id, "name": group.name, "already_member": True}
    size = db.scalar(select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group.id)) or 0
    if size > MAX_GROUP_MEMBERS:   # two joins at once: undo this one
        db.execute(delete(GroupMember).where(GroupMember.group_id == group.id, GroupMember.user_id == user.id))
        db.commit()
        raise HTTPException(status_code=409, detail=f"This group is full ({MAX_GROUP_MEMBERS} members).")
    hub.notify(group.id, "members")
    return {"group_id": group.id, "name": group.name, "already_member": False}


@router.post("/invites/{invite_id}/decline")
def decline_invite(invite_id: int, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    row = _my_invite(db, invite_id, user)
    changed = db.execute(update(GroupInvite).where(GroupInvite.id == row.id, GroupInvite.status == "pending")
                         .values(status="declined", pending_key=None, responded_at=utcnow())).rowcount
    if changed != 1:
        raise HTTPException(status_code=409, detail="That invitation was already answered.")
    notify_module.resolve_action(db, "group_invite", row.id, "declined")
    db.commit()
    return {"ok": True}


# =========================================================
# Inbox
# =========================================================

def inbox_item(n, actors):
    return {
        "id": n.id, "kind": n.kind, "category": n.category, "title": n.title, "body": n.body, "image": n.image,
        "created_at": iso(n.created_at), "read": n.read_at is not None, "link": n.link,
        "actor": actors.get(n.actor_id) if n.actor_id else None,
        "action": {"kind": n.action_kind, "id": n.action_id, "status": n.action_status} if n.action_kind else None,
    }


@router.get("/inbox/peek")
def inbox_peek(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    """Two numbers, polled often: the unread count and the newest notification's id.
    The page loads the full Inbox only when one of them changes."""
    unread = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user.id, Notification.read_at.is_(None), Notification.dismissed_at.is_(None))) or 0
    latest = db.scalar(select(func.max(Notification.id)).where(
        Notification.user_id == user.id, Notification.dismissed_at.is_(None))) or 0
    return {"unread": unread, "latest_id": latest}


@router.get("/inbox")
def inbox(limit: int = 30, before: int | None = None, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    limit = max(1, min(limit, 100))
    expire_invites(db)
    query = select(Notification).where(Notification.user_id == user.id, Notification.dismissed_at.is_(None))
    if before:
        query = query.where(Notification.id < before)
    rows = db.scalars(query.order_by(Notification.id.desc()).limit(limit)).all()
    actors = people(db, user.id, {n.actor_id for n in rows})
    unread = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user.id, Notification.read_at.is_(None), Notification.dismissed_at.is_(None))) or 0
    pending = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user.id, Notification.action_status == "pending", Notification.dismissed_at.is_(None))) or 0
    return {"items": [inbox_item(n, actors) for n in rows], "unread": unread, "pending_actions": pending,
            "more": len(rows) == limit}


class ReadBody(StrictModel):
    ids: list[int] | None = Field(default=None, max_length=200)
    all: bool = False


@router.post("/inbox/read")
def mark_read(body: ReadBody, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    query = update(Notification).where(Notification.user_id == user.id, Notification.read_at.is_(None))
    if not body.all:
        query = query.where(Notification.id.in_(body.ids or []))
    db.execute(query.values(read_at=utcnow()))
    db.commit()
    return {"ok": True}


@router.post("/inbox/{notification_id}/dismiss")
def dismiss(notification_id: int, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    row = db.get(Notification, notification_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="Notification not found.")
    if row.action_status == "pending":
        raise HTTPException(status_code=409, detail="Accept or decline this request first.")
    row.dismissed_at = utcnow()
    row.read_at = row.read_at or utcnow()
    db.commit()
    return {"ok": True}


# =========================================================
# Notification settings (separate from the Inbox)
# =========================================================

class PrefsBody(StrictModel):
    prefs: dict | None = None
    block_requests: bool | None = None


@router.get("/settings/notifications")
def notification_settings(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    pending = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user.id, Notification.action_status == "pending")) or 0
    return {**notify_module.prefs_payload(db, user.id), "pending_requests": pending}


@router.put("/settings/notifications")
def save_notification_settings(body: PrefsBody, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    if body.prefs is not None:
        notify_module.save_prefs(db, user.id, body.prefs)
    if body.block_requests is not None:
        row = db.get(UserSetting, user.id)
        if row is None:
            row = UserSetting(user_id=user.id)
            db.add(row)
        row.block_requests = body.block_requests
        row.updated_at = utcnow()
    db.commit()
    return notification_settings(user, db)


__all__ = ["router", "people", "labels", "are_friends", "friend_ids", "expire_invites"]

