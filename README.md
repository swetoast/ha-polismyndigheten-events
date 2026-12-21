# Polismyndigheten Events

An independent Home Assistant custom integration for Swedish police notices, built directly on Polismyndigheten's public events API. It is not affiliated with Polismyndigheten.

## Installation

Targeted at **Home Assistant Core 2026.12.3** (the same custom-component layout applies to Home Assistant Container and Home Assistant OS). This build has offline unit test coverage, not an end-to-end live run in either installation type.

### Marketplace (custom repository)

1. Once this repository is public on GitHub, open **Settings > Marketplace > Custom repositories**.
2. Add [ha-polismyndigheten-events](https://github.com/swetoast/ha-polismyndigheten-events) as an **Integration**, then install **Polismyndigheten Events**.
3. Restart Home Assistant, then go to **Settings > Devices & services** and add **Polismyndigheten Events**.

### Manual installation

1. Extract the archive and copy `custom_components/polismyndigheten_events` into your Home Assistant `custom_components` directory (for Container, the host directory mounted at `/config`).
2. Restart Home Assistant and go to **Settings > Devices & services > Add integration > Polismyndigheten Events**.
3. Configure your first area without YAML—for example, enter `Borås`, choose **City or county name**, and leave the radius center blank. Add, edit, or remove additional areas from the integration's entry page.

## Moving from the previous package

Home Assistant treats the new integration domain as a separate integration. Set it up fresh, update automations referencing the old entity IDs or previous bus event, and remove the old integration once the new one is working. Area settings and the translation cache are not migrated automatically.

## Entities and event behavior

* **Notices in the last 24 hours**: Counts matching public notices using the timestamp reported by Polisen (not the fetch time), refreshing on each successful poll. Attributes expose only the latest matching notice rather than the full feed. Failed polls mark entities unavailable instead of reporting a misleading `0`.
* **New police notice**: A per-area native event entity that emits `incident_reported` (or `summary_reported` when summaries are enabled), writing one state per matching notice even when multiple notices arrive in one poll.
* **Automation triggers**: Trigger on the event entity *or* listen for `polismyndigheten_events_new_incident` (a cross-area batch event with `count` and `incidents`). Overlapping areas emit once per matching area, so pick one trigger path to avoid duplicate notifications.
* **Baseline, deduplication, and translation timing**: The first successful poll after setup, restart, or reload establishes a silent baseline. Already-seen notices do not re-fire on edits or later polls, notices older than 24 hours do not trigger, and notices missed during downtime are not replayed on startup. Events do not wait for Ollama—use `title_sv` and `summary_sv` for reliable notification text; once a translation finishes, the count sensor's latest notice gains `title_en` and `summary_en` without firing another event.

## Area matching and polling

* **City or county name**: Exact match against Polisen's place name, ignoring case, accents, and a trailing `kommun` (e.g., `Borås kommun` matches `Borås`, while `Västra Götalands län` and `Boråsvägen` do not). Separate extra exact aliases with commas, and optional category filters with semicolons (e.g., `Inbrott;Stöld;Trafikolycka`). Summaries are skipped by default.
* **Radius / Name or radius**: Matches using a configurable radius around a manually entered `latitude, longitude` center (or either rule for **Name or radius**). Polisen publishes municipality/county centers rather than incident coordinates, so radius matching can include neighboring municipalities or miss nearby events; no street-level pins are created.
* **Polling and limits**: One shared request runs every 10 minutes during normal polling over HTTPS with an identifying `User-Agent`, a 65-second minimum interval per instance, cooldown handling for HTTP `429`, and endpoint shutoff for the running instance on HTTP `404`. Expect a limited selection of preliminary notices rather than a live dispatch feed or comprehensive crime statistics.

## Optional English translations (Ollama)

Open **Configure** on the integration and set an Ollama base URL reachable from Home Assistant plus the exact installed local model tag (leave the URL blank to disable). In Container setups, loopback addresses only work if Ollama shares Home Assistant's network namespace; otherwise use a reachable NAS address or container DNS name and port. No model installation or cloud translation account is required.

* **Queueing and caching**: The first poll queues only the latest matching notice per area; later polls also queue newly matched notices up to the bounded queue capacity. A single background worker validates responses and persists translations in Home Assistant storage (shared across areas, surviving restarts, keyed by Swedish text so edits get a new key, up to 1,024 entries). Changing the model does not invalidate cached entries.
* **Failure handling**: On Ollama errors, Swedish text remains available and the worker backs off; a failed translation for the latest notice can be retried on a later poll. Translations are machine-generated—treat the original Swedish notice as authoritative.

## Testing and references

Offline unit tests use synthetic notices and simulated Home Assistant, HTTP, and storage boundaries to cover exact/radius matching, category filtering, startup suppression, duplicate IDs, multi-notice polls, rate limits, translation failures, and cache reuse across worker reloads. Run them with `python -m unittest discover -s tests -v` in an environment with `aiohttp`. Live Polisen connectivity, Home Assistant onboarding, and Ollama model output were not verified in the build environment.

* **Polismyndigheten**: [Events API](https://polisen.se/om-polisen/om-webbplatsen/oppna-data/api-over-polisens-handelser/) and [open data rules](https://polisen.se/om-polisen/om-webbplatsen/oppna-data/regler-for-oppna-data/)
* **Home Assistant**: [Config subentries](https://contributors.home-assistant.io/core/integrations/subentries/) and [event entities](https://developers.home-assistant.io/docs/core/entity/event/)
* **Ollama**: [Structured outputs](https://docs.ollama.com/capabilities/structured-outputs)

Report bugs or request changes in the [GitHub issue tracker](https://github.com/swetoast/ha-polismyndigheten-events/issues).
