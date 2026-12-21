"""Native Home Assistant events for newly observed notices."""
from homeassistant.components.event import EventEntity
from homeassistant.core import callback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .sensor import area_device


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry in entry.get_subentries_of_type("area"):
        async_add_entities([NoticeEvent(entry.runtime_data, subentry)], config_subentry_id=subentry.subentry_id)


class NoticeEvent(CoordinatorEntity, EventEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "incident"
    _attr_event_types = ["incident_reported", "summary_reported"]

    def __init__(self, coordinator, subentry):
        super().__init__(coordinator)
        self.area_id = subentry.subentry_id
        self.area_name = subentry.data["name"]
        self._attr_unique_id = f"{self.area_id}_event"
        self._attr_device_info = area_device(subentry)
        self._processed = self._area_state

    @property
    def _area_state(self):
        return (self.coordinator.data or {}).get(self.area_id)

    @property
    def available(self):
        return super().available and self._area_state is not None

    @callback
    def _handle_coordinator_update(self):
        state = self._area_state
        if self.coordinator.last_update_success and state is not None and state is not self._processed:
            previous = self._processed
            self._processed = state
            if previous is not None and state.new:
                for notice in state.new:
                    self._trigger_event("summary_reported" if notice.is_summary else "incident_reported",
                                        {"area": self.area_name, **notice.attributes(),
                                         **self.coordinator.translator.get(notice)})
                    self.async_write_ha_state()
                return
        super()._handle_coordinator_update()
