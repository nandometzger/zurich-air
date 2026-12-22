import hashlib
import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image

from zurich_air import cli
from zurich_air.cli import configure_logging, main, snapshot_scene
from zurich_air.config import Config
from zurich_air.data import synthetic
from zurich_air.data.metar import Weather
from zurich_air.data.provider import ProviderError
from zurich_air.data.readsb import parse_snapshot
from zurich_air.data.routes import Route


def test_preview_writes_native_and_scaled_png(tmp_path):
    assert main(["preview", "--scene", "quiet", "--out", str(tmp_path), "--scale", "2"]) == 0
    with Image.open(tmp_path / "quiet.png") as native:
        assert native.size == (400, 300)
    with Image.open(tmp_path / "quiet@2x.png") as scaled:
        assert scaled.size == (800, 600)


def test_preview_all_scenes(tmp_path):
    assert main(["preview", "--out", str(tmp_path)]) == 0
    assert len(list(tmp_path.glob("*.png"))) == 6


def test_no_command_prints_help(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "preview" in out and "once" in out and "run" in out and "explain" in out


FIXTURE = Path(__file__).parent / "fixtures" / "readsb_small.json"


def test_preview_snapshot_renders_saved_response(tmp_path):
    assert main(["preview", "--snapshot", str(FIXTURE), "--out", str(tmp_path)]) == 0
    with Image.open(tmp_path / "readsb_small.png") as image:
        assert image.size == (400, 300)


def test_preview_snapshot_sequence_builds_trails(tmp_path):
    later = json.loads(FIXTURE.read_text())
    later["now"] += 60_000
    for entry in later["ac"]:
        entry["lat"] += 0.02
    second = tmp_path / "later.json"
    second.write_text(json.dumps(later))
    single = snapshot_scene([second], Config())
    sequence = snapshot_scene([FIXTURE, second], Config())
    assert single.trails == {}
    assert set(sequence.trails) == {"4b0001", "4b0002", "~2b0004", "4b0005"}
    assert main(["preview", "--snapshot", str(FIXTURE), str(second), "--out", str(tmp_path)]) == 0
    assert (tmp_path / "later.png").exists()


def test_preview_snapshot_source_label(tmp_path):
    assert snapshot_scene([FIXTURE], Config()).source_label == "SNAPSHOT"
    assert snapshot_scene([FIXTURE], Config(), "adsb.fi").source_label == "ADSB.FI"
    args = ["preview", "--snapshot", str(FIXTURE), "--out", str(tmp_path)]
    assert main([*args, "--source-label", "adsb.fi"]) == 0
    with Image.open(tmp_path / "readsb_small.png") as labelled:
        labelled = labelled.copy()
    assert main(args) == 0
    with Image.open(tmp_path / "readsb_small.png") as default:
        assert labelled.tobytes() != default.tobytes()


def test_source_label_needs_a_snapshot(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["preview", "--scene", "quiet", "--source-label", "X", "--out", str(tmp_path)])
    assert exc.value.code == 2


@pytest.mark.parametrize("content", ["{not json", '{"msg": "error"}', "[]"])
def test_preview_snapshot_rejects_bad_files(tmp_path, content):
    bad = tmp_path / "bad.json"
    bad.write_text(content)
    with pytest.raises(SystemExit) as exc:
        main(["preview", "--snapshot", str(bad), "--out", str(tmp_path)])
    assert exc.value.code == 2


class FakeSource:
    label = "adsb.fi"
    last_body = FIXTURE.read_bytes()


class FakeProvider:
    def __init__(self, fail=False):
        self.fail = fail
        self.last_source = None

    def fetch(self, lat, lon, radius_km):
        if self.fail:
            raise ProviderError("adsb.fi: timed out")
        self.last_source = FakeSource()
        return parse_snapshot(
            json.loads(FakeSource.last_body), source="adsb.fi", fetched_at=datetime.now(UTC)
        )


@pytest.fixture(autouse=True)
def no_extras(monkeypatch):
    """once, run and explain without METAR or route sources (and so no route cache)."""
    monkeypatch.setattr(cli.Extras, "from_config", classmethod(lambda cls, config: cls(config)))
    monkeypatch.setattr(cli, "build_metar", lambda config: None)
    monkeypatch.setattr(cli, "build_route_table", lambda config, fetch=True: None)


def test_once_shows_a_frame_and_saves_the_response(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "build_provider", lambda config: FakeProvider())
    saved = tmp_path / "raw" / "snap.json"
    assert main(["once", "--out", str(tmp_path / "out"), "--save-json", str(saved)]) == 0
    assert (tmp_path / "out" / "latest.png").exists()
    assert saved.read_bytes() == FIXTURE.read_bytes()


def test_mock_display_keeps_frames_only_when_asked(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "build_provider", lambda config: FakeProvider())
    assert main(["once", "--out", str(tmp_path / "plain")]) == 0
    assert [p.name for p in (tmp_path / "plain").iterdir()] == ["latest.png"]
    assert main(["once", "--out", str(tmp_path / "dev"), "--keep-frames"]) == 0
    assert sorted(p.name for p in (tmp_path / "dev").iterdir()) == ["frame-0001.png", "latest.png"]


def test_run_exits_with_the_loop_status(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "build_provider", lambda config: FakeProvider())
    monkeypatch.setattr(cli.App, "run", lambda self: 1)  # e.g. the display kept failing
    assert main(["run", "--out", str(tmp_path)]) == 1


def test_once_fails_when_no_source_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "build_provider", lambda config: FakeProvider(fail=True))
    saved = tmp_path / "snap.json"
    assert main(["once", "--out", str(tmp_path), "--save-json", str(saved)]) == 1
    assert not saved.exists()


def test_waveshare_backend_without_the_libraries_stops_with_a_hint(tmp_path, monkeypatch, capsys):
    import zurich_air.display as display

    def no_spidev():
        raise ModuleNotFoundError("No module named 'spidev'")

    monkeypatch.setattr(cli, "build_provider", lambda config: FakeProvider())
    monkeypatch.setattr(display, "SpiGpioBus", no_spidev)
    monkeypatch.setattr(display.panel_lock, "default_lock_path", lambda: tmp_path / "panel.lock")
    config = tmp_path / "config.toml"
    config.write_text('[display]\nbackend = "waveshare"\n')
    assert main(["once", "--config", str(config)]) == 2
    err = capsys.readouterr().err
    assert "cannot open the panel" in err and "zurich-air doctor" in err
    assert main(["run", "--config", str(config)]) == 2


@pytest.mark.parametrize(
    ("args", "level"),
    [
        ([], "INFO"),
        (["--log-level", "debug"], "DEBUG"),  # before the command
        (["preview", "--log-level", "warning"], "WARNING"),  # or after it
        (["--log-level", "debug", "preview", "--log-level", "error"], "ERROR"),
    ],
)
def test_log_level_option(tmp_path, monkeypatch, args, level):
    calls = []
    monkeypatch.setattr(cli.logging, "basicConfig", lambda **kwargs: calls.append(kwargs))
    if "preview" not in args:
        args = [*args, "preview"]
    assert main([*args, "--scene", "empty", "--out", str(tmp_path)]) == 0
    assert calls[0]["level"] == level


@pytest.mark.parametrize("args", [["--log-level", "loud", "preview"], ["run", "--log-level", "x"]])
def test_log_level_rejects_unknown_levels(args):
    with pytest.raises(SystemExit):
        main(args)


def test_logs_without_time_under_journald(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.logging, "basicConfig", lambda **kwargs: None)
    record = logging.LogRecord("zurich_air.app", logging.WARNING, __file__, 1, "hi", None, None)
    with (tmp_path / "stderr").open("w") as stderr:
        monkeypatch.setattr(sys, "stderr", stderr)
        stat = os.fstat(stderr.fileno())
        journal = {"JOURNAL_STREAM": f"{stat.st_dev}:{stat.st_ino}"}
        assert configure_logging("info", journal).format(record) == "<4>WARNING zurich_air.app: hi"
        console = configure_logging("info", {}).format(record)
    assert console.endswith(" WARNING zurich_air.app: hi")
    assert console[:4].isdigit()  # starts with the date and time


def test_explain_snapshot_prints_ranked_table(capsys):
    assert main(["explain", "--snapshot", str(FIXTURE)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "aircraft on the radar" in lines[0]
    header = next(line for line in lines if "REASONS" in line)
    assert all(column in header for column in ("FLIGHT", "TYPE", "ALT", "ZRH", "PHASE", "SCORE"))
    first = lines[lines.index(header) + 1]
    assert first.split()[:3] == ["1", "SWR001", "BCS3"]
    assert "ARR" in first and "arrival ZRH" in first
    assert not any("SWR003" in line for line in lines)  # on the ground


def test_explain_withholds_private_aircraft(tmp_path, capsys):
    payload = json.loads(FIXTURE.read_text())
    payload["ac"][0]["dbFlags"] = 8  # LADD
    path = tmp_path / "private.json"
    path.write_text(json.dumps(payload))
    assert main(["explain", "--snapshot", str(path)]) == 0
    out = capsys.readouterr().out
    assert "1 withheld for privacy" in out
    assert "SWR001" not in out


def test_explain_snapshot_sequence_carries_the_flight_list(tmp_path, capsys):
    later = json.loads(FIXTURE.read_text())
    later["now"] += 60_000
    second = tmp_path / "later.json"
    second.write_text(json.dumps(later))
    assert main(["explain", "--snapshot", str(FIXTURE), str(second)]) == 0
    assert "featured before +15" in capsys.readouterr().out


def test_explain_snapshot_sequence_carries_the_rotation(tmp_path, capsys):
    config = tmp_path / "config.toml"
    config.write_text("[ranking]\nrotate = true\n[aircraft]\nfeatured = 2\n")
    later = json.loads(FIXTURE.read_text())
    later["now"] += 120_000  # the next rotation window
    second = tmp_path / "later.json"
    second.write_text(json.dumps(later))
    for snapshots, rotating in (([FIXTURE], "SWR001"), ([FIXTURE, second], "EZS002")):
        assert main(["explain", "--config", str(config), "--snapshot", *map(str, snapshots)]) == 0
        rows = [line.split()[:3] for line in capsys.readouterr().out.splitlines()]
        assert rows[rows.index(["#", "ROW", "FLIGHT"]) + 1 :][:2] == [
            ["1", "pin:helicopter", "HB-ZZZ"],
            ["2", "rotating", rotating],
        ]


def test_explain_marks_the_end_of_the_flight_list(tmp_path, capsys):
    config = tmp_path / "config.toml"
    config.write_text("[aircraft]\nfeatured = 1\n")
    assert main(["explain", "--config", str(config), "--snapshot", str(FIXTURE)]) == 0
    lines = capsys.readouterr().out.splitlines()
    marker = next(i for i, line in enumerate(lines) if "not featured" in line)
    assert lines[marker - 1].split()[0] == "1"
    assert lines[marker + 1].split()[0] == "2"


def test_explain_fetches_live_traffic_once(monkeypatch, capsys):
    provider = FakeProvider()
    monkeypatch.setattr(cli, "build_provider", lambda config: provider)
    assert main(["explain"]) == 0
    out = capsys.readouterr().out
    assert "adsb.fi" in out and "SWR001" in out


def test_explain_fails_when_no_source_answers(monkeypatch, capsys):
    monkeypatch.setattr(cli, "build_provider", lambda config: FakeProvider(fail=True))
    assert main(["explain"]) == 1
    assert "timed out" in capsys.readouterr().err


def test_explain_rejects_bad_snapshot(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(SystemExit) as exc:
        main(["explain", "--snapshot", str(bad)])
    assert exc.value.code == 2


class NoNetwork:
    def fetch(self, lat, lon, radius_km):
        raise AssertionError("explain --scene must not fetch live traffic")


def test_explain_scene_ranks_synthetic_traffic_offline(monkeypatch, capsys):
    monkeypatch.setattr(cli, "build_provider", lambda config: NoNetwork())
    assert main(["explain", "--scene", "typical"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("2026-12-24 15:42:00 · synthetic data · 17 aircraft")
    header = next(line for line in lines if "REASONS" in line)
    first = lines[lines.index(header) + 1]
    assert first.split()[:3] == ["1", "UAE87", "A388"]
    assert sum("not featured" in line for line in lines) == 1


def test_explain_shows_pinned_and_rotating_rows(tmp_path, capsys):
    path = tmp_path / "config.toml"
    path.write_text("[ranking]\nrotate = true\n")
    assert main(["explain", "--scene", "typical", "--config", str(path)]) == 0
    out = capsys.readouterr().out
    line = {row.split()[2]: row for row in out.splitlines() if row[:3].strip().isdigit()}
    assert "pin:notable" in line["UAE87"] and "pin:helicopter" in line["SAZ3"]
    assert "rotating" in line["SWR8"] and "ROW" in out


def test_explain_every_scene(monkeypatch, capsys):
    monkeypatch.setattr(cli, "build_provider", lambda config: NoNetwork())
    assert main(["explain", "--scene", "all"]) == 0
    out = capsys.readouterr().out
    headings = [line for line in out.splitlines() if line.startswith("== ")]
    assert headings == [f"== {name} ==" for name in synthetic.SCENE_NAMES]
    assert out.count("· synthetic data ·") == len(synthetic.SCENE_NAMES)
    assert "(no candidates)" in out  # the empty scene


def test_explain_scene_and_snapshot_exclude_each_other(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["explain", "--scene", "typical", "--snapshot", str(FIXTURE)])
    assert exc.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


def test_explain_rejects_unknown_scene():
    with pytest.raises(SystemExit) as exc:
        main(["explain", "--scene", "rush-hour"])
    assert exc.value.code == 2


def table_lines(out: str) -> dict[str, str]:
    """The rows of an explain table by flight, with any line under a row appended."""
    rows: dict[str, str] = {}
    last = None
    for line in out.splitlines():
        words = line.split()
        if len(words) > 2 and words[0].isdigit():
            last = words[1]
            rows[last] = line
        elif last and line.startswith(" " * 15) and "route" in line:
            rows[last] += "\n" + line
    return rows


def test_explain_scene_shows_runways_weather_and_routes(capsys):
    assert main(["explain", "--scene", "typical"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[1] == "runways in use at LSZH: LDG 14 · DEP 28"
    assert lines[2] == "weather at LSZH, observed 15:20: 270° 8 KT G18 · 4 °C · QNH 1018"
    header = next(line for line in lines if "REASONS" in line)
    assert "  ROUTE  " in header
    rows = table_lines(out)
    assert "ARR    DXB →" in rows["UAE87"]
    assert "DEP    → JFK" in rows["SWR8"]
    assert "LHR → IST" in rows["THY7HJ"]  # verified, though not in the list
    assert "  -  " in rows["SAZ3"] and "\n" not in rows["SAZ3"]  # no schedule: no note
    assert rows["BAW8KN"].endswith(
        "route LSZH-EGLL not shown: LSZH on the route but no arrival or departure observed"
    )
    assert "route EGSS-LIRA not shown: EGSS-LIRA: track 71 deg off LIRA" in rows["RYR4TR"]


def test_explain_degraded_scene_has_no_airport_lines_or_routes(capsys):
    assert main(["explain", "--scene", "degraded"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1] == ""  # straight to the table
    assert not any("→" in line for line in lines)


class FakeTable:
    def __init__(self) -> None:
        self.looked_up = []

    def lookup(self, callsign):
        self.looked_up.append(callsign)
        return (
            Route("SWR1", ("LSGG", "LSZH")) if callsign and callsign.strip() == "SWR001" else None
        )


def test_explain_snapshot_uses_cached_routes_only(monkeypatch, capsys):
    table, fetching = FakeTable(), []

    def build(config, fetch=True):
        fetching.append(fetch)
        return table

    monkeypatch.setattr(cli, "build_route_table", build)
    monkeypatch.setattr(cli, "build_metar", lambda config: pytest.fail("no METAR for old data"))
    assert main(["explain", "--snapshot", str(FIXTURE)]) == 0
    out = capsys.readouterr().out
    assert fetching == [False]
    assert "ARR    GVA →" in table_lines(out)["SWR001"]
    assert "runways in use at LSZH: " in out and "weather at" not in out


def test_explain_live_fetches_the_weather(monkeypatch, capsys):
    observed = datetime(2026, 12, 24, 14, 20, tzinfo=UTC)
    weather = Weather("LSZH", observed, None, True, 3, None, -1, -4, 1025, "METAR LSZH ...")

    class Metar:
        def weather(self):
            return weather

    monkeypatch.setattr(cli, "build_provider", lambda config: FakeProvider())
    monkeypatch.setattr(cli, "build_metar", lambda config: Metar())
    assert main(["explain"]) == 0
    out = capsys.readouterr().out
    assert "weather at LSZH, observed 15:20: VRB 3 KT · \N{MINUS SIGN}1 °C · QNH 1025\n" in out
    assert "\n  METAR LSZH ...\n" in out


def test_preview_welcome_scene(tmp_path):
    assert main(["preview", "--scene", "welcome", "--out", str(tmp_path), "--scale", "2"]) == 0
    with Image.open(tmp_path / "welcome.png") as image:
        assert image.size == (400, 300)
        # without a [welcome] table: the sample card, pixel for pixel as before FLIGHT and SEAT
        digest = hashlib.sha256(image.convert("1").tobytes()).hexdigest()
    assert digest == "e07d46a09f9570adeed2679b583bdf86b4bf971d8d57e2a354ad22f7f475cc35"
    assert (tmp_path / "welcome@2x.png").exists()


def test_preview_welcome_scene_shows_flight_and_seat(tmp_path, recorded_text):
    config = tmp_path / "config.toml"
    config.write_text('[welcome]\npassenger = "ALEX"\nflight = "ZA 101"\nseat = "12A"\n')
    assert (
        main(["preview", "--scene", "welcome", "--config", str(config), "--out", str(tmp_path)])
        == 0
    )
    texts = [d.text for d in recorded_text if d.module == "welcome"]
    assert {"FLIGHT", "ZA 101", "SEAT", "12A"} <= set(texts)
    assert (tmp_path / "welcome.png").exists()


def test_preview_all_stays_the_traffic_scenes(tmp_path):
    assert main(["preview", "--out", str(tmp_path)]) == 0
    assert not (tmp_path / "welcome.png").exists()


def test_preview_date_moves_the_scene(tmp_path, recorded_text):
    config = tmp_path / "config.toml"
    config.write_text('[days]\ncalendars = ["swiss"]\n')
    args = ["preview", "--scene", "typical", "--config", str(config), "--out", str(tmp_path)]
    assert main([*args, "--date", "2027-08-01"]) == 0
    texts = [d.text for d in recorded_text]
    assert "HAPPY SWISS NATIONAL DAY" in texts
    assert "15:42" in texts  # the scene's time of day, whatever the date


def test_preview_date_is_checked(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["preview", "--scene", "typical", "--date", "next week", "--out", str(tmp_path)])
    assert exit_info.value.code == 2
    assert "--date" in capsys.readouterr().err


def test_preview_date_shows_an_overridden_text(tmp_path, recorded_text):
    config = tmp_path / "config.toml"
    config.write_text(
        '[personal]\nname = "Alex"\n[days]\ncalendars = ["swiss"]\n'
        '[days.texts]\nchristmas_day = "MERRY CHRISTMAS, {name}"\n'
        'easter_sunday = "Happy Easter, {name}"\n'
    )
    args = ["preview", "--scene", "typical", "--config", str(config), "--out", str(tmp_path)]
    assert main([*args, "--date", "2026-12-25"]) == 0
    assert "MERRY CHRISTMAS, ALEX" in [d.text for d in recorded_text]
    recorded_text.clear()
    assert main([*args, "--date", "2027-03-28"]) == 0
    assert "HAPPY EASTER, ALEX" in [d.text for d in recorded_text]
