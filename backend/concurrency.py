"""
Caps how many HTTP requests run at the same time.

Why: a request takes a database connection when it looks up who's signed in, then waits
for a worker thread to run the rest. With more requests in progress than database
connections, every thread can end up waiting for a connection while every connection's
owner waits for a thread: the whole server freezes until timeouts fire (found in load
testing). Letting at most MAX_ACTIVE requests in at once (below the pool size, see db.py)
makes that impossible. Requests beyond that wait here, holding nothing; if one waits more
than QUEUE_SECONDS the server is overloaded and it gets a quick 503 instead of hanging.
WebSockets aren't limited (they hold no connection while open).
"""

import asyncio
import json
import os

MAX_ACTIVE = int(os.getenv("MAX_ACTIVE_REQUESTS", "24"))
QUEUE_SECONDS = float(os.getenv("REQUEST_QUEUE_SECONDS", "10"))


class ConcurrencyLimit:
    def __init__(self, app, limit=MAX_ACTIVE, queue_seconds=QUEUE_SECONDS):
        self.app = app
        self.limit = limit
        self.queue_seconds = queue_seconds
        self._sem = None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.limit)
        try:
            await asyncio.wait_for(self._sem.acquire(), timeout=self.queue_seconds)
        except asyncio.TimeoutError:
            body = json.dumps({"detail": "Bluff is very busy right now. Please try again in a moment."}).encode()
            await send({"type": "http.response.start", "status": 503,
                        "headers": [(b"content-type", b"application/json"), (b"retry-after", b"5")]})
            await send({"type": "http.response.body", "body": body})
            return
        try:
            await self.app(scope, receive, send)
        finally:
            self._sem.release()
