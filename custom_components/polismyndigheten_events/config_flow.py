"""Set up the first area, manage area subentries and configure Ollama."""
from math import isfinite
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigSubentryFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode

from .model import DOMAIN, place_key, point

AREA_SCHEMA = vol.Schema({
    vol.Required("name"): vol.All(str, vol.Length(min=1, max=80)),
    vol.Required("mode", default="name"): SelectSelector(SelectSelectorConfig(options=["name", "radius", "hybrid"],
        mode=SelectSelectorMode.DROPDOWN, translation_key="match_mode")),
    vol.Optional("aliases", default=""): vol.All(str, vol.Length(max=500)),
    vol.Optional("center", default=""): vol.All(str, vol.Length(max=80)),
    vol.Required("radius_km", default=15): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=200)),
    vol.Optional("categories", default=""): vol.All(str, vol.Length(max=500)),
    vol.Required("ignore_summaries", default=True): bool,
})
OLLAMA_SCHEMA = vol.Schema({
    vol.Optional("ollama_url", default=""): vol.All(str, vol.Length(max=300)),
    vol.Optional("ollama_model", default=""): vol.All(str, vol.Length(max=120)),
})


def clean_area(data, others=()):
    data = {key: value.strip() if isinstance(value, str) else value for key, value in data.items()}
    key = place_key(data["name"])
    if not key:
        return data, {"name": "invalid_name"}
    if any(place_key(sub.data["name"]) == key for sub in others):
        return data, {"name": "duplicate_area"}
    if not isfinite(data["radius_km"]):
        return data, {"radius_km": "invalid_radius"}
    if data["mode"] != "name" and point(data.get("center")) is None:
        return data, {"center": "invalid_center"}
    return data, {}


class PolismyndighetenEventsConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors = {}
        if user_input is not None:
            data, errors = clean_area(user_input)
            if not errors:
                return self.async_create_entry(title="Polismyndigheten Events", data={}, subentries=[{
                    "subentry_type": "area", "title": data["name"], "data": data, "unique_id": None,
                }])
        return self.async_show_form(step_id="user", errors=errors,
                                    data_schema=self.add_suggested_values_to_schema(AREA_SCHEMA, user_input or {}))

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        return {"area": AreaFlow}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return TranslationOptions()


class AreaFlow(ConfigSubentryFlow):
    async def async_step_user(self, user_input=None):
        return self._area_form("user", user_input)

    async def async_step_reconfigure(self, user_input=None):
        return self._area_form("reconfigure", user_input, self._get_reconfigure_subentry())

    @callback
    def _area_form(self, step, user_input, current=None):
        entry = self._get_entry()
        others = [sub for sub in entry.get_subentries_of_type("area") if current is None or sub.subentry_id != current.subentry_id]
        if current is None and len(others) >= 20:
            return self.async_abort(reason="too_many_areas")
        errors = {}
        if user_input is not None:
            data, errors = clean_area(user_input, others)
            if not errors:
                if current is None:
                    return self.async_create_entry(title=data["name"], data=data, unique_id=None)
                return self.async_update_and_abort(entry, current, data=data, title=data["name"])
        suggested = user_input if user_input is not None else (current.data if current else {})
        return self.async_show_form(step_id=step, errors=errors,
                                    data_schema=self.add_suggested_values_to_schema(AREA_SCHEMA, suggested))


class TranslationOptions(OptionsFlow):
    async def async_step_init(self, user_input=None):
        errors = {}
        if user_input is not None:
            url = user_input.get("ollama_url", "").strip().rstrip("/")
            model = user_input.get("ollama_model", "").strip()
            if url:
                try:
                    parsed = urlsplit(url)
                    port = parsed.port
                    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                        or parsed.username is not None or parsed.password is not None
                        or parsed.path or parsed.query or parsed.fragment or port == 0
                        or any(c.isspace() for c in url)):
                        raise ValueError
                except ValueError:
                    errors["ollama_url"] = "invalid_url"
                if not model:
                    errors["ollama_model"] = "missing_model"
            if not errors:
                return self.async_create_entry(title="", data={"ollama_url": url, "ollama_model": model})
        return self.async_show_form(step_id="init", errors=errors,
                                    data_schema=self.add_suggested_values_to_schema(
                                        OLLAMA_SCHEMA, user_input if user_input is not None else self.config_entry.options))
