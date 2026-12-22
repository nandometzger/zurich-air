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
from zurich_air.rendering.fonts import cap_height, font, text_width
from zurich_air.rendering.layout import CALLSIGN, TINY
from zurich_air.rendering.welcome import (
    FROM_ROOM,
    MESSAGE_PITCH,
    NOTCH_RADIUS,
    PERFORATION_STEP,
    SAMPLE,
    VALUE_DROP,
    Card,
    barcode,
    card_date,
    message_lines,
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


def flown(**changes) -> WelcomeConfig:
    """The plain card with a flight and a seat (and *changes*)."""
    return dataclasses.replace(PLAIN, **{"flight": "ZA 101", "seat": "12A", **changes})


def has_ink(image) -> bool:
    return image.getextrema()[0] == 0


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
        (
            WelcomeConfig(passenger="ALEX", signed="SAM"),  # no message: no empty line
            T,
            "ee0b5a2e4363f16691dabf1cfc343cdbd638e21e12884b4c5b338f701f617cfd",
        ),
    ],
    ids=["sample", "no date", "minimal", "signed only"],
)
def test_the_card_is_unchanged_pixel_for_pixel(welcome, now, digest):
    image = render_welcome(Config(), welcome, now)
    assert hashlib.sha256(image.tobytes()).hexdigest() == digest


def test_the_sample_has_no_flight_or_seat():
    # zurich-air preview --scene welcome without a [welcome] table: the card as on main
    assert SAMPLE == PLAIN


def test_card_shows_the_boarding_pass_fields(recorded_text):
    texts = card_texts(recorded_text, Config(), SAMPLE, T)
    assert {"BOARDING PASS", "PASSENGER", "FROM", "TO", "DATE", "GATE", "ALEX", "ZRH",
            "WINTERTHUR", "A1", "24 DEC 2026", "SAM"} <= set(texts)  # fmt: skip
    assert "Enjoy watching the planes" in texts  # the message keeps its case
    assert "FLIGHT" not in texts and "SEAT" not in texts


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


def test_flight_and_seat_have_their_own_columns(recorded_text):
    render_welcome(Config(), flown(), T)
    drawn = {(d.text, d.x, d.baseline) for d in recorded_text}
    card = Card.for_size(400, 300)
    row = card.label_baseline
    assert {
        ("PASSENGER", card.main.left, row(0)),
        ("FLIGHT", card.to_column, row(0)),
        ("ZA 101", card.to_column, row(0) + VALUE_DROP),
        ("DATE", card.main.left, row(2)),
        ("GATE", card.to_column, row(2)),
        ("SEAT", card.seat_column, row(2)),
        ("12A", card.seat_column, row(2) + VALUE_DROP),
        ("GATE", card.stub.left, row(0)),  # GATE and SEAT side by side on the stub
        ("A1", card.stub.left, row(0) + VALUE_DROP),
        ("SEAT", card.stub_seat_column, row(0)),
        ("12A", card.stub_seat_column, row(0) + VALUE_DROP),
    } <= drawn
    assert card.to_column < card.seat_column < card.main.right
    assert card.stub.left < card.stub_seat_column < card.stub.right


def test_without_a_date_gate_and_seat_move_left(recorded_text):
    texts = card_texts(recorded_text, Config(), flown(), None)
    drawn = {(d.text, d.x, d.baseline) for d in recorded_text}
    card = Card.for_size(400, 300)
    row = card.label_baseline(2)
    assert {
        ("GATE", card.main.left, row),
        ("A1", card.main.left, row + VALUE_DROP),
        ("SEAT", card.to_column, row),
        ("12A", card.to_column, row + VALUE_DROP),
    } <= drawn
    assert "DATE" not in texts


def test_an_empty_flight_or_seat_leaves_its_column_out(recorded_text):
    texts = card_texts(recorded_text, Config(), flown(seat=""), T)
    assert "FLIGHT" in texts and "ZA 101" in texts and "SEAT" not in texts
    recorded_text.clear()
    texts = card_texts(recorded_text, Config(), flown(flight=" "), T)
    assert "FLIGHT" not in texts and texts.count("SEAT") == texts.count("12A") == 2


def test_flight_and_seat_only_add_ink_in_their_boxes():
    card = Card.for_size(400, 300)
    row = card.label_baseline
    top, bottom = cap_height(font(TINY)), VALUE_DROP + 3  # label cap height, value baseline
    boxes = {
        "flight": (card.to_column, row(0) - top, card.main.right, row(0) + bottom),
        "seat": (card.seat_column, row(2) - top, card.main.right, row(2) + bottom),
        "stub seat": (card.stub_seat_column, row(0) - top, card.stub.right, row(0) + bottom),
    }
    plain, full = render_welcome(Config(), PLAIN, T), render_welcome(Config(), flown(), T)
    for name, box in boxes.items():
        assert not has_ink(plain.crop(box)), name
        assert has_ink(full.crop(box)), name
        plain.paste(1, box)
        full.paste(1, box)
    assert plain.tobytes() == full.tobytes()  # nothing else moves


def test_the_barcode_ignores_flight_and_seat():
    card = Card.for_size(400, 300)
    top = card.label_baseline(1) - cap_height(font(TINY))  # where the barcode starts
    box = (card.stub.left, top, card.stub.right, card.stub.bottom)
    plain = render_welcome(Config(), PLAIN, T).crop(box)
    assert has_ink(plain)
    assert render_welcome(Config(), flown(), T).crop(box).tobytes() == plain.tobytes()
    assert render_welcome(Config(), flown(), None).crop(box).tobytes() == plain.tobytes()


@pytest.mark.parametrize("now", [T, None], ids=["dated", "no date"])
def test_the_widest_flight_and_seat_touch_nothing(recorded_text, now):
    widest = flown(passenger="W" * 9, flight="W" * 11, gate="WW", seat="WW")
    assert welcome_problems(Config(), widest) == []
    render_welcome(Config(), widest, now)
    card = Card.for_size(400, 300)
    for a, b in itertools.combinations(recorded_text, 2):
        if a.baseline == b.baseline:
            assert a.right < b.left or b.right < a.left, (a, b)
    for d in recorded_text:
        assert d.right <= card.main.right or card.stub.left <= d.left < d.right <= card.stub.right


def test_realistic_flights_and_seats_fit():
    flights, seats, gates = ("ZA 2412", "LX 1612", "WW 8888"), ("12A", "88K"), ("A12", "A17", "H88")
    for flight, seat, gate in itertools.product(flights, seats, gates):
        welcome = flown(passenger="CHRISTOPHER", flight=flight, seat=seat, gate=gate)
        assert welcome_problems(Config(), welcome) == [], welcome


@pytest.mark.parametrize(
    ("changes", "key"),
    [
        ({"flight": "W" * 12}, "welcome.flight"),
        ({"seat": "W" * 3}, "welcome.seat"),
        ({"gate": "W" * 3}, "welcome.gate"),
        ({"passenger": "W" * 10}, "welcome.passenger"),
    ],
)
def test_a_flight_or_seat_too_wide_is_a_problem(changes, key):
    assert [k for k, _ in welcome_problems(Config(), flown(**changes))] == [key]


def test_passenger_and_gate_have_less_room_beside_flight_and_seat():
    wide = dataclasses.replace(PLAIN, passenger="W" * 10, gate="W" * 3)
    assert welcome_problems(Config(), wide) == []
    problems = dict(welcome_problems(Config(), flown(passenger="W" * 10, gate="W" * 3)))
    assert problems == {
        "welcome.passenger": "'WWWWWWWWWW' is 130 px wide; the card has room for 118 px "
        "beside the flight",
        "welcome.gate": "'WWW' is 39 px wide; the card has room for 27 px beside the seat",
    }


def test_a_seat_too_wide_is_a_config_error():
    with pytest.raises(ConfigError, match=r"^welcome\.seat: 'WWW' is 39 px wide"):
        Config(welcome=flown(seat="W" * 3))


def test_the_tear_line_crosses_the_band_in_white_dots():
    card = Card.for_size(400, 300)
    image = render_welcome(Config(), SAMPLE, T)
    x, first = card.perforation, card.outline.top + NOTCH_RADIUS + 2  # below the notch
    assert image.getpixel((x, card.outline.top + NOTCH_RADIUS - 1)) == 255  # the notch
    for y in range(first, card.band_bottom + 3 * PERFORATION_STEP):
        dot = (y - first) % PERFORATION_STEP == 0
        in_band = y < card.band_bottom
        assert image.getpixel((x, y)) == (255 if dot == in_band else 0), y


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


def test_only_a_line_feed_starts_a_new_line():
    pasted = "Hi\x0bthere\x0cand\x85a\u2028happy\u2029day"  # other separators, as pasted
    assert message_lines(pasted, 280) == ["Hi there and a happy day"]
    assert message_lines("", 280) == []


def test_message_breaks_lines_where_it_says_so():
    assert message_lines("Happy holidays!\nEnjoy watching the aircraft.", 280) == [
        "Happy holidays!",
        "Enjoy watching the aircraft.",
    ]
    assert message_lines("Hi\r\nthere", 280) == ["Hi", "there"]
    assert message_lines("Hi\n\nSAM", 280) == ["Hi", "", "SAM"]  # an empty line stays


def test_each_paragraph_wraps_on_its_own():
    long = "Enjoy " * 12
    assert len(message_lines(long, 280)) == 2
    assert message_lines(f"Hi\n{long}", 280) == ["Hi", *message_lines(long, 280)]
    assert message_lines("Hi\n" + "W" * 40, 280) is None  # a word wider than a line


def test_line_breaks_count_towards_the_three_lines():
    assert welcome_problems(Config(), dataclasses.replace(PLAIN, message="One\ntwo\nthree")) == []
    for message in ("One\ntwo\nthree\nfour", "One\n\n\nfour", "Hi\n" + "Enjoy " * 12 + "\nSAM"):
        problems = welcome_problems(Config(), dataclasses.replace(PLAIN, message=message))
        assert [key for key, _ in problems] == ["welcome.message"], message


def test_a_line_break_in_the_toml_starts_a_new_line(tmp_path, recorded_text):
    path = tmp_path / "config.toml"
    path.write_text(
        '[welcome]\npassenger = "ALEX"\nmessage = "Happy holidays!\\n\\nEnjoy the aircraft."\n'
    )
    config = load_config(path)
    render_welcome(config, config.welcome, T)
    lines = [d for d in recorded_text if d.text in ("Happy holidays!", "Enjoy the aircraft.")]
    assert [d.text for d in lines] == ["Happy holidays!", "Enjoy the aircraft."]
    assert lines[1].baseline - lines[0].baseline == 2 * MESSAGE_PITCH  # past the empty line
    assert "" not in [d.text for d in recorded_text]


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
