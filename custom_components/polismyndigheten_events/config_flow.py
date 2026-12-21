"""Set up the first area, manage area subentries and configure Ollama."""
from urllib.parse import urlsplit

import probatio
from homeassistant.config_entries import ConfigFlow, ConfigSubentryFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import Optional, Required, section
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode

from .model import Area, DOMAIN, parse_radius, place_key, point

AREA_DEFAULTS = {
    "mode": "name",
    "aliases": "",
    "center": "",
    "radius_km": 15,
    "categories": "",
    "ignore_summaries": True,
}
RADIUS_VISIBLE = {"field": "mode", "operator": "in", "value": ["radius", "hybrid"]}
ALIASES_VISIBLE = {"field": "mode", "operator": "in", "value": ["name", "hybrid"]}


def area_schema(*, expanded=False):
    """Keep the normal setup to one field and show only applicable options."""
    return probatio.Schema({
        probatio.Required("name"): probatio.All(str, probatio.Length(min=1, max=80)),
        probatio.Optional("advanced"): section(probatio.Schema({
            probatio.Required("mode", default="name"): SelectSelector(SelectSelectorConfig(
                options=["name", "radius", "hybrid"], mode=SelectSelectorMode.DROPDOWN,
                translation_key="match_mode",
            )),
            Required("center", default="", visible=RADIUS_VISIBLE): probatio.All(str, probatio.Length(max=80)),
            Required("radius_km", default=15, visible=RADIUS_VISIBLE): probatio.All(
                probatio.Coerce(float), probatio.Range(min=0.1, max=200),
            ),
            Optional("aliases", default="", visible=ALIASES_VISIBLE): probatio.All(str, probatio.Length(max=500)),
            Optional("categories", default=""): probatio.All(str, probatio.Length(max=500)),
            probatio.Required("ignore_summaries", default=True): bool,
        }), {"collapsed": not expanded}),
    })


OLLAMA_SCHEMA = probatio.Schema({
    probatio.Optional("ollama_url", default=""): probatio.All(str, probatio.Length(max=300)),
    probatio.Optional("ollama_model", default=""): probatio.All(str, probatio.Length(max=120)),
})


def clean_area(user_input, others=(), current=None):
    """Flatten form input to the existing subentry storage format."""
    data = AREA_DEFAULTS | (dict(current) if current is not None else {})
    data["name"] = user_input["name"].strip()
    advanced = user_input.get("advanced", {})
    mode = advanced.get("mode", data["mode"])
    inactive = {"name": {"center", "radius_km"}, "radius": {"aliases"}}.get(mode, set())
    for key in AREA_DEFAULTS:
        if key not in advanced or key in inactive:
            continue
        value = advanced[key]
        data[key] = value.strip() if isinstance(value, str) else value
    key = place_key(data["name"])
    if not key:
        return data, {"name": "invalid_name"}
    other_areas = [Area.from_data(AREA_DEFAULTS | dict(sub.data)) for sub in others]
    if any(place_key(sub.data["name"]) == key for sub in others):
        return data, {"name": "duplicate_area"}
    if mode != "name":
        radius = parse_radius(data["radius_km"])
        if radius is None:
            return data, {"base": "invalid_radius"}
        data["radius_km"] = radius
        if point(data["center"]) is None:
            return data, {"base": "invalid_center"}
    candidate = Area.from_data(data)
    matching_key = candidate.matching_key()
    if any(area.matching_key() == matching_key for area in other_areas):
        return data, {"name": "duplicate_coverage"}
    if mode != "radius" and any(key in area.names for area in other_areas):
        return data, {"name": "duplicate_area"}
    return data, {}


@callback
def show_area_form(flow, step, data, errors):
    suggested = {"advanced": {key: data[key] for key in AREA_DEFAULTS if key in data}}
    if "name" in data:
        suggested["name"] = data["name"]
    schema = area_schema(expanded="base" in errors)
    return flow.async_show_form(
        step_id=step, errors=errors,
        data_schema=flow.add_suggested_values_to_schema(schema, suggested),
    )


class PolismyndighetenEventsConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        data, errors = {}, {}
        if user_input is not None:
            data, errors = clean_area(user_input)
            if not errors:
                return self.async_create_entry(title="Polismyndigheten Events", data={}, subentries=[{
                    "subentry_type": "area", "title": data["name"], "data": data, "unique_id": None,
                }])
        return show_area_form(self, "user", data, errors)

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
        data, errors = (current.data if current else {}), {}
        if user_input is not None:
            data, errors = clean_area(user_input, others, current.data if current else None)
            if not errors:
                if current is None:
                    return self.async_create_entry(title=data["name"], data=data, unique_id=None)
                return self.async_update_and_abort(entry, current, data=data, title=data["name"])
        return show_area_form(self, step, data, errors)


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
                return self.async_create_entry(title="", data={"ollama_url": url, "ollama_model": model if url else ""})
        return self.async_show_form(step_id="init", errors=errors,
                                    data_schema=self.add_suggested_values_to_schema(
                                        OLLAMA_SCHEMA, user_input if user_input is not None else self.config_entry.options))
