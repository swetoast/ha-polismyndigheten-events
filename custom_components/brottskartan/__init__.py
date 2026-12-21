"""Polismyndigheten Events custom integration."""
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .coordinator import Coordinator
from .feed import PoliceFeed
from .model import DOMAIN

PLATFORMS = [Platform.SENSOR, Platform.EVENT]


async def async_setup_entry(hass, entry: ConfigEntry[Coordinator]) -> bool:
    # Preserve the entry and registry IDs. Only replace the old default title.
    if entry.title == "Brottskartan":
        hass.config_entries.async_update_entry(entry, title="Polismyndigheten Events")
    if DOMAIN not in hass.data:
        hass.data[DOMAIN] = PoliceFeed(async_get_clientsession(hass))
    coordinator = Coordinator(hass, entry, hass.data[DOMAIN])
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.translator.start()
    entry.async_on_unload(entry.add_update_listener(_reload_entry))
    return True


async def _reload_entry(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry: ConfigEntry[Coordinator]) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.translator.stop()
    return True


async def async_remove_entry(hass, entry: ConfigEntry[Coordinator]) -> None:
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.translations").async_remove()
    if not any(other.entry_id != entry.entry_id for other in hass.config_entries.async_entries(DOMAIN)):
        hass.data.pop(DOMAIN, None)
