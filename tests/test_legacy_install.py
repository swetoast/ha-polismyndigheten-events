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
from unittest.mock import AsyncMock, patch

from aiohttp import ClientConnectionError

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "brottskartan"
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

    @property
    def available(self):
        return self.coordinator.last_update_success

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
    model, feed, translator, coordinator, event, sensor = [importlib.import_module(f"{PACKAGE}.{name}") for name in
                                                   ("model", "feed", "translator", "coordinator", "event", "sensor")]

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

    async def test_translation_failure_preserves_original_and_bounds_retries(self):
        hass = SimpleNamespace(disk={}, async_create_background_task=lambda coro, name: asyncio.create_task(coro))
        bad = Response(503)
        session = Session(bad, bad, bad)
        worker = translator.Translator(hass, session, "test", "http://ollama.example", "test-model", lambda: None)
        notice = model.parse_feed([row()])[0]
        worker.enqueue(notice)
        sleep = AsyncMock()
        with patch.object(translator, "asyncio", SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError)):
            worker.start()
            await asyncio.wait_for(worker.queue.join(), 1)
            await worker.stop()
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(sleep.await_count, 2)
        self.assertFalse(worker.pending)
        self.assertEqual(worker.get(notice), {})
        self.assertEqual(notice.attributes()["summary_sv"], "Testtext")

    async def test_arrival_during_backoff_is_translated_after_retry(self):
        hass = SimpleNamespace(disk={}, async_create_background_task=lambda coro, name: asyncio.create_task(coro))
        result = {"title_en": "Test", "summary_en": "Test text"}
        good = Response(200, {"message": {"content": json.dumps(result)}})
        session = Session(Response(503), good, good)
        worker = translator.Translator(hass, session, "test", "http://ollama.example", "test-model", lambda: None)
        first, second = model.parse_feed([row(1), row(2)])
        sleeping, release = asyncio.Event(), asyncio.Event()
        async def sleep(delay):
            self.assertGreater(delay, 0)
            sleeping.set()
            await release.wait()
        worker.enqueue(first)
        with patch.object(translator, "asyncio", SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError)):
            worker.start()
            try:
                await asyncio.wait_for(sleeping.wait(), 1)
                worker.enqueue(second)
                worker.enqueue(second)
                self.assertEqual(worker.queue.qsize(), 2)
                self.assertEqual(len(session.calls), 1)
                release.set()
                await asyncio.wait_for(worker.queue.join(), 1)
                self.assertEqual(worker.get(first), result)
                self.assertEqual(worker.get(second), result)
            finally:
                await worker.stop()
        self.assertEqual(len(session.calls), 3)

    async def test_feed_retains_last_good_without_masking_failure(self):
        class Offline(Response):
            async def __aenter__(self):
                raise ClientConnectionError("offline")
        session = Session(Response(200, [row(1)]), Offline(0), Response(200, [row(2)]))
        client = feed.PoliceFeed(session)
        with patch.object(feed, "monotonic", return_value=100):
            first = await client.fetch()
        with patch.object(feed, "monotonic", return_value=200):
            with self.assertRaises(feed.FeedError):
                await client.fetch()
            with self.assertRaisesRegex(feed.FeedError, "Waiting before retrying"):
                await client.fetch()
            self.assertIs(client.last, first)
            self.assertEqual(len(session.calls), 2)
        with patch.object(feed, "monotonic", return_value=265):
            self.assertEqual((await client.fetch())[0].id, 2)

    async def test_lru_and_no_duplicate_shutdown_save(self):
        hass = SimpleNamespace(disk={}, async_create_background_task=lambda coro, name: asyncio.create_task(coro))
        result = {"title_en": "Test", "summary_en": "Test text"}
        response = Response(200, {"message": {"content": json.dumps(result)}})
        worker = translator.Translator(hass, Session(response), "test", "http://ollama.example", "test-model", lambda: None)
        worker.store.async_save = AsyncMock()
        first, second, third = model.parse_feed([row(1), row(2), row(3)])
        worker.cache[translator.content_key(first)] = result
        worker.cache[translator.content_key(second)] = result
        self.assertEqual(worker.get(first), result)
        worker.enqueue(third)
        with patch.object(translator, "CACHE_LIMIT", 2):
            worker.start()
            await asyncio.wait_for(worker.queue.join(), 1)
            await worker.stop()
        self.assertEqual(worker.get(first), result)
        self.assertEqual(worker.get(second), {})
        self.assertEqual(worker.get(third), result)
        self.assertEqual(worker.store.async_save.await_count, 1)

    async def test_storage_error_keeps_translation_and_retries_dirty_save(self):
        hass = SimpleNamespace(disk={}, async_create_background_task=lambda coro, name: asyncio.create_task(coro))
        result = {"title_en": "Test", "summary_en": "Test text"}
        response = Response(200, {"message": {"content": json.dumps(result)}})
        changed = []
        worker = translator.Translator(hass, Session(response), "test", "http://ollama.example", "test-model", lambda: changed.append(True))
        worker.store.async_save = AsyncMock(side_effect=[OSError("test"), None])
        notice = model.parse_feed([row()])[0]
        worker.enqueue(notice)
        worker.start()
        with self.assertLogs(translator.__name__, level="WARNING"):
            await asyncio.wait_for(worker.queue.join(), 1)
        self.assertEqual(worker.get(notice), result)
        self.assertEqual(changed, [True])
        self.assertTrue(worker.dirty)
        await worker.stop()
        self.assertFalse(worker.dirty)
        self.assertEqual(worker.store.async_save.await_count, 2)

    async def test_empty_source_rejects_invented_summary(self):
        hass = SimpleNamespace(disk={})
        result = {"title_en": "Test", "summary_en": "Invented"}
        response = Response(200, {"message": {"content": json.dumps(result)}})
        worker = translator.Translator(hass, Session(response), "test", "http://ollama.example", "test-model", lambda: None)
        notice = replace(model.parse_feed([row()])[0], summary="")
        worker.cache[translator.content_key(notice)] = result
        self.assertEqual(worker.get(notice), {})
        self.assertTrue(worker.dirty)
        with self.assertRaisesRegex(ValueError, "no source text"):
            await worker._translate(notice)

    async def test_entities_handle_missing_area_without_replaying_initial_snapshot(self):
        c = SimpleNamespace(data=None, last_update_success=False, translator=SimpleNamespace(get=lambda _: {}))
        sub = SimpleNamespace(subentry_id="test-area", data=AREA)
        ent, count = event.NoticeEvent(c, sub), sensor.NoticeCount(c, sub)
        for data in (None, {}):
            c.data = data
            ent._handle_coordinator_update()
            self.assertFalse(ent.available)
            self.assertFalse(count.available)
            self.assertIsNone(count.native_value)
            self.assertEqual(count.extra_state_attributes, {"attribution": model.SOURCE})
        c.last_update_success = True
        first, second = model.parse_feed([row(1), row(2)])
        c.data = {"test-area": coordinator.AreaState(1, first, (first,))}
        ent._handle_coordinator_update()
        self.assertTrue(ent.available)
        self.assertEqual(count.native_value, 1)
        self.assertFalse(any(ent.writes))
        c.data = {"test-area": coordinator.AreaState(2, second, (second,))}
        ent._handle_coordinator_update()
        self.assertEqual(ent.writes[-1][1]["incident_id"], second.id)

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
        self.assertEqual(calls[0][0], "brottskartan_new_incident")
        self.assertEqual(calls[0][1]["count"], 2)
        self.assertEqual(c.data["test-area"].count, 3)
        c.data = await c._async_update_data()
        entity._handle_coordinator_update()
        self.assertEqual(len(calls), 1)
        self.assertEqual(entity.writes[-1][1]["incident_id"], 3)

    async def test_malformed_ollama_responses_do_not_back_off(self):
        hass = SimpleNamespace(disk={}, async_create_background_task=lambda coro, name: asyncio.create_task(coro))
        good = {"title_en": "Test", "summary_en": "Test text"}
        session = Session(Response(200, []), Response(200, {"message": None}),
                          Response(200, {"message": {"content": "invalid"}}),
                          Response(200, {"message": {"content": json.dumps(good)}}))
        worker = translator.Translator(hass, session, "test", "http://ollama.example", "test-model", lambda: None)
        notices = [model.parse_feed([row(i)])[0] for i in range(1, 5)]
        for notice in notices:
            worker.enqueue(notice)
        worker.start()
        try:
            await asyncio.wait_for(worker.queue.join(), 1)
            self.assertEqual(worker.retry_after, 0)
            self.assertEqual(worker.get(notices[-1]), good)
            self.assertEqual(len(session.calls), 4)
        finally:
            await worker.stop()

    async def test_lru_hit_order_survives_reload(self):
        hass = SimpleNamespace(disk={})
        def make():
            return translator.Translator(hass, Session(), "test", "http://ollama.example", "test-model", lambda: None)
        worker = make()
        first, second = model.parse_feed([row(1), row(2)])
        keys = [translator.content_key(n) for n in (first, second)]
        result = {"title_en": "Test", "summary_en": "Test text"}
        worker.cache.update(dict.fromkeys(keys, result))
        worker.get(first)
        await worker.stop()
        worker = make()
        with patch.object(translator, "CACHE_LIMIT", 1):
            await worker.load()
        self.assertEqual(list(worker.cache), keys[:1])

    async def test_stored_radius_and_duplicate_feed_revision(self):
        notice = model.parse_feed([row()])[0]
        data = AREA | {"mode": "radius", "center": "57.72,12.94"}
        for value in (None, True, "invalid", "nan", -1, 201):
            self.assertFalse(model.Area.from_data(data | {"radius_km": value}).match(notice))
        self.assertTrue(model.Area.from_data(data | {"radius_km": "15"}).match(notice))
        self.assertTrue(model.Area.from_data(data | {"radius_km": "bad", "mode": "hybrid"}).match(notice))
        old, revised = row(age=2), row(age=1) | {"summary": "Revised"}
        tracker = model.NoticeTracker()
        tracker.update(model.parse_feed([old]), NOW)
        fresh, new = tracker.update(model.parse_feed([old, revised]), NOW)
        self.assertEqual(fresh[0].summary, "Revised")
        self.assertEqual(new, ())

    async def test_transient_retry_moves_behind_other_queued_notice(self):
        hass = SimpleNamespace(disk={}, async_create_background_task=lambda coro, name: asyncio.create_task(coro))
        good = Response(200, {"message": {"content": json.dumps({"title_en": "Test", "summary_en": "Test text"})}})
        session = Session(Response(503), good, good)
        worker = translator.Translator(hass, session, "test", "http://ollama.example", "test-model", lambda: None)
        first = model.parse_feed([row(1) | {"name": "First"}])[0]
        second = model.parse_feed([row(2) | {"name": "Second"}])[0]
        worker.enqueue(first)
        worker.enqueue(second)
        sleep = AsyncMock()
        with patch.object(translator, "asyncio", SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError)):
            worker.start()
            try:
                await asyncio.wait_for(worker.queue.join(), 1)
            finally:
                await worker.stop()
        titles = [json.loads(args["json"]["messages"][1]["content"])["title"] for _, args in session.calls]
        self.assertEqual(titles, ["First", "Second", "First"])
        self.assertEqual(sleep.await_count, 1)

    async def test_removal_clears_shared_feed_only_for_last_entry(self):
        class ConfigEntry:
            def __class_getitem__(cls, item):
                return cls
        storage = AsyncMock()
        imports = {
            "homeassistant.config_entries": {"ConfigEntry": ConfigEntry},
            "homeassistant.const": {"Platform": SimpleNamespace(SENSOR="sensor", EVENT="event")},
            "homeassistant.helpers.aiohttp_client": modules["homeassistant.helpers.aiohttp_client"],
            "homeassistant.helpers.storage": {"Store": lambda *args: storage},
        }
        with patch.dict(sys.modules, {name: ModuleType(name) for name in imports} | {
            f"{PACKAGE}.coordinator": coordinator, f"{PACKAGE}.feed": feed,
        }):
            for name, attrs in imports.items():
                vars(sys.modules[name]).update(attrs)
            integration = importlib.import_module(f"{PACKAGE}.__init__")
        entry = SimpleNamespace(entry_id="one")
        other = SimpleNamespace(entry_id="two")
        entries = [entry, other]
        client = object()
        hass = SimpleNamespace(data={model.DOMAIN: client}, config_entries=SimpleNamespace(async_entries=lambda _: entries))
        await integration.async_remove_entry(hass, entry)
        self.assertIs(hass.data[model.DOMAIN], client)
        entries[:] = [other]
        await integration.async_remove_entry(hass, other)
        self.assertNotIn(model.DOMAIN, hass.data)
        self.assertEqual(storage.async_remove.await_count, 2)

    async def test_existing_entry_renamed_in_place_and_custom_title_preserved(self):
        class ConfigEntry:
            def __class_getitem__(cls, item):
                return cls

        runtime = SimpleNamespace(async_config_entry_first_refresh=AsyncMock(),
                                  translator=SimpleNamespace(start=lambda: None))
        imports = {
            "homeassistant.config_entries": {"ConfigEntry": ConfigEntry},
            "homeassistant.const": {"Platform": SimpleNamespace(SENSOR="sensor", EVENT="event")},
            "homeassistant.helpers.aiohttp_client": modules["homeassistant.helpers.aiohttp_client"],
            "homeassistant.helpers.storage": modules["homeassistant.helpers.storage"],
        }
        with patch.dict(sys.modules, {name: ModuleType(name) for name in imports} | {
            f"{PACKAGE}.coordinator": coordinator, f"{PACKAGE}.feed": feed,
        }):
            for name, attrs in imports.items():
                vars(sys.modules[name]).update(attrs)
            integration = importlib.import_module(f"{PACKAGE}.__init__")
        updates = []
        def update_entry(entry, **kwargs):
            updates.append((entry.entry_id, kwargs))
            entry.title = kwargs["title"]
        hass = SimpleNamespace(data={model.DOMAIN: object()}, config_entries=SimpleNamespace(
            async_update_entry=update_entry, async_forward_entry_setups=AsyncMock()))
        areas = {"existing-area": {"name": "Borås"}}
        options = {"ollama_model": "test-model"}
        entry = SimpleNamespace(entry_id="existing-entry", domain="brottskartan", title="Brottskartan",
                                unique_id="brottskartan", subentries=areas, options=options,
                                add_update_listener=lambda _: None, async_on_unload=lambda _: None)
        with patch.object(integration, "Coordinator", return_value=runtime):
            self.assertTrue(await integration.async_setup_entry(hass, entry))
            self.assertTrue(await integration.async_setup_entry(hass, entry))
            entry.title = "Custom title"
            self.assertTrue(await integration.async_setup_entry(hass, entry))
        self.assertEqual(updates, [("existing-entry", {"title": "Polismyndigheten Events"})])
        self.assertEqual(entry.title, "Custom title")
        self.assertEqual(entry.unique_id, "brottskartan")
        self.assertIs(entry.subentries, areas)
        self.assertIs(entry.options, options)
        self.assertEqual(hass.config_entries.async_forward_entry_setups.await_count, 3)
