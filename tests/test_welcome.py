"""The welcome card: a boarding pass with the configured fields, a message and a barcode."""

import dataclasses
import hashlib
import itertools
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from zurich_air.config import (
    Config,
    ConfigError,
    LocationConfig,
    PersonalConfig,
    WelcomeConfig,
    load_config,
)
from zurich_air.data import synthetic
from zurich_air.rendering import fit
from zurich_air.rendering.fonts import font, text_width
from zurich_air.rendering.layout import CALLSIGN
from zurich_air.rendering.welcome import (
    FROM_ROOM,
    SAMPLE,
    Card,
    barcode,
    card_date,
    render_welcome,
    welcome_fields,
    welcome_problems,
)

T = synthetic.TIMESTAMP
PLAIN = WelcomeConfig(passenger="ALEX", destination="WINTERTHUR", gate="A1",
                      message="Enjoy watching the planes", signed="SAM")  # fmt: skip


def card_texts(recorded_text, config, welcome, now) -> list[str]:
    render_welcome(config, welcome, now)
    return [d.text for d in recorded_text if d.module == "welcome"]


def test_card_is_a_deterministic_one_bit_frame():
    image = render_welcome(Config(), SAMPLE, T)
    assert image.mode == "1" and image.size == (400, 300)
    assert image.tobytes() == render_welcome(Config(), SAMPLE, T).tobytes()


# SHA-256 of the 1-bit frames as main drew them before FLIGHT and SEAT existed (e34666b):
# without them, the card stays the same pixel for pixel.
@pytest.mark.parametrize(
    ("welcome", "now", "digest"),
    [
        (PLAIN, T, "e07d46a09f9570adeed2679b583bdf86b4bf971d8d57e2a354ad22f7f475cc35"),
        (PLAIN, None, "8db21ad1476fb20b4beea158f5bd09e61c37c3cffb1a5f1e442d3d164d1b4fd0"),
        (
            WelcomeConfig(passenger="ALEX"),
            T,
            "d06a914558c92e9d9dcf164940eca7c03d99ff7f6e99c40b671a454e753448e4",
        ),
    ],
    ids=["sample", "no date", "minimal"],
)
def test_the_card_is_unchanged_pixel_for_pixel(welcome, now, digest):
    image = render_welcome(Config(), welcome, now)
    assert hashlib.sha256(image.tobytes()).hexdigest() == digest


def test_card_shows_the_boarding_pass_fields(recorded_text):
    texts = card_texts(recorded_text, Config(), SAMPLE, T)
    assert {"BOARDING PASS", "PASSENGER", "FROM", "TO", "DATE", "GATE", "ALEX", "ZRH",
            "WINTERTHUR", "A1", "24 DEC 2026", "SAM"} <= set(texts)  # fmt: skip
    assert "Enjoy watching the planes" in texts  # the message keeps its case


def test_without_a_known_date_it_is_left_out(recorded_text):
    texts = card_texts(recorded_text, Config(), SAMPLE, None)
    assert "DATE" not in texts and "24 DEC 2026" not in texts


def test_the_widest_texts_stay_on_their_side_of_the_perforation(recorded_text):
    widest = WelcomeConfig(passenger="W" * 21, origin="W" * 7, destination="W" * 11,
                           gate="W" * 4, message="Enjoy " * 21, signed="W" * 20)  # fmt: skip
    assert welcome_problems(Config(), widest) == []
    assert welcome_problems(Config(), dataclasses.replace(widest, passenger="W" * 22)) != []
    render_welcome(Config(), widest, T)
    card = Card.for_size(400, 300)
    for d in recorded_text:
        assert card.outline.left < d.left and d.right < card.outline.right, d
        assert d.right < card.perforation or d.left > card.perforation, d


def test_every_date_fits_its_column():
    start = datetime(2026, 1, 1, 12, tzinfo=ZoneInfo("UTC"))
    dates = {card_date(start + timedelta(days=i), "UTC") for i in range(4 * 366)}
    assert max(text_width(d, font(CALLSIGN, bold=True)) for d in dates) <= FROM_ROOM


def test_card_date_is_local_with_an_english_month():
    assert card_date(T, "Europe/Zurich") == "24 DEC 2026"
    late = datetime(2026, 12, 23, 23, 30, tzinfo=ZoneInfo("UTC"))
    assert card_date(late, "Europe/Zurich") == "24 DEC 2026"
    assert card_date(datetime(2027, 5, 7, 12, tzinfo=ZoneInfo("UTC")), "UTC") == "07 MAY 2027"


def test_fields_default_to_the_airport_and_place_and_fill_the_name():
    config = Config(personal=PersonalConfig("Alex"))
    fields = welcome_fields(config, WelcomeConfig(passenger="{name}"))
    assert (fields["passenger"], fields["origin"], fields["destination"]) == (
        "ALEX",
        "ZRH",
        "ZURICH",
    )
    fields = welcome_fields(config, WelcomeConfig(passenger="x", message="Hi {name}", signed="sam"))
    assert (fields["message"], fields["signed"], fields["gate"]) == ("Hi Alex", "SAM", "1")


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_from_and_to_fall_back_to_the_airport_and_place(blank):
    config = Config(location=LocationConfig(name="Winterthur"))
    fields = welcome_fields(
        config, WelcomeConfig(passenger="ALEX", origin=blank, destination=blank)
    )
    assert (fields["origin"], fields["destination"]) == ("ZRH", "WINTERTHUR")
    fields = welcome_fields(
        Config(), WelcomeConfig(passenger="ALEX", origin="home", destination=" ")
    )
    assert (fields["origin"], fields["destination"]) == ("HOME", "ZURICH")


def test_barcode_is_stable_and_personal():
    assert barcode("ALEX", 200) == barcode("ALEX", 200) != barcode("SAM", 200)
    assert all(x >= 0 and x + w <= 200 for x, w in barcode("ALEX", 200))


def test_barcode_bars_never_touch():
    bars = barcode("ALEX", 200)
    assert all(x + w < nx for (x, w), (nx, _) in itertools.pairwise(bars))
    assert bars[0][0] == 0 and bars[-1][0] + bars[-1][1] == 200  # guard bars at both ends


def test_message_wraps_into_three_lines():
    assert welcome_problems(Config(), dataclasses.replace(SAMPLE, message="Enjoy " * 6)) == []
    problems = welcome_problems(Config(), dataclasses.replace(SAMPLE, message="Enjoy " * 60))
    assert [key for key, _ in problems] == ["welcome.message"]


def test_a_word_wider_than_a_line_is_a_problem():
    problems = welcome_problems(Config(), dataclasses.replace(SAMPLE, message="W" * 40))
    assert [key for key, _ in problems] == ["welcome.message"]


def test_wrapped_message_is_drawn_line_by_line(recorded_text):
    texts = card_texts(recorded_text, Config(), dataclasses.replace(SAMPLE, message="Enjoy " * 12),
                       T)  # fmt: skip
    lines = [t for t in texts if t.startswith("Enjoy")]
    assert 2 <= len(lines) <= 3 and " ".join(lines) == " ".join(["Enjoy"] * 12)


def test_fit_checks_the_card_only_when_there_is_one():
    message = r"^welcome\.gate: 'W{40}' is 520 px wide; the card has room for 60 px$"
    with pytest.raises(ConfigError, match=message):
        Config(welcome=dataclasses.replace(SAMPLE, gate="W" * 40))
    assert fit.welcome_problems(Config(welcome=SAMPLE)) == fit.welcome_problems(Config()) == []


@pytest.mark.parametrize("gate", ["", "   "])
def test_blank_gate_is_a_config_error(tmp_path, gate):
    path = tmp_path / "config.toml"
    path.write_text(f'[welcome]\npassenger = "ALEX"\ngate = "{gate}"\n')
    with pytest.raises(ConfigError, match=r"^welcome\.gate must not be empty$"):
        load_config(path)


def test_too_long_passenger_is_a_config_error(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[welcome]\npassenger = "' + "W" * 40 + '"\n')
    with pytest.raises(ConfigError, match=r"^welcome\.passenger"):
        load_config(path)
