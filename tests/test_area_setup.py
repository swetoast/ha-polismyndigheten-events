"""Exercise area setup with real schemas and mocked Home Assistant flow boundaries."""
import importlib
from types import ModuleType, SimpleNamespace
import sys
import unittest
from unittest.mock import patch

import probatio

from test_polismyndigheten_events import PACKAGE, model


class Flow:
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__()

    async def async_set_unique_id(self, value):
        self.unique_id = value

    def _abort_if_unique_id_configured(self):
        pass

    def async_show_form(self, **kwargs):
        return kwargs

    def add_suggested_values_to_schema(self, schema, suggested):
        self.suggested = suggested
        return schema

    def async_create_entry(self, **kwargs):
        return kwargs

    def async_update_and_abort(self, entry, subentry, **kwargs):
        return {"subentry_id": subentry.subentry_id, **kwargs}

    def _get_entry(self):
        return SimpleNamespace(get_subentries_of_type=lambda _: self.areas)

    def _get_reconfigure_subentry(self):
        return self.areas[0]


class Required(probatio.Required):
    def __init__(self, *args, visible, **kwargs):
        super().__init__(*args, **kwargs)
        self.visible = visible


class Optional(probatio.Optional):
    def __init__(self, *args, visible, **kwargs):
        super().__init__(*args, **kwargs)
        self.visible = visible


class Section:
    def __init__(self, schema, options):
        self.schema, self.options = schema, options

    def __call__(self, value):
        return self.schema(value)


modules = {
    "homeassistant.config_entries": dict(ConfigFlow=Flow, ConfigSubentryFlow=Flow, OptionsFlow=Flow),
    "homeassistant.core": dict(callback=lambda fn: fn),
    "homeassistant.data_entry_flow": dict(Required=Required, Optional=Optional, section=Section),
    "homeassistant.helpers.selector": dict(SelectSelector=lambda cfg: probatio.In(cfg["options"]),
        SelectSelectorConfig=dict, SelectSelectorMode=SimpleNamespace(DROPDOWN="dropdown")),
}
with patch.dict(sys.modules, {name: ModuleType(name) for name in modules}):
    for name, attrs in modules.items():
        vars(sys.modules[name]).update(attrs)
    config = importlib.import_module(f"{PACKAGE}.config_flow")


def advanced(form):
    return form["data_schema"].schema["advanced"]


class AreaSetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_setup_only_needs_place_name(self):
        flow = config.PolismyndighetenEventsConfigFlow()
        form = await flow.async_step_user()
        self.assertEqual(list(form["data_schema"].schema), ["name", "advanced"])
        self.assertTrue(advanced(form).options["collapsed"])
        result = await flow.async_step_user(form["data_schema"]({"name": " Borås "}))
        data = result["subentries"][0]["data"]
        self.assertEqual(data, config.AREA_DEFAULTS | {"name": "Borås"})
        self.assertEqual(model.Area.from_data(data).mode, "name")

    async def test_visibility_rules(self):
        form = await config.PolismyndighetenEventsConfigFlow().async_step_user()
        rules = {key.schema: key.visible for key in advanced(form).schema.schema if hasattr(key, "visible")}
        self.assertEqual(rules["center"], {"field": "mode", "operator": "in", "value": ["radius", "hybrid"]})
        self.assertEqual(rules["radius_km"], rules["center"])
        self.assertEqual(rules["aliases"]["value"], ["name", "hybrid"])

    async def test_radius_error_opens_advanced_and_keeps_input(self):
        flow = config.PolismyndighetenEventsConfigFlow()
        form = await flow.async_step_user({"name": "Example area", "advanced": {"mode": "radius", "center": "invalid"}})
        self.assertEqual(form["errors"], {"base": "invalid_center"})
        self.assertFalse(advanced(form).options["collapsed"])
        self.assertEqual(flow.suggested["advanced"]["mode"], "radius")
        self.assertEqual(flow.suggested["advanced"]["center"], "invalid")

    async def test_add_area_with_hybrid_and_filters(self):
        flow = config.AreaFlow()
        flow.areas = []
        form = await flow.async_step_user()
        result = await flow.async_step_user(form["data_schema"]({"name": "Borås", "advanced": {
            "mode": "hybrid", "center": "57.72,12.94", "radius_km": 8,
            "aliases": "Fristad", "categories": "Stöld;Brand", "ignore_summaries": False,
        }}))
        area = model.Area.from_data(result["data"])
        self.assertEqual((area.mode, area.center, area.radius), ("hybrid", (57.72, 12.94), 8))
        self.assertIn("fristad", area.names)
        self.assertEqual(area.categories, {"stöld", "brand"})
        self.assertFalse(area.ignore_summaries)

    async def test_reconfigure_keeps_existing_subentry_and_values(self):
        flow = config.AreaFlow()
        data = config.AREA_DEFAULTS | {"name": "Borås", "mode": "radius", "center": "57.72,12.94",
                                       "radius_km": 8, "categories": "Brand", "ignore_summaries": False}
        flow.areas = [SimpleNamespace(subentry_id="existing", data=data)]
        form = await flow.async_step_reconfigure()
        self.assertTrue(advanced(form).options["collapsed"])
        self.assertEqual(flow.suggested["advanced"]["radius_km"], 8)
        result = await flow.async_step_reconfigure({"name": "Borås"})
        self.assertEqual(result["subentry_id"], "existing")
        self.assertEqual(result["data"], data)

    async def test_name_mode_ignores_stale_radius_and_duplicate_is_rejected(self):
        flow = config.AreaFlow()
        flow.areas = [SimpleNamespace(subentry_id="existing", data={"name": "Borås"})]
        duplicate = await flow.async_step_user({"name": "BORAS kommun"})
        self.assertEqual(duplicate["errors"], {"name": "duplicate_area"})
        result = await flow.async_step_user({"name": "Malmö", "advanced": {
            "mode": "name", "center": "bad", "radius_km": float("nan"),
        }})
        self.assertEqual(result["data"], config.AREA_DEFAULTS | {"name": "Malmö"})

    async def test_ollama_options_still_validate_and_save(self):
        flow = config.TranslationOptions()
        flow.config_entry = SimpleNamespace(options={})
        form = await flow.async_step_init()
        self.assertEqual(await flow.async_step_init(form["data_schema"]({})),
                         {"title": "", "data": {"ollama_url": "", "ollama_model": ""}})
        invalid = await flow.async_step_init({"ollama_url": "http://ollama.example", "ollama_model": ""})
        self.assertEqual(invalid["errors"], {"ollama_model": "missing_model"})

    async def test_disabling_ollama_clears_old_model(self):
        flow = config.TranslationOptions()
        result = await flow.async_step_init({"ollama_url": "", "ollama_model": "old"})
        self.assertEqual(result["data"], {"ollama_url": "", "ollama_model": ""})
