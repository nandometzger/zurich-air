import json
import re
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

import pytest

from zurich_air import config
from zurich_air.config import (
    Config,
    ConfigError,
    Countdown,
    DaysConfig,
    DayText,
    LocationConfig,
    ManualConfig,
    PersonalConfig,
    PersonalDay,
    WelcomeConfig,
    load_config,
)

ROOT = Path(__file__).resolve().parents[1]


def test_defaults_are_zurich():
    cfg = Config()
    assert cfg.location.name == "Zurich"
    assert cfg.location.latitude == pytest.approx(47.3769)
    assert cfg.display.width == 400
    assert cfg.display.height == 300


def test_example_config_loads_and_matches_defaults():
    cfg = load_config(ROOT / "config.example.toml")
    assert cfg == Config()


def test_none_path_returns_defaults():
    assert load_config(None) == Config()


def test_partial_override(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[location]\nname = "Bern"\nlatitude = 46.948\nlongitude = 7.447\n')
    cfg = load_config(path)
    assert cfg.location.name == "Bern"
    assert cfg.radar.range_km == 60.0  # untouched default


def test_int_promoted_to_float(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[radar]\nrange_km = 50\n")
    cfg = load_config(path)
    assert isinstance(cfg.radar.range_km, float)


@pytest.mark.parametrize(
    "toml",
    [
        "[radar]\nrange_kms = 50\n",  # typo
        "[nonsense]\nx = 1\n",
        '[radar]\nrange_km = "far"\n',
        "[display]\nrotation = 45\n",
        '[display]\nbackend = "crt"\n',
        "[aircraft]\nfeatured = 12\n",
        "[radar]\ntrails = 1\n",
    ],
)
def test_invalid_configs_rejected(tmp_path, toml):
    path = tmp_path / "config.toml"
    path.write_text(toml)
    with pytest.raises(ConfigError):
        load_config(path)


def test_time_zone_override(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[location]\ntimezone = "America/New_York"\n')
    assert load_config(path).location.timezone == "America/New_York"


@pytest.mark.parametrize(
    "name", ["Europe/Zurch", "Mars/Olympus_Mons", "Europe", "", "../etc/passwd", "/etc/localtime"]
)
def test_unknown_time_zone_rejected(tmp_path, name):
    path = tmp_path / "config.toml"
    path.write_text(f"[location]\ntimezone = {json.dumps(name)}\n")  # a TOML string, too
    with pytest.raises(ConfigError) as exc:
        load_config(path)
    assert str(exc.value).startswith(f"location.timezone: unknown time zone {name!r}; ")


def test_missing_time_zone_database_is_named(monkeypatch):
    def not_found(key):
        raise ZoneInfoNotFoundError(f"No time zone found with key {key}")

    monkeypatch.setattr(config, "ZoneInfo", not_found)
    monkeypatch.setattr(config, "available_timezones", set)  # neither system nor tzdata
    with pytest.raises(ConfigError, match=r"no time zone database.*install the tzdata package"):
        Config(location=LocationConfig(timezone="Europe/Zurich"))


def test_missing_file_rejected(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.toml")


def test_provider_sources(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[provider]\nsources = ["adsb_lol"]\n')
    assert load_config(path).provider.sources == ("adsb_lol",)
    assert Config().provider.sources == ("adsb_fi", "adsb_lol")


def test_display_staleness_is_separate_from_position_age():
    cfg = Config()
    assert cfg.update.stale_after_s == 300.0
    assert cfg.aircraft.stale_after_s == 60.0


def test_update_defaults_hide_old_data_and_slow_down_at_night():
    update = Config().update
    assert update.stale_after_s < update.hide_after_s == 1800.0
    assert str(update.quiet) == "23:30-06:00"
    assert update.quiet_interval_s == 600.0


def test_quiet_hours_override_and_disable(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[update]\nquiet_hours = "22:00-07:00"\nquiet_interval_s = 300\n')
    update = load_config(path).update
    assert str(update.quiet) == "22:00-07:00"
    assert update.quiet_interval_s == 300.0
    path.write_text('[update]\nquiet_hours = ""\n')
    assert load_config(path).update.quiet is None


@pytest.mark.parametrize(
    "toml",
    [
        '[provider]\nsources = ["flightradar"]\n',
        "[provider]\nsources = []\n",
        '[provider]\nsources = ["adsb_fi", "adsb_fi"]\n',
        '[provider]\nsources = "adsb_fi"\n',
        '[provider]\nname = "adsb_lol"\n',  # replaced by sources
        "[provider]\ntimeout_s = 0\n",
        "[update]\nstale_after_s = -1\n",
        "[update]\nhide_after_s = 60\n",  # shorter than stale_after_s
        '[update]\nquiet_hours = "late"\n',
        '[update]\nquiet_hours = "23:30-23:30"\n',
        '[update]\nquiet_hours = "23:30-25:00"\n',
        "[update]\nquiet_hours = 23\n",
        "[update]\nquiet_interval_s = 5\n",
    ],
)
def test_invalid_provider_and_update_configs_rejected(tmp_path, toml):
    path = tmp_path / "config.toml"
    path.write_text(toml)
    with pytest.raises(ConfigError):
        load_config(path)


def test_ranking_defaults_and_partial_override(tmp_path):
    assert Config().ranking.weights.featured_before > 0
    assert Config().ranking.max_track_offset_deg <= 90
    path = tmp_path / "config.toml"
    path.write_text("[ranking]\nmax_track_offset_deg = 60\n\n[ranking.weights]\nhelicopter = 50\n")
    ranking = load_config(path).ranking
    assert ranking.max_track_offset_deg == 60.0
    assert ranking.weights.helicopter == 50.0
    assert isinstance(ranking.weights.helicopter, float)
    assert ranking.weights.arrival == Config().ranking.weights.arrival  # untouched default
    assert ranking.phase_radius_km == Config().ranking.phase_radius_km


@pytest.mark.parametrize(
    "toml",
    [
        "[ranking]\nphase_radius_km = 0\n",
        "[ranking]\nmax_track_offset_deg = 120\n",
        "[ranking]\nmin_vertical_rate_fpm = 0\n",
        "[ranking]\narrival_max_altitude_ft = -1\n",
        "[ranking]\nweights = 5\n",
        "[ranking.weights]\nhelicopter = 500\n",
        "[ranking.weights]\nno_identity = -101\n",
        "[ranking.weights]\nfeatured_before = -5\n",
        "[ranking.weights]\nhelicoptr = 5\n",  # typo
        '[ranking.weights]\narrival = "high"\n',
    ],
)
def test_invalid_ranking_configs_rejected(tmp_path, toml):
    path = tmp_path / "config.toml"
    path.write_text(toml)
    with pytest.raises(ConfigError):
        load_config(path)


def test_airport_weather_and_routes_defaults():
    cfg = Config()
    assert cfg.airport.icao == "LSZH"
    assert cfg.airport.runways_in_use is True
    assert cfg.weather.enabled and cfg.weather.station == ""
    assert cfg.weather.interval_s == 600.0 and cfg.weather.max_age_s == 5400.0
    assert cfg.routes.enabled and cfg.routes.cache_dir == "cache/routes"
    assert not Path(cfg.routes.cache_dir).is_absolute()  # relative to the working directory


def test_weather_station_defaults_to_the_airport(tmp_path):
    assert Config().weather_station == "LSZH"
    path = tmp_path / "config.toml"
    path.write_text('[airport]\nicao = "lsgg"\n')
    assert load_config(path).weather_station == "LSGG"
    path.write_text('[airport]\nicao = "LSGG"\n\n[weather]\nstation = " lszh "\n')
    assert load_config(path).weather_station == "LSZH"


def test_weather_and_routes_can_be_turned_off(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        "[airport]\nrunways_in_use = false\n\n[weather]\nenabled = false\n\n"
        "[routes]\nenabled = false\n"
    )
    cfg = load_config(path)
    assert not cfg.airport.runways_in_use and not cfg.weather.enabled and not cfg.routes.enabled


@pytest.mark.parametrize(
    "toml",
    [
        '[airport]\nicao = "ZRH"\n',  # the IATA code
        '[airport]\nicao = ""\n',
        '[airport]\nicao = "LS ZH"\n',
        "[airport]\nruntways_in_use = true\n",  # typo
        '[airport]\nrunways_in_use = "yes"\n',
        '[weather]\nstation = "Zurich"\n',
        "[weather]\ninterval_s = 30\n",
        "[weather]\nmax_age_s = 0\n",
        "[weather]\nenabled = 1\n",
        '[weather]\nurl = "https://example.com"\n',
        '[routes]\ncache_dir = ""\n',
        '[routes]\ncache_dir = " "\n',
        "[routes]\ncache_dir = 5\n",
        "[routes]\nttl_s = 60\n",
    ],
)
def test_invalid_airport_weather_and_routes_configs_rejected(tmp_path, toml):
    path = tmp_path / "config.toml"
    path.write_text(toml)
    with pytest.raises(ConfigError):
        load_config(path)


def test_invalid_icao_code_is_named(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[airport]\nicao = "ZRH"\n')
    with pytest.raises(ConfigError, match=r"airport\.icao must be a four-character ICAO code"):
        load_config(path)


def test_new_defaults_keep_todays_screen():
    cfg = Config()
    assert (cfg.display.title, cfg.display.language) == ("", "en")
    assert (cfg.radar.overhead_km, cfg.radar.overhead_ceiling_m) == (2.5, 3000.0)
    assert (cfg.ranking.rotate, cfg.ranking.rotate_every_s) == (False, 120.0)
    assert cfg.personal == PersonalConfig() and cfg.days == DaysConfig()
    assert cfg.manual == ManualConfig() and cfg.manual.contact == ""
    assert cfg.welcome is None


PERSONAL = """
[personal]
name = "Alex"
[days]
calendars = ["swiss", "seasons"]
[[days.personal]]
date = "05-17"
text = "Happy birthday, {name}"
icon = "cake"
[[days.personal]]
date = "2026-12-24"
text = "Welcome home"
[[days.countdowns]]
start = "2026-12-01"
target = "2026-12-31"
text = "{days} days to the party"
text_one = "One day to the party"
[welcome]
passenger = "{name}"
destination = "WINTERTHUR"
message = "Enjoy watching the planes"
signed = "SAM"
"""


def test_personal_days_countdowns_and_welcome_load(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(PERSONAL)
    cfg = load_config(path)
    assert cfg.days.calendars == ("swiss", "seasons")
    assert cfg.days.personal == (
        PersonalDay("05-17", "Happy birthday, {name}", "cake"),
        PersonalDay("2026-12-24", "Welcome home", "star"),
    )
    assert cfg.days.countdowns == (
        Countdown("2026-12-01", "2026-12-31", "{days} days to the party", "One day to the party"),
    )
    assert cfg.welcome == WelcomeConfig(
        passenger="{name}",
        destination="WINTERTHUR",
        message="Enjoy watching the planes",
        signed="SAM",
    )


def test_welcome_flight_and_seat_load_and_default_to_empty(tmp_path):
    assert (WelcomeConfig().flight, WelcomeConfig().seat) == ("", "")
    path = tmp_path / "config.toml"
    path.write_text('[welcome]\npassenger = "ALEX"\nflight = "ZA 101"\nseat = "12A"\n')
    assert load_config(path).welcome == WelcomeConfig(passenger="ALEX", flight="ZA 101", seat="12A")


def test_manual_contact_loads(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[manual]\ncontact = "Ask Sam"\n')
    assert load_config(path).manual == ManualConfig(contact="Ask Sam")


def test_unquoted_toml_dates_are_accepted(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[[days.countdowns]]\nstart = 2026-12-01\ntarget = 2026-12-31\ntext = "{days} TO GO"\n'
    )
    assert load_config(path).days.countdowns[0].start == "2026-12-01"


def test_rotation_interval_is_only_checked_when_rotating(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[ranking]\nrotate_every_s = 90\n")
    assert load_config(path).ranking.rotate_every_s == 90.0


@pytest.mark.parametrize(
    ("toml", "key"),
    [
        ('[display]\nlanguage = "fr"\n', "display.language"),
        ('[display]\ntitle = "' + "W" * 40 + '"\n', "display.title"),
        ('[location]\nname = "' + "W" * 30 + '"\n', "location.name"),
        ("[radar]\noverhead_km = -1\n", "radar.overhead_km"),
        ("[radar]\noverhead_ceiling_m = 0\n", "radar.overhead_ceiling_m"),
        ("[ranking]\nrotate = true\nrotate_every_s = 90\n", "ranking.rotate_every_s"),
        ('[days]\ncalendars = ["mars"]\n', "days.calendars"),
        ('[days]\ncalendars = ["swiss", "swiss"]\n', "days.calendars"),
        ('[days]\nsechselaeuten = ["2027-13-01"]\n', "days.sechselaeuten"),
        ('[[days.personal]]\ndate = "13-05"\ntext = "X"\n', "days.personal[1].date"),
        ('[[days.personal]]\ntext = "X"\n', "days.personal[1].date"),
        ('[[days.personal]]\ndate = "05-17"\ntext = ""\n', "days.personal[1].text"),
        (
            '[[days.personal]]\ndate = "05-17"\ntext = "HI {name}"\n',
            "days.personal[1].text",
        ),  # personal.name unset
        (
            '[personal]\nname = "Alex"\n[[days.personal]]\ndate = "05-17"\ntext = "HI {nmae}"\n',
            "days.personal[1].text",
        ),
        (
            '[[days.personal]]\ndate = "05-17"\ntext = "HI"\nicon = "unicorn"\n',
            "days.personal[1].icon",
        ),
        (
            '[[days.personal]]\ndate = "05-17"\ntext = "' + "W" * 30 + '"\n',
            "days.personal[1].text",
        ),
        ('[[days.personal]]\ndate = "05-17"\ntext = "HI"\nwhen = "x"\n', "days.personal[1].when"),
        (
            '[[days.personal]]\ndate = "05-17"\ntext = "{years}. JUBILAEUM"\n',
            "days.personal[1].text",
        ),
        (
            '[[days.personal]]\ndate = "2027-05-17"\ntext = "HI"\nsince = 2010\n',
            "days.personal[1].since",
        ),
        (
            '[[days.personal]]\ndate = "2027-05-17"\ntext = "{years}"\nsince = 2010\n',
            "days.personal[1].since",
        ),
        ('[[days.personal]]\ndate = "05-17"\ntext = "HI"\nsince = 0\n', "days.personal[1].since"),
        (
            '[[days.personal]]\ndate = "05-17"\ntext = "{years}. HI"\nsince = 2010.5\n',
            "days.personal[1].since",
        ),
        (
            '[[days.personal]]\ndate = "05-17"\ntext = "{years}. ' + "W" * 28 + '"\nsince = 2010\n',
            "days.personal[1].text",
        ),  # too wide, even with the widest number
        (
            '[[days.countdowns]]\nstart = "2027-06-12"\ntarget = "2026-12-24"\n'
            'text = "{days} TO GO"\n',
            "days.countdowns[1]",
        ),
        (
            '[[days.countdowns]]\nstart = "2026-12-24"\ntarget = "2027-06-12"\ntext = "SOON"\n',
            "days.countdowns[1].text",
        ),
        (  # a yearly target needs days_before ...
            '[[days.countdowns]]\ntarget = "07-14"\ntext = "{days} TO GO"\n',
            "days.countdowns[1].days_before",
        ),
        (  # ... in 1..60 ...
            '[[days.countdowns]]\ntarget = "07-14"\ndays_before = 61\ntext = "{days} TO GO"\n',
            "days.countdowns[1].days_before",
        ),
        (
            '[[days.countdowns]]\ntarget = "07-14"\ndays_before = 0\ntext = "{days} TO GO"\n',
            "days.countdowns[1].days_before",
        ),
        (
            '[[days.countdowns]]\ntarget = "07-14"\ndays_before = 5.5\ntext = "{days} TO GO"\n',
            "days.countdowns[1].days_before",
        ),
        (  # ... and no start
            '[[days.countdowns]]\nstart = "2027-07-01"\ntarget = "07-14"\ndays_before = 5\n'
            'text = "{days} TO GO"\n',
            "days.countdowns[1].start",
        ),
        (  # a full-date target forbids days_before
            '[[days.countdowns]]\nstart = "2027-07-01"\ntarget = "2027-07-14"\ndays_before = 5\n'
            'text = "{days} TO GO"\n',
            "days.countdowns[1].days_before",
        ),
        (
            '[[days.countdowns]]\ntarget = "2027-07-14"\ntext = "{days} TO GO"\n',
            "days.countdowns[1].start",
        ),
        (
            '[[days.countdowns]]\ntarget = "07-14"\ndays_before = 5\ntext = "SOON"\n',
            "days.countdowns[1].text",
        ),
        (
            '[[days.countdowns]]\ntarget = "13-14"\ndays_before = 5\ntext = "{days}"\n',
            "days.countdowns[1].target",
        ),
        (
            '[[days.countdowns]]\ntarget = "07-14"\ndays_before = 60\n'
            'text = "NOCH {days} TAGE BIS ZU DEN GROSSEN FERIEN"\n',
            "days.countdowns[1].text",
        ),  # too wide
        ('[welcome]\nmessage = "Hi"\n', "welcome.passenger"),
        ('[welcome]\npassenger = "ALEX"\nduration_s = 5\n', "welcome.duration_s"),
        ('[welcome]\npassenger = "{name}"\n', "welcome.passenger"),  # personal.name unset
        ('[welcome]\npassenger = "ALEX"\nflight = "{name}"\n', "welcome.flight"),
        ('[welcome]\npassenger = "ALEX"\nflight = "ZA {nr}"\n', "welcome.flight"),
        ('[welcome]\npassenger = "ALEX"\nseat = 12\n', "welcome.seat"),  # not a string
        ('[welcome]\npassenger = "ALEX"\nseat = "WWWWW"\n', "welcome.seat"),  # too wide
    ],
)
def test_invalid_personal_settings_name_the_key(tmp_path, toml, key):
    path = tmp_path / "config.toml"
    path.write_text(toml)
    with pytest.raises(ConfigError, match=re.escape(key)):
        load_config(path)


def test_example_config_shows_every_new_setting():
    text = (ROOT / "config.example.toml").read_text()
    for snippet in (
        "title =",
        "language =",
        "overhead_km =",
        "overhead_ceiling_m =",
        "rotate =",
        "rotate_every_s =",
        "[personal]",
        "[days]",
        "# [[days.personal]]",
        "# [[days.countdowns]]",
        "# [welcome]",
        "[manual]",
    ):
        assert snippet in text, snippet


@pytest.mark.parametrize(
    ("toml", "key"),
    [
        ('[days.texts]\nchristmas_dya = "X"\n', "days.texts.christmas_dya: unknown special day"),
        ('[days.texts]\nchristmas_day = ""\n', "days.texts.christmas_day"),
        (
            '[days.texts]\nchristmas_day = { text = "X", icon = "unicorn" }\n',
            "days.texts.christmas_day.icon",
        ),
        ('[days.texts]\nchristmas_day = "X {name}"\n', "days.texts.christmas_day"),  # no name
        ('[days.texts]\nchristmas_day = "' + "W" * 30 + '"\n', "days.texts.christmas_day"),
        ("[days.texts]\nchristmas_day = 5\n", "days.texts.christmas_day"),
        (
            '[days.texts]\nchristmas_day = { text = "X", colour = "red" }\n',
            "days.texts.christmas_day.colour",
        ),
        (
            '[[days.personal]]\ndate = "2030-09-12"\ntext = "X"\nfrom_year = 2030\n',
            "days.personal[1]",
        ),
        (
            '[[days.personal]]\ndate = "2030-09-12"\ntext = "X"\nuntil_year = 2031\n',
            "days.personal[1]",
        ),
        (
            '[[days.personal]]\ndate = "09-12"\ntext = "X"\nfrom_year = 2031\nuntil_year = 2030\n',
            "days.personal[1]",
        ),
        ('[[days.personal]]\ndate = "09-12"\ntext = "X"\nfrom_year = "soon"\n', "from_year"),
        ('[[days.personal]]\ndate = "09-12"\ntext = "X"\nfrom_year = 2030.5\n', "from_year"),
    ],
)
def test_invalid_day_texts_and_year_ranges_name_the_key(tmp_path, toml, key):
    path = tmp_path / "config.toml"
    path.write_text(toml)
    with pytest.raises(ConfigError, match=re.escape(key)):
        load_config(path)


def test_day_texts_and_year_ranges_load(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[personal]\nname = "Alex"\n[days.texts]\nchristmas_day = "MERRY CHRISTMAS, {name}"\n'
        'easter_sunday = { text = "Happy Easter", icon = "egg" }\n'
        '[[days.personal]]\ndate = "09-12"\ntext = "X"\nfrom_year = 2030\nuntil_year = 2040\n'
    )
    days = load_config(path).days
    assert days.texts == {
        "christmas_day": DayText("MERRY CHRISTMAS, {name}"),
        "easter_sunday": DayText("Happy Easter", "egg"),
    }
    assert (days.personal[0].from_year, days.personal[0].until_year) == (2030, 2040)


def test_example_config_mentions_texts_and_year_range():
    text = (ROOT / "config.example.toml").read_text()
    assert "# [days.texts]" in text and "# from_year" in text


def test_docs_list_every_special_day_id():
    text = (ROOT / "docs" / "configuration.md").read_text()
    for special_id in config.SPECIAL_DAY_IDS:
        assert f"`{special_id}`" in text, special_id


def test_yearly_countdown_loads(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[[days.countdowns]]\ntarget = "07-14"\ndays_before = 20\n'
        'text = "NOCH {days} TAGE BIS ZU DEN FERIEN"\ntext_one = "MORGEN GEHT ES LOS"\n'
    )
    (countdown,) = load_config(path).days.countdowns
    assert (countdown.start, countdown.target, countdown.days_before) == ("", "07-14", 20)


def test_since_loads(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[[days.personal]]\ndate = "05-17"\ntext = "{years}. FIRMENJUBILÄUM"\nsince = 2010\n'
    )
    assert load_config(path).days.personal[0].since == 2010


def test_manual_upcoming_defaults_true_and_must_be_a_bool(tmp_path):
    assert Config().manual.upcoming is True
    path = tmp_path / "config.toml"
    path.write_text("[manual]\nupcoming = false\n")
    assert load_config(path).manual.upcoming is False
    path.write_text('[manual]\nupcoming = "no"\n')
    with pytest.raises(ConfigError, match="upcoming"):
        load_config(path)


@pytest.mark.parametrize(
    "toml",
    [
        '[display]\nbackend = "waveshare"\nrotation = 90\n',
        '[display]\nbackend = "waveshare"\nrotation = 270\n',
        '[display]\nbackend = "waveshare"\nwidth = 300\nheight = 400\n',
        "[display]\nfull_refresh_every = 0\n",
        '[display]\nfull_refresh_every = "20"\n',
    ],
)
def test_panel_settings_that_cannot_work_are_rejected(tmp_path, toml):
    path = tmp_path / "config.toml"
    path.write_text(toml)
    with pytest.raises(ConfigError, match="display\\."):
        load_config(path)


def test_full_refresh_every_defaults_to_20_and_quarter_turns_stay_fine_for_the_mock(tmp_path):
    assert load_config(None).display.full_refresh_every == 20
    path = tmp_path / "config.toml"
    path.write_text("[display]\nrotation = 90\nfull_refresh_every = 1\n")
    assert load_config(path).display.rotation == 90


def test_sleep_between_updates_defaults_on_and_must_be_a_bool(tmp_path):
    assert load_config(None).display.sleep_between_updates is True
    path = tmp_path / "config.toml"
    path.write_text("[display]\nsleep_between_updates = false\n")
    assert load_config(path).display.sleep_between_updates is False
    path.write_text('[display]\nsleep_between_updates = "no"\n')
    with pytest.raises(ConfigError):
        load_config(path)


# --- radar.places ------------------------------------------------------------------------


def _places_config(tmp_path, body: str):
    path = tmp_path / "config.toml"
    path.write_text(body)
    return load_config(path)


def test_places_default_to_none():
    assert Config().radar.places == ()


def test_places_load_from_array_of_tables(tmp_path):
    cfg = _places_config(
        tmp_path,
        '[[radar.places]]\nname = "Winterthur"\nlatitude = 47.4997\nlongitude = 8.7241\n'
        '[[radar.places]]\nname = "Baden"\nlatitude = 47.4731\nlongitude = 8.3063\n',
    )
    assert [p.name for p in cfg.radar.places] == ["Winterthur", "Baden"]
    assert cfg.radar.places[0].latitude == pytest.approx(47.4997)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('name = ""\nlatitude = 47.4\nlongitude = 8.7', r"radar\.places\[2\]\.name: missing"),
        ('name = "  "\nlatitude = 47.4\nlongitude = 8.7', r"radar\.places\[2\]\.name: missing"),
        (
            'name = "ABCDEFGHIJKLMNOPQ"\nlatitude = 47.4\nlongitude = 8.7',
            r"radar\.places\[2\]\.name: at most 16",
        ),
        ('name = "FAR"\nlatitude = 95\nlongitude = 8.7', r"radar\.places\[2\].*out of range"),
        ('name = "BERN"\nlatitude = 46.95\nlongitude = 7.44', r"places\[2\] \(BERN\).*outside"),
    ],
)
def test_bad_place_is_named(tmp_path, body, message):
    ok = 'name = "BADEN"\nlatitude = 47.4731\nlongitude = 8.3063\n'
    with pytest.raises(ConfigError, match=message):
        _places_config(tmp_path, f"[[radar.places]]\n{ok}[[radar.places]]\n{body}\n")


def test_at_most_eight_places(tmp_path):
    one = '[[radar.places]]\nname = "BADEN"\nlatitude = 47.4731\nlongitude = 8.3063\n'
    assert len(_places_config(tmp_path, one * 8).radar.places) == 8
    with pytest.raises(ConfigError, match="at most 8 places"):
        _places_config(tmp_path, one * 9)
