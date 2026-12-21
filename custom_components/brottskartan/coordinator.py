"""Poll once for all areas; separate notices from translation updates."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging

from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .feed import FeedError
from .model import Area, DOMAIN, Notice, NoticeTracker
from .translator import Translator

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AreaState:
    count: int
    latest: Notice | None
    new: tuple[Notice, ...]


class Coordinator(DataUpdateCoordinator[dict[str, AreaState]]):
    def __init__(self, hass, entry, feed):
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN,
                         update_interval=timedelta(minutes=10))
        self.feed = feed
        self.tracker = NoticeTracker()
        self.areas = {sub.subentry_id: Area.from_data(sub.data)
                      for sub in entry.get_subentries_of_type("area")}
        self.translation_signal = f"{DOMAIN}.{entry.entry_id}.translation"
        self.translator = Translator(hass, async_get_clientsession(hass), entry.entry_id,
                                     entry.options.get("ollama_url", ""),
                                     entry.options.get("ollama_model", ""), self._translation_changed)

    @callback
    def _translation_changed(self):
        async_dispatcher_send(self.hass, self.translation_signal)

    async def _async_setup(self):
        await self.translator.load()

    async def _async_update_data(self):
        if not self.areas:
            return {}
        try:
            notices = await self.feed.fetch()
        except FeedError as err:
            raise UpdateFailed(str(err)) from err
        fresh, new = self.tracker.update(notices, datetime.now(timezone.utc))
        result = {}
        batch = []
        for area_id, area in self.areas.items():
            matches = tuple(n for n in fresh if area.match(n))
            arrivals = tuple(n for n in new if area.match(n))
            latest = matches[0] if matches else None
            result[area_id] = AreaState(len(matches), latest, arrivals)
            if latest:
                self.translator.enqueue(latest)
            for notice in reversed(arrivals):
                self.translator.enqueue(notice)
            batch.extend({"area": area.name, **notice.attributes(), **self.translator.get(notice)}
                         for notice in arrivals)
        if batch:
            self.hass.bus.async_fire(f"{DOMAIN}_new_incident", {"count": len(batch), "incidents": batch})
        return result
