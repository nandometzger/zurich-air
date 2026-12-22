"""Typed configuration loaded from a TOML file.

Every setting has a sensible default, so an empty (or missing) config file yields a
working Zürich setup. Unknown keys are rejected to catch typos early.
"""

from __future__ import annotations

import dataclasses
import datetime
import re
import string
import tomllib
import types
import typing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from zurich_air.processing.geo import distance_km
from zurich_air.schedule import QuietHours

# Zürich Airport (LSZH) runway thresholds as (lat1, lon1, lat2, lon2).
# Source: OurAirports (public domain), https://ourairports.com/
ZRH_RUNWAYS: tuple[tuple[float, float, float, float], ...] = (
    (47.45890, 8.53747, 47.45660, 8.57045),  # 10/28
    (47.48310, 8.53473, 47.46130, 8.56446),  # 14/32
    (47.47560, 8.53595, 47.44540, 8.55673),  # 16/34
)


# Traffic data sources that ``provider.sources`` may name (see data/provider.py).
SOURCE_NAMES: tuple[str, ...] = ("adsb_fi", "adsb_lol")

# Languages of the screen text, and the built-in calendars of special days.
LANGUAGES: tuple[str, ...] = ("en", "de")
CALENDAR_NAMES: tuple[str, ...] = ("swiss", "zurich", "seasons", "aviation")

# Pictures that a special day or countdown may show beside its text in the header.
ICON_NAMES: tuple[str, ...] = (
    "tree", "cake", "heart", "rings", "star", "egg", "swiss", "candle",
    "sun", "moon", "clock", "plane", "bell", "gift", "balloon", "flower", "leaf", "crown",
)  # fmt: skip

# The built-in special days that ``[days.texts]`` can replace (aviation anniversaries cannot).
SPECIAL_DAY_IDS: tuple[str, ...] = (
    "christmas_eve", "christmas_day", "st_stephens_day", "new_years_eve", "new_years_day",
    "swiss_national_day", "easter_sunday", "easter_monday", "fathers_day",
    "samichlaus", "sechselaeuten", "advent_1", "advent_2", "advent_3", "advent_4",
    "summer_time_begins", "summer_time_ends", "june_solstice", "december_solstice",
    "epiphany", "good_friday", "ascension", "whit_sunday", "whit_monday", "mothers_day",
    "federal_fast", "berchtolds_day", "labour_day", "knabenschiessen",
    "march_equinox", "september_equinox",
)  # fmt: skip

# An ICAO location indicator such as "LSZH" (in any case).
ICAO_CODE = re.compile(r"[A-Za-z0-9]{4}")
MIN_WEATHER_INTERVAL_S = 60.0  # METARs are issued every 30 minutes: no need to ask more often


class ConfigError(ValueError):
    """Raised for invalid configuration files."""


@dataclass(frozen=True)
class LocationConfig:
    name: str = "Zurich"
    latitude: float = 47.3769
    longitude: float = 8.5417
    timezone: str = "Europe/Zurich"


@dataclass(frozen=True)
class AirportConfig:
    code: str = "ZRH"
    icao: str = "LSZH"  # bundled runways, default METAR station and route checks
    latitude: float = 47.458056
    longitude: float = 8.548056
    elevation_ft: int = 1416
    runways: tuple[tuple[float, float, float, float], ...] = ZRH_RUNWAYS
    runways_in_use: bool = True  # infer them from the traffic (see processing/runways.py)


@dataclass(frozen=True)
class Place:
    """A named spot drawn on the radar, so that "over Winterthur" can be read off the scope."""

    name: str = ""
    latitude: float = 0.0
    longitude: float = 0.0


MAX_PLACES = 8
PLACE_NAME_MAX = 16


@dataclass(frozen=True)
class RadarConfig:
    range_km: float = 60.0
    ring_step_km: float = 20.0
    trails: bool = True
    overhead_km: float = 2.5  # name an aircraft this close to the centre; 0 turns the line off
    overhead_ceiling_m: float = 3000.0  # ... and below this altitude
    places: tuple[Place, ...] = ()  # up to MAX_PLACES named spots on the scope


@dataclass(frozen=True)
class DisplayConfig:
    backend: str = "mock"  # "mock" (PNG files) or "waveshare"
    width: int = 400
    height: int = 300
    rotation: int = 0  # degrees, applied by hardware backends only
    sleep_between_updates: bool = True  # e-paper: rest in deep sleep between updates
    full_refresh_every: int = 20  # e-paper: a full (flashing) refresh every N frames; 1 = always
    output_dir: str = "previews"
    altitude_units: str = "aviation"  # "aviation" (FL / ft, kt) or "metric" (m, km/h)
    title: str = ""  # header text; "" = "{location.name} · LIVE AIR TRAFFIC"
    language: str = "en"  # "en" or "de" (Swiss spelling); aviation words stay English


@dataclass(frozen=True)
class UpdateConfig:
    interval_s: float = 60.0
    stale_after_s: float = 300.0  # show "no data" once the last good fetch is this old
    hide_after_s: float = 1800.0  # then clear radar and list once it is this old
    quiet_hours: str = "23:30-06:00"  # local "HH:MM-HH:MM", may cross midnight; "" = none
    quiet_interval_s: float = 600.0  # seconds between updates during quiet hours

    @property
    def quiet(self) -> QuietHours | None:
        return QuietHours.parse(self.quiet_hours)


@dataclass(frozen=True)
class AircraftConfig:
    featured: int = 5
    max_altitude_ft: int = 60_000
    include_ground: bool = False
    stale_after_s: float = 60.0  # drop aircraft whose last position is older than this


@dataclass(frozen=True)
class RankingWeights:
    """Points each ranking component adds to an aircraft's score (see processing/ranking.py)."""

    arrival: float = 40.0  # full at the airport, half at ranking.phase_radius_km
    departure: float = 40.0
    notable_type: float = 30.0  # very large or rare: A380, 747, An-124, Beluga, C-17, …
    widebody: float = 10.0
    helicopter: float = 15.0
    rescue: float = 15.0  # air rescue callsign (Rega, SAZ…)
    military: float = 25.0
    interesting: float = 15.0  # flagged as interesting in the aircraft database
    low_altitude: float = 20.0  # full on the ground, nothing from 40 000 ft
    near_centre: float = 10.0  # full at the radar centre, nothing at its edge
    no_identity: float = -20.0  # neither callsign nor type: an uninformative row
    featured_before: float = 15.0  # stickiness: a newcomer must beat this margin


@dataclass(frozen=True)
class RankingConfig:
    phase_radius_km: float = 40.0  # arrivals and departures are recognised this close
    arrival_max_altitude_ft: int = 10_000
    departure_max_altitude_ft: int = 15_000
    min_vertical_rate_fpm: int = 300  # slower climbs and descents count as level flight
    max_track_offset_deg: float = 75.0  # track vs. the direct line to / from the airport
    weights: RankingWeights = field(default_factory=RankingWeights)
    rotate: bool = False  # give the rows that are not pinned to others in turn
    rotate_every_s: float = 120.0  # a multiple of update.interval_s


@dataclass(frozen=True)
class ProviderConfig:
    sources: tuple[str, ...] = SOURCE_NAMES  # tried in this order
    timeout_s: float = 10.0


@dataclass(frozen=True)
class WeatherConfig:
    """The airport's current weather from its METAR (see data/metar.py)."""

    enabled: bool = True
    station: str = ""  # ICAO code of the METAR station; "" = airport.icao
    interval_s: float = 600.0  # seconds between requests
    max_age_s: float = 5400.0  # older observations are not shown


@dataclass(frozen=True)
class RoutesConfig:
    """Verified routes in the flight list (see data/routes.py and processing/route_check.py)."""

    enabled: bool = True
    cache_dir: str = "cache/routes"  # downloaded route files; relative to the working directory


@dataclass(frozen=True)
class PersonalConfig:
    """Who the screen is for; ``{name}`` in greetings and the welcome card stands for it."""

    name: str = ""


@dataclass(frozen=True)
class PersonalDay:
    """A yearly (``"MM-DD"``) or one-off (``"YYYY-MM-DD"``) day with its own header text.

    A yearly day with *since* may use ``{years}`` in its text, the shown year minus *since*.
    """

    date: str = ""
    text: str = ""
    icon: str = "star"
    from_year: int | None = None  # yearly days only: first year shown
    until_year: int | None = None  # yearly days only: last year shown (inclusive)
    since: int | None = None  # yearly days only: the year {years} counts from


@dataclass(frozen=True)
class DayText:
    """A replacement for a built-in special day's text, and optionally its icon."""

    text: str = ""
    icon: str = ""  # "" = keep the built-in icon


@dataclass(frozen=True)
class Countdown:
    """A header text with the days left until *target*.

    With a full-date *target* (``"YYYY-MM-DD"``) it is shown once, from *start* on. With a
    yearly one (``"MM-DD"``) it is shown every year on the *days_before* days before it.
    """

    start: str = ""  # full-date target only
    target: str = ""  # "YYYY-MM-DD", or "MM-DD" for every year
    text: str = ""  # must contain {days}
    text_one: str = ""  # for the last day; "" = use text
    icon: str = "star"
    days_before: int | None = None  # yearly target only: show it this many days (1..60)


@dataclass(frozen=True)
class DaysConfig:
    calendars: tuple[str, ...] = ()  # names from CALENDAR_NAMES
    sechselaeuten: tuple[str, ...] = ()  # "YYYY-MM-DD" overrides of the computed date
    personal: tuple[PersonalDay, ...] = ()
    countdowns: tuple[Countdown, ...] = ()
    texts: dict[str, DayText] = field(default_factory=dict)  # by SPECIAL_DAY_IDS


@dataclass(frozen=True)
class WelcomeConfig:
    """The card shown for a while when the system starts (a boarding pass)."""

    passenger: str = ""
    origin: str = ""
    destination: str = ""
    gate: str = "1"
    message: str = ""  # up to three lines; "\n" starts a new one
    signed: str = ""
    flight: str = ""  # such as "ZA 101"; empty leaves FLIGHT off the card
    seat: str = ""  # such as "12A"; empty leaves SEAT off the card
    duration_s: float = 120.0


@dataclass(frozen=True)
class ManualConfig:
    contact: str = ""  # a line for the printed manual: whom to ask when something is wrong
    upcoming: bool = True  # list the coming personal days and countdowns; false keeps them secret


@dataclass(frozen=True)
class Config:
    location: LocationConfig = field(default_factory=LocationConfig)
    airport: AirportConfig = field(default_factory=AirportConfig)
    radar: RadarConfig = field(default_factory=RadarConfig)
    display: DisplayConfig = field(default_factory=DisplayConfig)
    update: UpdateConfig = field(default_factory=UpdateConfig)
    aircraft: AircraftConfig = field(default_factory=AircraftConfig)
    ranking: RankingConfig = field(default_factory=RankingConfig)
    provider: ProviderConfig = field(default_factory=ProviderConfig)
    weather: WeatherConfig = field(default_factory=WeatherConfig)
    routes: RoutesConfig = field(default_factory=RoutesConfig)
    personal: PersonalConfig = field(default_factory=PersonalConfig)
    days: DaysConfig = field(default_factory=DaysConfig)
    manual: ManualConfig = field(default_factory=ManualConfig)
    welcome: WelcomeConfig | None = None

    def __post_init__(self) -> None:
        _validate(self)

    @property
    def weather_station(self) -> str:
        """The METAR station, uppercase: ``weather.station``, else ``airport.icao``."""
        return (self.weather.station.strip() or self.airport.icao).upper()


def load_config(path: str | Path | None = None) -> Config:
    """Load configuration from *path*; return defaults if *path* is None."""
    if path is None:
        return Config()
    path = Path(path)
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    return _build(Config, data, "")


def _build(cls: type, data: dict[str, Any], prefix: str) -> Any:
    if not isinstance(data, dict):
        raise ConfigError(f"[{prefix.rstrip('.')}] must be a table")
    hints = typing.get_type_hints(cls)
    known = {f.name for f in dataclasses.fields(cls)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ConfigError(f"unknown config key(s): {', '.join(prefix + k for k in unknown)}")

    kwargs: dict[str, Any] = {}
    for name, value in data.items():
        hint = _unwrap_optional(hints[name])
        if dataclasses.is_dataclass(hint):
            kwargs[name] = _build(hint, value, f"{prefix}{name}.")
        else:
            kwargs[name] = _coerce(value, hint, prefix + name)
    return cls(**kwargs)


def _unwrap_optional(hint: Any) -> Any:
    """``X`` for ``X | None``, so an optional table is built like any other."""
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(hint) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return hint


def _coerce(value: Any, hint: Any, key: str) -> Any:
    origin = typing.get_origin(hint)
    if origin is dict:  # [days.texts]: id = "text" or id = { text = "…", icon = "…" }
        if not isinstance(value, dict):
            raise ConfigError(f"{key} must be a table")
        found = {}
        for item, entry in value.items():
            if isinstance(entry, str):
                entry = {"text": entry}
            found[item] = _build(DayText, entry, f"{key}.{item}.")
        return found
    if origin is tuple:
        if not isinstance(value, list):
            raise ConfigError(f"{key} must be an array")
        inner = typing.get_args(hint)[0]
        if dataclasses.is_dataclass(inner):  # an array of tables, named 1-based in errors
            tables = []
            for i, entry in enumerate(value, 1):
                if not isinstance(entry, dict):
                    raise ConfigError(f"{key}[{i}] must be a table")
                tables.append(_build(inner, entry, f"{key}[{i}]."))
            return tuple(tables)
        return tuple(_coerce(v, inner, key) for v in value)
    if (
        hint is str
        and isinstance(value, datetime.date)
        and not isinstance(value, datetime.datetime)
    ):
        return value.isoformat()  # an unquoted TOML date such as 2027-06-12
    if hint is float and isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, hint) or (hint is not bool and isinstance(value, bool)):
        raise ConfigError(f"{key} must be of type {hint.__name__}, got {value!r}")
    return value


def in_radar_range(place: Place, location: LocationConfig, range_km: float) -> bool:
    """Whether *place* is on a radar of *range_km* centred on *location*."""
    return distance_km(location.latitude, location.longitude, place.latitude, place.longitude) <= (
        range_km
    )


def _validate_places(cfg: Config) -> None:
    places = cfg.radar.places
    if len(places) > MAX_PLACES:
        raise ConfigError(f"radar.places: at most {MAX_PLACES} places, got {len(places)}")
    for i, place in enumerate(places, 1):
        key = f"radar.places[{i}]"
        if not place.name.strip():
            raise ConfigError(f"{key}.name: missing; give the text to draw beside the mark")
        if len(place.name) > PLACE_NAME_MAX:
            raise ConfigError(
                f"{key}.name: at most {PLACE_NAME_MAX} characters, got {place.name!r}"
            )
        if not -90 <= place.latitude <= 90 or not -180 <= place.longitude <= 180:
            raise ConfigError(f"{key}: latitude/longitude out of range")
        if not in_radar_range(place, cfg.location, cfg.radar.range_km):
            raise ConfigError(
                f"{key} ({place.name}) is outside the radar range of {cfg.radar.range_km:g} km"
            )


def _validate(cfg: Config) -> None:
    if not -90 <= cfg.location.latitude <= 90 or not -180 <= cfg.location.longitude <= 180:
        raise ConfigError("location latitude/longitude out of range")
    _validate_timezone(cfg.location.timezone)
    if cfg.radar.range_km <= 0 or cfg.radar.ring_step_km <= 0:
        raise ConfigError("radar.range_km and radar.ring_step_km must be positive")
    if cfg.radar.overhead_km < 0:
        raise ConfigError("radar.overhead_km must not be negative (0 turns the line off)")
    if cfg.radar.overhead_ceiling_m <= 0:
        raise ConfigError("radar.overhead_ceiling_m must be positive")
    _validate_places(cfg)
    if cfg.display.backend not in {"mock", "waveshare"}:
        raise ConfigError("display.backend must be 'mock' or 'waveshare'")
    if cfg.display.rotation not in {0, 90, 180, 270}:
        raise ConfigError("display.rotation must be one of 0, 90, 180, 270")
    full_every = cfg.display.full_refresh_every
    if isinstance(full_every, bool) or full_every < 1:
        raise ConfigError("display.full_refresh_every must be at least 1 (1 = always full)")
    if cfg.display.backend == "waveshare":
        validate_panel(cfg.display)
    if cfg.display.language not in LANGUAGES:
        raise ConfigError(f"display.language must be one of {', '.join(LANGUAGES)}")
    if cfg.display.altitude_units not in {"aviation", "metric"}:
        raise ConfigError("display.altitude_units must be 'aviation' or 'metric'")
    if not 0 <= cfg.aircraft.featured <= 6:
        raise ConfigError("aircraft.featured must be between 0 and 6")
    if cfg.update.interval_s < 10 or cfg.update.quiet_interval_s < 10:
        raise ConfigError("update.interval_s and update.quiet_interval_s must be at least 10 s")
    if cfg.update.stale_after_s <= 0 or cfg.aircraft.stale_after_s <= 0:
        raise ConfigError("update.stale_after_s and aircraft.stale_after_s must be positive")
    if cfg.update.hide_after_s < cfg.update.stale_after_s:
        raise ConfigError("update.hide_after_s must not be less than update.stale_after_s")
    try:
        QuietHours.parse(cfg.update.quiet_hours)
    except ValueError as exc:
        raise ConfigError(f"update.quiet_hours: {exc}") from None
    sources = cfg.provider.sources
    if not sources:
        raise ConfigError("provider.sources must name at least one source")
    unknown = [s for s in sources if s not in SOURCE_NAMES]
    if unknown:
        raise ConfigError(
            f"unknown provider source(s): {', '.join(unknown)}; "
            f"choose from {', '.join(SOURCE_NAMES)}"
        )
    if len(set(sources)) != len(sources):
        raise ConfigError("provider.sources must not repeat a source")
    if cfg.provider.timeout_s <= 0:
        raise ConfigError("provider.timeout_s must be positive")
    for runway in cfg.airport.runways:
        if len(runway) != 4:
            raise ConfigError("airport.runways entries must be [lat1, lon1, lat2, lon2]")
    if not ICAO_CODE.fullmatch(cfg.airport.icao):
        raise ConfigError(
            f"airport.icao must be a four-character ICAO code such as 'LSZH', "
            f"got {cfg.airport.icao!r}"
        )
    _validate_ranking(cfg.ranking)
    if cfg.ranking.rotate:
        _validate_rotation(cfg.ranking.rotate_every_s, cfg.update.interval_s)
    _validate_weather(cfg.weather)
    if not cfg.routes.cache_dir.strip():
        raise ConfigError("routes.cache_dir must not be empty")
    _validate_days(cfg)
    if cfg.welcome is not None:
        _validate_welcome(cfg.welcome, cfg.personal.name)
    from zurich_air.rendering import fit  # here: fit measures text, and imports this module

    for key, problem in fit.problems(cfg):
        raise ConfigError(f"{key}: {problem}")


PANEL_SIZE = (400, 300)  # the Waveshare 4.2" panel, landscape


def validate_panel(display: DisplayConfig) -> None:
    """The e-paper panel is 400 x 300 and landscape: only 0 and 180 degrees fit."""
    if (display.width, display.height) != PANEL_SIZE:
        raise ConfigError(
            f"display.width and display.height must be {PANEL_SIZE[0]} and {PANEL_SIZE[1]} "
            f"for the waveshare backend, not {display.width} and {display.height}"
        )
    if display.rotation not in {0, 180}:
        raise ConfigError(
            "display.rotation must be 0 or 180 for the waveshare backend: the 400 x 300 "
            "frame is landscape and a quarter turn would not fit the panel"
        )


def _validate_rotation(every_s: float, interval_s: float) -> None:
    steps = every_s / interval_s
    if steps < 1 or abs(steps - round(steps)) > 1e-9:
        raise ConfigError(
            f"ranking.rotate_every_s ({every_s:g} s) must be a whole multiple of "
            f"update.interval_s ({interval_s:g} s), at least one"
        )


def parse_day(text: str) -> tuple[int | None, int, int]:
    """``"MM-DD"`` as ``(None, month, day)``, ``"YYYY-MM-DD"`` as ``(year, month, day)``.

    ``"02-29"`` is allowed (a yearly day). Raises ``ValueError`` for anything else.
    """
    match = _DAY.fullmatch(text)
    if match is None:
        raise ValueError(f"{text!r} is not a date")
    year = int(match["year"]) if match["year"] else None
    month, day = int(match["month"]), int(match["day"])
    try:
        datetime.date(year or 2000, month, day)  # 2000 is a leap year
    except ValueError:
        raise ValueError(f"{text!r} is not a date") from None
    return year, month, day


_DAY = re.compile(r"(?:(?P<year>\d{4})-)?(?P<month>\d{2})-(?P<day>\d{2})")
_DAY_HINT = 'use "MM-DD" or "YYYY-MM-DD"'


def placeholders(text: str) -> set[str]:
    """The ``{field}`` names in *text*; ``ValueError`` for unbalanced braces."""
    return {field for _, field, _, _ in string.Formatter().parse(text) if field is not None}


def _check_text(key: str, text: str, allowed: set[str], name: str) -> None:
    """*text* uses only the *allowed* placeholders, and ``{name}`` only when a name is set."""
    try:
        found = placeholders(text)
    except ValueError as exc:
        raise ConfigError(f"{key}: {exc}") from None
    unknown = sorted(found - allowed)
    if unknown:
        use = ", ".join("{" + a + "}" for a in sorted(allowed)) or "no placeholders"
        raise ConfigError(f"{key}: unknown placeholder {{{unknown[0]}}}; this text may use {use}")
    if "name" in found and not name:
        raise ConfigError(f"{key} uses {{name}}, but personal.name is not set")


def _validate_icon(key: str, icon: str) -> None:
    if icon not in ICON_NAMES:
        raise ConfigError(f"{key}: unknown icon {icon!r}; choose from {', '.join(ICON_NAMES)}")


def _validate_days(cfg: Config) -> None:
    days, name = cfg.days, cfg.personal.name
    unknown = [c for c in days.calendars if c not in CALENDAR_NAMES]
    if unknown:
        raise ConfigError(
            f"days.calendars: unknown calendar(s) {', '.join(unknown)}; "
            f"choose from {', '.join(CALENDAR_NAMES)}"
        )
    if len(set(days.calendars)) != len(days.calendars):
        raise ConfigError("days.calendars must not repeat a calendar")
    years: set[int] = set()
    for entry in days.sechselaeuten:
        try:
            year, _, _ = parse_day(entry)
        except ValueError:
            year = None
        if year is None:
            raise ConfigError(f'days.sechselaeuten: {entry!r} is not a date; use "YYYY-MM-DD"')
        if year in years:
            raise ConfigError(f"days.sechselaeuten: more than one date for {year}")
        years.add(year)
    for i, day in enumerate(days.personal, 1):
        key = f"days.personal[{i}]"
        if not day.date:
            raise ConfigError(f"{key}.date: missing; {_DAY_HINT}")
        try:
            parse_day(day.date)
        except ValueError:
            raise ConfigError(f"{key}.date: {day.date!r} is not a date; {_DAY_HINT}") from None
        if not day.text.strip():
            raise ConfigError(f"{key}.text: must not be empty")
        _check_text(f"{key}.text", day.text, {"name", "years"}, name)
        _validate_icon(f"{key}.icon", day.icon)
        _validate_years(key, day)
        if day.since is None and "years" in _placeholders_or_none(day.text):
            raise ConfigError(f"{key}.text: {{years}} needs {key}.since, the year to count from")
    for special_id, override in days.texts.items():
        key = f"days.texts.{special_id}"
        if special_id not in SPECIAL_DAY_IDS:
            raise ConfigError(
                f"{key}: unknown special day; known ids: {', '.join(SPECIAL_DAY_IDS)}"
            )
        if not override.text.strip():
            raise ConfigError(f"{key}: the text must not be empty")
        _check_text(key, override.text, {"name"}, name)
        if override.icon:
            _validate_icon(f"{key}.icon", override.icon)
    for i, countdown in enumerate(days.countdowns, 1):
        _validate_countdown(f"days.countdowns[{i}]", countdown, name)


def _validate_years(key: str, day: PersonalDay) -> None:
    """``from_year``, ``until_year`` and ``since``: whole years, the first two in order, on a
    yearly day only."""
    first, last = day.from_year, day.until_year
    if first is None and last is None and day.since is None:
        return
    fields = (("from_year", first), ("until_year", last), ("since", day.since))
    if parse_day(day.date)[0] is not None:
        offender = next(name for name, value in fields if value is not None)
        raise ConfigError(f'{key}.{offender}: only applies to a yearly day (use "MM-DD")')
    for field_name, value in fields:
        if value is not None and not 1 <= value <= 9999:
            raise ConfigError(f"{key}.{field_name}: {value} is not a year")
    if first is not None and last is not None and first > last:
        raise ConfigError(f"{key}: from_year must not be after until_year")


MAX_DAYS_BEFORE = 60


def _validate_countdown(key: str, countdown: Countdown, name: str) -> None:
    try:
        target_year, month, day = parse_day(countdown.target)
    except ValueError:
        raise ConfigError(
            f"{key}.target: {countdown.target!r} is not a date; {_DAY_HINT}"
        ) from None
    if target_year is None:  # yearly: days_before, no start
        if countdown.start:
            raise ConfigError(f'{key}.start: not allowed with a yearly target ("MM-DD")')
        before = countdown.days_before
        if before is None or not 1 <= before <= MAX_DAYS_BEFORE:
            raise ConfigError(
                f"{key}.days_before: a yearly target needs a whole number from 1 "
                f"to {MAX_DAYS_BEFORE}, got {before!r}"
            )
    else:
        if countdown.days_before is not None:
            raise ConfigError(
                f'{key}.days_before: only applies to a yearly target ("MM-DD"); '
                f'a full-date target uses "start"'
            )
        try:
            start_year, start_month, start_day = parse_day(countdown.start)
            if start_year is None:
                raise ValueError(countdown.start)
            start = datetime.date(start_year, start_month, start_day)
        except ValueError:
            raise ConfigError(
                f'{key}.start: {countdown.start!r} is not a full date; use "YYYY-MM-DD"'
            ) from None
        if start >= datetime.date(target_year, month, day):
            raise ConfigError(f"{key}: start must be before target")
    if "days" not in _placeholders_or_none(countdown.text):
        raise ConfigError(f"{key}.text: must contain {{days}}, the number of days left")
    _check_text(f"{key}.text", countdown.text, {"days", "name"}, name)
    _check_text(f"{key}.text_one", countdown.text_one, {"name"}, name)
    _validate_icon(f"{key}.icon", countdown.icon)


def _placeholders_or_none(text: str) -> set[str]:
    try:
        return placeholders(text)
    except ValueError:
        return set()  # _check_text reports the braces


def _validate_welcome(welcome: WelcomeConfig, name: str) -> None:
    texts = ("passenger", "origin", "destination", "gate", "message", "signed", "flight", "seat")
    for field_name in texts:
        _check_text(f"welcome.{field_name}", getattr(welcome, field_name), {"name"}, name)
    if not welcome.passenger.strip():
        raise ConfigError("welcome.passenger must not be empty")
    if not welcome.gate.strip():
        raise ConfigError("welcome.gate must not be empty")
    if not 10 <= welcome.duration_s <= 3600:
        raise ConfigError("welcome.duration_s must be between 10 and 3600 seconds")


def _validate_timezone(name: str) -> None:
    """*name* is a zone the time zone database knows: the system's, or the tzdata package's.

    The app would otherwise stop with a traceback when it first converts a time.
    """
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        if not available_timezones():  # no database at all, so no name would do
            raise ConfigError(
                f"location.timezone: cannot look up {name!r}: this system has no time zone "
                "database (install the tzdata package)"
            ) from None
        raise ConfigError(
            f"location.timezone: unknown time zone {name!r}; use a name such as 'Europe/Zurich'"
        ) from None


def _validate_weather(weather: WeatherConfig) -> None:
    if weather.station.strip() and not ICAO_CODE.fullmatch(weather.station.strip()):
        raise ConfigError(
            f"weather.station must be empty or a four-character ICAO code such as 'LSZH', "
            f"got {weather.station!r}"
        )
    if weather.interval_s < MIN_WEATHER_INTERVAL_S:
        raise ConfigError(f"weather.interval_s must be at least {MIN_WEATHER_INTERVAL_S:.0f} s")
    if weather.max_age_s <= 0:
        raise ConfigError("weather.max_age_s must be positive")


MAX_WEIGHT = 100.0  # keeps every weight well below the emergency bonus (ranking.py)


def _validate_ranking(ranking: RankingConfig) -> None:
    if ranking.phase_radius_km <= 0:
        raise ConfigError("ranking.phase_radius_km must be positive")
    if ranking.arrival_max_altitude_ft <= 0 or ranking.departure_max_altitude_ft <= 0:
        raise ConfigError("ranking.*_max_altitude_ft must be positive")
    if ranking.min_vertical_rate_fpm <= 0:
        raise ConfigError("ranking.min_vertical_rate_fpm must be positive")
    if not 0 < ranking.max_track_offset_deg <= 90:
        raise ConfigError("ranking.max_track_offset_deg must be between 0 and 90")
    for f in dataclasses.fields(ranking.weights):
        if not -MAX_WEIGHT <= getattr(ranking.weights, f.name) <= MAX_WEIGHT:
            raise ConfigError(f"ranking.weights.{f.name} must be between -100 and 100")
    if ranking.weights.featured_before < 0:
        raise ConfigError("ranking.weights.featured_before must not be negative")
