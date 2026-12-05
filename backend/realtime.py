"""
Live updates for groups over WebSockets.

The database is the only source of truth. A socket message only says
"this group changed"; the browser then reloads the group's state over
HTTP. A client that missed messages (sleeping laptop, dropped Wi-Fi,
server restart) simply reloads the state when it reconnects.
"""

import asyncio
import json
import threading
import time
from collections import defaultdict

ONLINE_SECONDS = 45


class GroupHub:
    def __init__(self):
        self._sockets = defaultdict(set)      # group_id -> {websocket}
        self._socket_users = {}               # websocket -> user_id
        self._seen = defaultdict(dict)        # group_id -> {user_id: monotonic}
        self._versions = defaultdict(int)
        self._lock = threading.Lock()
        self._loop = None

    # ---------- connections ----------
    def attach(self, group_id, user_id, websocket):
        with self._lock:
            self._loop = asyncio.get_running_loop()
            self._sockets[group_id].add(websocket)
            self._socket_users[websocket] = user_id
            self._seen[group_id][user_id] = time.monotonic()

    def detach(self, group_id, websocket):
        with self._lock:
            self._sockets[group_id].discard(websocket)
            user_id = self._socket_users.pop(websocket, None)
            if user_id:
                self._seen[group_id][user_id] = time.monotonic()

    def drop_user(self, group_id, user_id):
        """Forget a member's presence (they left the group)."""
        with self._lock:
            self._seen[group_id].pop(user_id, None)
            sockets = [ws for ws in self._sockets[group_id] if self._socket_users.get(ws) == user_id]
        for ws in sockets:
            self._schedule(ws.close(code=4403))

    # ---------- presence ----------
    def touch(self, group_id, user_id):
        with self._lock:
            self._seen[group_id][user_id] = time.monotonic()

    def online_users(self, group_id):
        now = time.monotonic()
        with self._lock:
            connected = {self._socket_users.get(ws) for ws in self._sockets[group_id]}
            recent = {uid for uid, at in self._seen[group_id].items() if now - at <= ONLINE_SECONDS}
        return {uid for uid in connected | recent if uid}

    # ---------- broadcasting ----------
    def version(self, group_id):
        with self._lock:
            return self._versions[group_id]

    def notify(self, group_id, reason="changed"):
        """Tell every open socket in the group to reload. Safe from any thread."""
        with self._lock:
            self._versions[group_id] += 1
            version = self._versions[group_id]
            sockets = list(self._sockets[group_id])
        message = json.dumps({"type": "changed", "reason": reason, "version": version})
        for ws in sockets:
            self._schedule(self._send(group_id, ws, message))

    async def _send(self, group_id, ws, message):
        try:
            await ws.send_text(message)
        except Exception:  # noqa: BLE001  closed socket
            self.detach(group_id, ws)

    def _schedule(self, coroutine):
        loop = self._loop
        if loop is None or loop.is_closed():
            coroutine.close()
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            loop.create_task(coroutine)
        else:
            asyncio.run_coroutine_threadsafe(coroutine, loop)


hub = GroupHub()
