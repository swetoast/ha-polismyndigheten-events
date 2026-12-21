"""Shared, rate-limited client for the documented police feed."""
import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from time import monotonic

from aiohttp import ClientError, ClientTimeout

from .model import API_URL, parse_feed


class FeedError(Exception):
    """Feed unavailable or invalid."""


class FeedGone(FeedError):
    """Polisen returned a permanent 404."""


class PoliceFeed:
    def __init__(self, session):
        self.session = session
        self.lock = asyncio.Lock()
        self.last = None
        self.last_request_succeeded = False
        self.next_request = 0.0
        self.blocked_until = 0.0
        self.gone = False

    async def fetch(self):
        async with self.lock:
            now = monotonic()
            if self.gone:
                raise FeedGone("Polisen returned HTTP 404; polling stopped")
            if now < self.blocked_until:
                raise FeedError("Polisen rate limit cooldown")
            if now < self.next_request:
                if self.last_request_succeeded and self.last is not None:
                    return self.last
                raise FeedError("Waiting before retrying Polisen")
            self.next_request = now + 65
            self.last_request_succeeded = False
            try:
                async with self.session.get(API_URL, headers={"User-Agent": "PolismyndighetenEvents-HomeAssistant/0.4.0"},
                                            timeout=ClientTimeout(total=20), allow_redirects=False) as response:
                    if response.status == 404:
                        self.gone = True
                        raise FeedGone("Polisen returned HTTP 404; polling stopped")
                    if response.status == 429:
                        retry = response.headers.get("Retry-After", "")
                        try:
                            delay = int(retry)
                        except ValueError:
                            try:
                                delay = (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds()
                            except (TypeError, ValueError, OverflowError):
                                delay = 600
                        self.blocked_until = monotonic() + max(600, delay)
                        raise FeedError("Polisen returned HTTP 429")
                    if response.status != 200:
                        raise FeedError(f"Polisen returned HTTP {response.status}")
                    notices = parse_feed(await response.json())
                self.last = notices
                self.last_request_succeeded = True
                return notices
            except (ClientError, TimeoutError, ValueError) as err:
                raise FeedError("Could not read the Polisen events feed") from err
