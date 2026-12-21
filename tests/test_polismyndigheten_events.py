"""Offline regression tests. HA boundaries are faked; no live services are called."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import importlib
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "polismyndigheten_events"
PACKAGE = "_polismyndigheten_events_under_test"
package = ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = package


class Store:
    def __init__(self, hass, version, key):
        self.data, self.key = hass.disk, key

    async def async_load(self):
        return deepcopy(self.data.get(self.key))

    async def async_save(self, data):
        self.data[self.key] = deepcopy(data)


class CoordinatorBase:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, hass, *args, **kwargs):
        self.hass = hass
        self.last_update_success = True


class CoordinatorEntity:
    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.writes = []

    def _handle_coordinator_update(self):
        self.async_write_ha_state()

    def async_write_ha_state(self):
        self.writes.append(getattr(self, "event", None))


class EventEntity:
    def _trigger_event(self, kind, payload):
        self.event = (kind, payload)


modules = {
    "homeassistant.helpers.storage": {"Store": Store},
    "homeassistant.core": {"callback": lambda fn: fn},
    "homeassistant.helpers.aiohttp_client": {"async_get_clientsession": lambda hass: hass.session},
    "homeassistant.helpers.dispatcher": {"async_dispatcher_send": lambda *args: None,
                                        "async_dispatcher_connect": lambda *args: None},
    "homeassistant.helpers.update_coordinator": {"DataUpdateCoordinator": CoordinatorBase,
                                                "UpdateFailed": RuntimeError, "CoordinatorEntity": CoordinatorEntity},
    "homeassistant.helpers.device_registry": {"DeviceInfo": dict, "DeviceEntryType": SimpleNamespace(SERVICE="service")},
    "homeassistant.components.event": {"EventEntity": EventEntity},
    "homeassistant.components.sensor": {"SensorEntity": type("SensorEntity", (), {}),
                                        "SensorStateClass": SimpleNamespace(MEASUREMENT="measurement")},
}
with patch.dict(sys.modules, {name: ModuleType(name) for name in modules}):
    for name, attrs in modules.items():
        vars(sys.modules[name]).update(attrs)
    model, feed, translator, coordinator, event = [importlib.import_module(f"{PACKAGE}.{name}") for name in
                                                   ("model", "feed", "translator", "coordinator", "event")]

NOW = datetime.now(timezone.utc)
AREA = {"name": "Borås", "mode": "name", "ignore_summaries": True, "radius_km": 15}


def row(ident=1, place="Borås", age=1, category="Stöld", gps="57.72,12.94"):
    return {"id": ident, "datetime": (NOW - timedelta(hours=age)).isoformat(), "name": "Testnotis",
            "summary": "Testtext", "type": category, "url": "/aktuellt/handelser/test/",
            "location": {"name": place, "gps": gps}}


class Response:
    def __init__(self, status, data=None, headers=None):
        self.status, self.data, self.headers = status, data, headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def json(self):
        return self.data


class Session:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return next(self.responses)

    post = get


class ModelTests(unittest.TestCase):
    def test_exact_place_and_aliases(self):
        area = model.Area.from_data({**AREA, "aliases": "Fristad"})
        for place, expected in (("BORAS kommun", True), ("Fristad", True), ("Borås län", False),
                                ("Västra Götalands län", False), ("Boråsvägen", False)):
            with self.subTest(place=place):
                self.assertEqual(area.match(model.parse_feed([row(place=place)])[0]), expected)

    def test_radius_and_summary(self):
        area = model.Area.from_data({**AREA, "mode": "radius", "center": "57.72,12.94"})
        self.assertTrue(area.match(model.parse_feed([row(place="Other")])[0]))
        self.assertFalse(area.match(model.parse_feed([row(gps="nan,12")])[0]))
        self.assertFalse(area.match(model.parse_feed([row(category="Sammanfattning natt")])[0]))
        self.assertFalse(area.match(model.parse_feed([row(gps="59.33,18.07")])[0]))

    def test_category_filter_and_hybrid(self):
        area = model.Area.from_data({**AREA, "mode": "hybrid", "center": "57.72,12.94", "categories": "Stöld; Brand"})
        self.assertTrue(area.match(model.parse_feed([row(gps=None)])[0]))
        self.assertFalse(area.match(model.parse_feed([row(category="Rån")])[0]))

    def test_invalid_payload_and_url(self):
        for payload in ({"data": []}, [None], [row(ident=True)]):
            with self.assertRaises(ValueError):
                model.parse_feed(payload)
        item = model.parse_feed([None, {**row(), "url": "//example.org/unsafe"}])[0]
        self.assertIsNone(item.url)
        self.assertEqual(model.parse_feed([]), ())

    def test_sort_dedupe_and_startup(self):
        tracker = model.NoticeTracker()
        first = model.parse_feed([row(1), row(1), row(2, age=25)])
        fresh, new = tracker.update(first, NOW)
        self.assertEqual([n.id for n in fresh], [1])
        self.assertEqual(new, ())
        second = model.parse_feed([row(4, age=0.1), row(3, age=0.5), row(1), row(5, age=30)])
        self.assertEqual([n.id for n in tracker.update(second, NOW)[1]], [3, 4])
        self.assertEqual(tracker.update(second, NOW)[1], ())
        self.assertEqual(model.NoticeTracker().update(second, NOW)[1], ())


class AsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_feed_reuse_and_user_agent(self):
        session = Session(Response(200, [row()]))
        client = feed.PoliceFeed(session)
        first, second = await asyncio.gather(client.fetch(), client.fetch())
        self.assertIs(first, second)
        self.assertEqual(len(session.calls), 1)
        self.assertIn("PolismyndighetenEvents", session.calls[0][1]["headers"]["User-Agent"])
        self.assertFalse(session.calls[0][1]["allow_redirects"])

    async def test_404_stops_and_429_waits(self):
        for status, error in ((404, feed.FeedGone), (429, feed.FeedError)):
            session = Session(Response(status, headers={"Retry-After": "900"}))
            client = feed.PoliceFeed(session)
            with self.assertRaises(error):
                await client.fetch()
            client.next_request = 0
            with self.assertRaises(error):
                await client.fetch()
            self.assertEqual(len(session.calls), 1)

    async def test_translation_reuses_persisted_content_and_translates_edits(self):
        hass = SimpleNamespace(disk={}, async_create_background_task=lambda coro, name: asyncio.create_task(coro))
        result = {"title_en": "Test notice", "summary_en": "Test text"}
        response = {"message": {"content": json.dumps(result)}}
        session = Session(Response(200, response), Response(200, response))
        def make():
            return translator.Translator(hass, session, "test", "http://ollama.example", "test-model", lambda: None)
        notice = model.parse_feed([row()])[0]
        worker = make()
        await worker.load()
        worker.enqueue(notice)
        worker.enqueue(notice)
        worker.start()
        await asyncio.wait_for(worker.queue.join(), 1)
        self.assertEqual(worker.get(notice), result)
        await worker.stop()
        self.assertEqual(len(session.calls), 1)
        worker = make()
        await worker.load()
        worker.enqueue(notice)
        self.assertTrue(worker.queue.empty())
        edited = replace(notice, summary="Edited")
        worker.enqueue(edited)
        worker.start()
        await asyncio.wait_for(worker.queue.join(), 1)
        await worker.stop()
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(worker.get(edited), result)

    async def test_translation_failure_preserves_original_and_backs_off(self):
        hass = SimpleNamespace(disk={}, async_create_background_task=lambda coro, name: asyncio.create_task(coro))
        session = Session(Response(200, {"message": {"content": '{"title_en": null}'}}))
        worker = translator.Translator(hass, session, "test", "http://ollama.example", "test-model", lambda: None)
        notice = model.parse_feed([row()])[0]
        worker.enqueue(notice)
        worker.start()
        await asyncio.wait_for(worker.queue.join(), 1)
        worker.enqueue(notice)
        self.assertTrue(worker.queue.empty())
        self.assertEqual(worker.get(notice), {})
        self.assertEqual(notice.attributes()["summary_sv"], "Testtext")
        await worker.stop()

    async def test_coordinator_and_native_event_do_not_drop_bursts_or_replay(self):
        calls = []
        hass = SimpleNamespace(disk={}, session=None, bus=SimpleNamespace(async_fire=lambda *args: calls.append(args)))
        sub = SimpleNamespace(subentry_id="test-area", data=AREA)
        entry = SimpleNamespace(entry_id="test", options={}, get_subentries_of_type=lambda _: [sub])
        responses = iter([model.parse_feed([row(1)]), model.parse_feed([row(1), row(2), row(3), row(4, place="Other")]),
                          model.parse_feed([row(1), row(2), row(3), row(4, place="Other")])])
        async def fetch():
            return next(responses)
        c = coordinator.Coordinator(hass, entry, SimpleNamespace(fetch=fetch))
        c.data = await c._async_update_data()
        entity = event.NoticeEvent(c, sub)
        self.assertEqual(calls, [])
        c.data = await c._async_update_data()
        entity._handle_coordinator_update()
        self.assertEqual([write[1]["incident_id"] for write in entity.writes], [2, 3])
        self.assertEqual(calls[0][0], "polismyndigheten_events_new_incident")
        self.assertEqual(calls[0][1]["count"], 2)
        self.assertEqual(c.data["test-area"].count, 3)
        c.data = await c._async_update_data()
        entity._handle_coordinator_update()
        self.assertEqual(len(calls), 1)
        self.assertEqual(entity.writes[-1][1]["incident_id"], 3)
