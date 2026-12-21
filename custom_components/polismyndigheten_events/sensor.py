"""Rolling count and latest notice for each area."""
from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .model import DOMAIN, SOURCE


def area_device(subentry):
    return DeviceInfo(identifiers={(DOMAIN, subentry.subentry_id)}, name=subentry.data["name"],
                      manufacturer=SOURCE, entry_type=DeviceEntryType.SERVICE)


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry in entry.get_subentries_of_type("area"):
        async_add_entities([NoticeCount(entry.runtime_data, subentry)], config_subentry_id=subentry.subentry_id)


class NoticeCount(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "notices"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, subentry):
        super().__init__(coordinator)
        self.area_id = subentry.subentry_id
        self._attr_unique_id = f"{self.area_id}_count"
        self._attr_device_info = area_device(subentry)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, self.coordinator.translation_signal,
                                                     self._translation_changed))

    @callback
    def _translation_changed(self):
        if self.available:
            self.async_write_ha_state()

    @property
    def _area_state(self):
        return (self.coordinator.data or {}).get(self.area_id)

    @property
    def available(self):
        return super().available and self._area_state is not None

    @property
    def native_value(self):
        state = self._area_state
        return state.count if state is not None else None

    @property
    def extra_state_attributes(self):
        state = self._area_state
        latest = state.latest if state is not None else None
        if latest is None:
            return {"attribution": SOURCE}
        return {**latest.attributes(), **self.coordinator.translator.get(latest)}
