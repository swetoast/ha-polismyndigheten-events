"""Normalize Polisen notices and match configured areas."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
import unicodedata
from urllib.parse import urljoin, urlsplit

DOMAIN = "polismyndigheten_events"
API_URL = "https://polisen.se/api/events"
SOURCE = "Polismyndigheten"
WINDOW = timedelta(hours=24)
TYPES_EN = dict(zip(
    ("Brand", "Brand automatlarm", "Inbrott", "Inbrott, försök", "Misshandel",
     "Narkotikabrott", "Rattfylleri", "Rån", "Skadegörelse", "Stöld",
     "Trafikbrott", "Trafikolycka", "Sammanfattning natt", "Sammanfattning dag",
     "Sammanfattning kväll", "Sammanfattning dygn"),
    ("Fire", "Automatic fire alarm", "Burglary", "Attempted burglary", "Assault",
     "Drug offence", "Impaired driving", "Robbery", "Vandalism", "Theft",
     "Traffic offence", "Traffic accident", "Overnight summary", "Day summary",
     "Evening summary", "24-hour summary"), strict=True))


def place_key(value: str) -> str:
    """Normalize accents and optional municipality suffix, never substrings."""
    folded = unicodedata.normalize("NFKD", value.casefold())
    return " ".join("".join(c for c in folded if not unicodedata.combining(c)).split()).removesuffix(" kommun")


def point(value: object) -> tuple[float, float] | None:
    if not isinstance(value, str):
        return None
    try:
        lat, lon = map(float, value.split(","))
    except ValueError:
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon) else None


def parse_radius(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        radius = float(value)
    except (ValueError, OverflowError):
        return None
    return radius if 0.1 <= radius <= 200 else None


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2)**2
    return 12742 * math.asin(math.sqrt(max(0, min(1, h))))


@dataclass(frozen=True, slots=True)
class Notice:
    id: int
    time: datetime
    category: str
    title: str
    summary: str
    location: str
    coordinates: tuple[float, float] | None
    url: str | None

    @property
    def is_summary(self) -> bool:
        return self.category.casefold().startswith("sammanfattning")

    def attributes(self) -> dict:
        values = {"incident_id": self.id, "incident_time": self.time.isoformat(),
                  "category": self.category, "category_en": TYPES_EN.get(self.category),
                  "title_sv": self.title, "summary_sv": self.summary,
                  "location": self.location, "url": self.url, "attribution": SOURCE}
        return {key: value for key, value in values.items() if value is not None}


def parse_feed(payload: object) -> tuple[Notice, ...]:
    if not isinstance(payload, list):
        raise ValueError("Expected a list of police notices")
    notices = {}
    for row in payload:
        try:
            if not isinstance(row, dict):
                continue
            ident = row["id"]
            if type(ident) is not int or ident <= 0:
                continue
            when = datetime.fromisoformat(row["datetime"])
            if when.utcoffset() is None:
                continue
            location = row["location"]
            category, title, summary, place = row["type"], row["name"], row["summary"], location["name"]
            if not all(isinstance(s, str) for s in (category, title, summary, place)) or not all(s.strip() for s in (category, title, place)):
                continue
            path = row.get("url")
            url = None
            if isinstance(path, str) and path:
                candidate = urljoin(API_URL, path)
                parsed = urlsplit(candidate)
                if parsed.scheme == "https" and parsed.netloc == "polisen.se" and parsed.path.startswith("/aktuellt/handelser/"):
                    url = candidate
            notice = Notice(ident, when.astimezone(timezone.utc), category.strip(), title.strip(),
                            summary.strip(), place.strip(), point(location.get("gps")), url)
            previous = notices.get(ident)
            # The API provides no revision timestamp. For equal event times,
            # use the last valid row in this response as a tie-breaker.
            if previous is None or notice.time >= previous.time:
                notices[ident] = notice
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if payload and not notices:
        raise ValueError("No valid notices in a non-empty police feed")
    return tuple(sorted(notices.values(), key=lambda n: (n.time, n.id), reverse=True))


@dataclass(frozen=True, slots=True)
class Area:
    name: str
    mode: str
    names: frozenset[str]
    categories: frozenset[str]
    ignore_summaries: bool
    center: tuple[float, float] | None
    radius: float | None

    @classmethod
    def from_data(cls, data):
        name = data["name"]
        radius = parse_radius(data.get("radius_km"))
        return cls(name, data["mode"], frozenset(filter(None, map(place_key, [name, *data.get("aliases", "").split(",")]))),
                   frozenset(s.strip().casefold() for s in data.get("categories", "").split(";") if s.strip()),
                   data["ignore_summaries"], point(data.get("center")), radius)

    def matching_key(self):
        """Compare effective matching rules, not display names or inactive fields."""
        names = self.names if self.mode != "radius" else frozenset()
        circle = (self.center, self.radius) if self.mode != "name" and self.center and self.radius else None
        return names, circle, self.categories, self.ignore_summaries

    def match(self, notice: Notice) -> bool:
        if (self.ignore_summaries and notice.is_summary) or (self.categories and notice.category.casefold() not in self.categories):
            return False
        if self.mode != "radius" and place_key(notice.location) in self.names:
            return True
        return bool(self.mode != "name" and self.radius is not None and self.center and notice.coordinates and
                    distance_km(self.center, notice.coordinates) <= self.radius)


class NoticeTracker:
    """Prime from the first feed, then emit each recently occurring ID once."""

    def __init__(self):
        self.seen: dict[int, datetime] = {}
        self.primed = False

    def update(self, notices: tuple[Notice, ...], now: datetime):
        fresh = tuple(n for n in notices if now - WINDOW < n.time <= now)
        self.seen = {key: when for key, when in self.seen.items() if when > now - timedelta(days=30)}
        new = tuple(n for n in reversed(fresh) if self.primed and n.id not in self.seen)
        self.seen.update((n.id, now) for n in notices)
        self.primed = True
        return fresh, new
