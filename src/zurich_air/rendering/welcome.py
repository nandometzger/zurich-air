"""The welcome card: a boarding pass, shown for a while when the display is plugged in.

At 400 x 300 px::

      6 ╭──────────────────────────────────────╮──────────╮
        │▓BOARDING PASS▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓┊▓▓▓▓✈▓▓▓▓▓│  black band
     52 │ PASSENGER          FLIGHT            ┊ GATE SEAT│  labels TINY,
        │ ALEX               ZA 101            ┊ A1   12A │  values CALLSIGN bold
     96 │ FROM               TO                ┊ ════════ │
        │ ZRH ··········✈    WINTERTHUR        ┊ ════════ │  barcode down the stub
    140 │ DATE               GATE     SEAT     ┊ ════════ │
        │ 24 DEC 2026        A1       12A      ┊ ════════ │
    172 ├──────────────────────────────────────┊ ════════ │
        │ Enjoy watching the planes            ┊ ════════ │  message, up to 3 lines
        │                                — SAM ┊ ════════ │  and signature, centred
    294 ╰──────────────────────────────────────╯──────────╯
                                          310: perforation

FLIGHT and SEAT are optional: without them their columns are left out, and the card is the
same as before they existed. Labels are aviation English (BOARDING PASS, PASSENGER, FLIGHT,
FROM, TO, DATE, GATE, SEAT); the message keeps the case and language it was written in.
Every value is checked against its box at load time (see :func:`welcome_problems`), so
nothing on the card is ever clipped.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw

from zurich_air.config import Config, WelcomeConfig
from zurich_air.rendering.fonts import Face, cap_height, draw_text, font, text_width
from zurich_air.rendering.layout import CALLSIGN, MARGIN, TINY, TITLE, TRACKING, Box
from zurich_air.rendering.symbols import AIRLINER, BLACK, WHITE, sprite

SAMPLE = WelcomeConfig(
    passenger="ALEX",
    destination="WINTERTHUR",
    gate="A1",
    message="Enjoy watching the planes",
    signed="SAM",
)
MESSAGE_LINES = 3
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")

CARD_INSET = 6  # px from the screen edge to the card's outline
CORNER_RADIUS = 6
BAND_HEIGHT = 26  # the black band across the top
STUB_WIDTH = 84  # right of the perforation
NOTCH_RADIUS = 6  # half-circles cut into the card where the perforation meets its edges
PERFORATION_STEP = 4  # px from one perforation dot to the next
FIRST_LABEL_DROP = 20  # band to the first label's baseline
VALUE_DROP = 18  # label baseline to value baseline
ROW_PITCH = 44  # one label-and-value row to the next
RULE_DROP = 14  # last value's baseline to the rule above the message
FROM_ROOM = 96  # px for the FROM and DATE values: the widest date is 93 px
PLANE_ROOM = 34  # px between the FROM and TO columns, for the aeroplane
FIELD_GAP = 12  # px at least from a value to the next column: two word spaces, not one name
STUB_GATE_ROOM = 27  # px for the gate beside the seat on the stub: "A17" is 27 px
STUB_GAP = 5  # then SEAT, with 28 px for "88A" up to the stub's edge
PLANE_LENGTH = 15
PATH_DOT_SPACING = 3  # the dotted flight path from FROM towards the aeroplane
MESSAGE_PITCH = 17  # baseline to baseline
SIGNATURE_DROP = 14  # last message baseline to the signature's top
SIGNATURE_DASH = 10  # px of the dash before the signature
SIGNATURE_GAP = 5


def _label_face() -> Face:
    return font(TINY)


def _value_face() -> Face:
    return font(CALLSIGN, bold=True)


def _message_face() -> Face:
    return font(TITLE)


@dataclass(frozen=True)
class Card:
    """Where everything on the card goes, derived from the display size."""

    outline: Box
    band_bottom: int  # exclusive
    perforation: int  # x of the tear line
    main: Box  # text area left of the perforation
    stub: Box  # text area right of it
    to_column: int  # x where the FLIGHT, TO and GATE columns start
    seat_column: int  # x of SEAT beside GATE in the last row
    stub_seat_column: int  # x of SEAT beside GATE on the stub
    first_label: int  # baseline of the first row's label

    @classmethod
    def for_size(cls, width: int, height: int) -> Card:
        outline = Box(CARD_INSET, CARD_INSET, width - CARD_INSET, height - CARD_INSET)
        band_bottom = outline.top + BAND_HEIGHT
        perforation = outline.right - STUB_WIDTH
        main = Box(
            outline.left + MARGIN, band_bottom, perforation - MARGIN, outline.bottom - MARGIN
        )
        stub = Box(perforation + MARGIN, band_bottom, outline.right - MARGIN, main.bottom)
        to_column = main.left + FROM_ROOM + PLANE_ROOM
        seat_column = (to_column + main.right) // 2  # halfway to the rule's end, as in print
        stub_seat_column = stub.left + STUB_GATE_ROOM + STUB_GAP
        first_label = band_bottom + FIRST_LABEL_DROP
        return cls(
            outline, band_bottom, perforation, main, stub, to_column, seat_column,
            stub_seat_column, first_label,
        )  # fmt: skip

    def label_baseline(self, row: int) -> int:
        return self.first_label + row * ROW_PITCH

    def rooms(self, *, flight: bool = False, seat: bool = False) -> dict[str, int]:
        """Width in px that each field's value may take.

        A *flight* on the card leaves the passenger less room, a *seat* the gate (on the
        card and on the stub). Without a date, GATE and SEAT move left and have more.
        """
        to_room = self.main.right - self.to_column
        beside_flight = self.to_column - self.main.left - FIELD_GAP
        beside_seat = min(self.seat_column - self.to_column - FIELD_GAP, STUB_GATE_ROOM)
        return {
            "passenger": beside_flight if flight else self.main.width,
            "flight": to_room,
            "origin": FROM_ROOM,
            "destination": to_room,
            "gate": beside_seat if seat else min(to_room, self.stub.width),
            "seat": min(
                self.main.right - self.seat_column, self.stub.right - self.stub_seat_column
            ),
            "signed": self.main.width - SIGNATURE_DASH - SIGNATURE_GAP,
            "message": self.main.width,
        }


def card_date(now: datetime, timezone: str) -> str:
    """``24 DEC 2026``: the local date with an English month, as on a boarding pass."""
    day = now.astimezone(ZoneInfo(timezone)).date()
    return f"{day.day:02d} {MONTHS[day.month - 1]} {day.year}"


_BAR_WIDTHS = (1, 1, 2, 3)  # narrow bars are the commonest, as in real barcodes
_SPACE_WIDTHS = (1, 2, 2, 3)


def barcode(seed: str, width: int) -> list[tuple[int, int]]:
    """Decorative bars ``(x, bar width)`` filling *width* px, the same for the same *seed*.

    Narrow guard bars open and close it, like a real barcode; between them, bar and space
    widths of 1 to 3 px come from the SHA-256 of *seed*, so every card has its own.
    """
    end_guard = width - 3  # bars at width - 3 and width - 1
    bars = [(0, 1), (2, 1)]
    x = 4
    for value in _digest_bytes(seed):
        bar, space = _BAR_WIDTHS[value % 4], _SPACE_WIDTHS[value // 4 % 4]
        if x + bar + 1 > end_guard:
            break
        bars.append((x, bar))
        x += bar + space
    bars += [(end_guard, 1), (width - 1, 1)]
    return bars


def _digest_bytes(seed: str) -> Iterator[int]:
    """An endless, reproducible stream of bytes from *seed*."""
    block = hashlib.sha256(seed.encode()).digest()
    while True:
        yield from block
        block = hashlib.sha256(block).digest()


def welcome_fields(config: Config, welcome: WelcomeConfig) -> dict[str, str]:
    """The card's texts with ``{name}`` filled in; all upper case except the message.

    FROM defaults to the airport's code and TO to the place's name.
    """
    name = config.personal.name

    def filled(text: str) -> str:
        return text.format(name=name).strip()

    return {
        "passenger": filled(welcome.passenger).upper(),
        "origin": (filled(welcome.origin) or config.airport.code).upper(),
        "destination": (filled(welcome.destination) or config.location.name).upper(),
        "gate": filled(welcome.gate).upper(),
        "message": filled(welcome.message),
        "signed": filled(welcome.signed).upper(),
        "flight": filled(welcome.flight).upper(),
        "seat": filled(welcome.seat).upper(),
    }


def message_lines(message: str, width: int) -> list[str] | None:
    """*message* word-wrapped into lines of *width* px; ``None`` if a word is wider.

    A line feed (``\\n`` or ``\\r\\n``) in *message* starts a new line: each paragraph is
    wrapped on its own, and an empty one is kept as an empty line. Other separators, such
    as U+2028 pasted from elsewhere, count as spaces.
    """
    face, lines = _message_face(), []
    paragraphs = message.replace("\r\n", "\n").split("\n") if message else []
    for paragraph in paragraphs:
        wrapped: list[str] = []
        for word in paragraph.split():
            if text_width(word, face) > width:
                return None
            if wrapped and text_width(f"{wrapped[-1]} {word}", face) <= width:
                wrapped[-1] += f" {word}"
            else:
                wrapped.append(word)
        lines += wrapped or [""]
    return lines


_BESIDE = {"passenger": "flight", "gate": "seat"}  # the field that narrows each one's room


def welcome_problems(config: Config, welcome: WelcomeConfig) -> list[tuple[str, str]]:
    """``("welcome.<field>", problem)`` for each text that does not fit on the card."""
    card = Card.for_size(config.display.width, config.display.height)
    fields = welcome_fields(config, welcome)
    rooms = card.rooms(flight=bool(fields["flight"]), seat=bool(fields["seat"]))
    found = []
    for key in ("passenger", "flight", "origin", "destination", "gate", "seat", "signed"):
        needed = text_width(fields[key], _value_face())
        if needed > rooms[key]:
            problem = f"{fields[key]!r} is {needed} px wide; the card has room for {rooms[key]} px"
            if key in _BESIDE and fields[_BESIDE[key]]:
                problem += f" beside the {_BESIDE[key]}"
            found.append((f"welcome.{key}", problem))
    lines = message_lines(fields["message"], rooms["message"])
    if lines is None or len(lines) > MESSAGE_LINES:
        problem = (
            f"{fields['message']!r} does not fit in {MESSAGE_LINES} lines of "
            f"{rooms['message']} px (each word must fit on a line)"
        )
        found.append(("welcome.message", problem))
    return found


def render_welcome(config: Config, welcome: WelcomeConfig, now: datetime | None) -> Image.Image:
    """The boarding pass as a 1-bit image of the display's size.

    Without *now* (the clock is not known to be right) the DATE is left out.
    """
    width, height = config.display.width, config.display.height
    card = Card.for_size(width, height)
    fields = welcome_fields(config, welcome)
    image = Image.new("1", (width, height), WHITE)
    draw = ImageDraw.Draw(image)
    _draw_outline(draw, card)
    _draw_band(image, draw, card)
    _draw_perforation(draw, card)

    main, labels, values = card.main, _label_face(), _value_face()

    def field(x: int, row: int, label: str, value: str) -> None:
        baseline = card.label_baseline(row)
        draw_text(draw, x, baseline, label, labels, tracking=TRACKING)
        draw_text(draw, x, baseline + VALUE_DROP, value, values)

    field(main.left, 0, "PASSENGER", fields["passenger"])
    if fields["flight"]:
        field(card.to_column, 0, "FLIGHT", fields["flight"])
    field(main.left, 1, "FROM", fields["origin"])
    field(card.to_column, 1, "TO", fields["destination"])
    _draw_flight_path(image, draw, card, text_width(fields["origin"], values))
    # DATE, GATE, SEAT: without a date GATE and SEAT move left rather than leave a gap
    last_row = [("GATE", fields["gate"])]
    if now is not None:
        last_row.insert(0, ("DATE", card_date(now, config.location.timezone)))
    if fields["seat"]:
        last_row.append(("SEAT", fields["seat"]))
    columns = (main.left, card.to_column, card.seat_column)[: len(last_row)]
    for x, (label, value) in zip(columns, last_row, strict=True):  # never drops a field
        field(x, 2, label, value)

    _draw_message(draw, card, fields["message"], fields["signed"])
    _draw_stub(draw, card, fields)
    return image


def _draw_outline(draw: ImageDraw.ImageDraw, card: Card) -> None:
    o = card.outline
    draw.rounded_rectangle((o.left, o.top, o.right - 1, o.bottom - 1), CORNER_RADIUS, outline=BLACK)


def _draw_band(image: Image.Image, draw: ImageDraw.ImageDraw, card: Card) -> None:
    """The black band with BOARDING PASS on the left and a white aeroplane over the stub."""
    o = card.outline
    bottom = card.band_bottom - 1
    draw.rounded_rectangle((o.left, o.top, o.right - 1, bottom + CORNER_RADIUS), CORNER_RADIUS,
                           fill=BLACK)  # fmt: skip
    draw.rectangle((o.left + 1, bottom + 1, o.right - 2, bottom + CORNER_RADIUS), fill=WHITE)
    face = font(TITLE, bold=True)
    baseline = (o.top + card.band_bottom + cap_height(face)) // 2
    draw_text(draw, card.main.left, baseline, "BOARDING PASS", face, tracking=TRACKING, fill=WHITE)
    plane = sprite(AIRLINER, PLANE_LENGTH, 90)
    cx = (card.perforation + o.right) // 2
    cy = baseline - cap_height(face) // 2
    image.paste(WHITE, (cx - plane.size // 2, cy - plane.size // 2), plane.shape)


def _draw_perforation(draw: ImageDraw.ImageDraw, card: Card) -> None:
    """The tear line: a notch top and bottom, dots between them (white across the band)."""
    o, p, r = card.outline, card.perforation, NOTCH_RADIUS
    draw.ellipse((p - r, o.top - r, p + r, o.top + r), fill=WHITE)
    draw.ellipse((p - r, o.bottom - 1 - r, p + r, o.bottom - 1 + r), fill=WHITE, outline=BLACK)
    draw.rectangle((p - r, o.bottom, p + r, o.bottom + r), fill=WHITE)
    for y in range(o.top + r + 2, o.bottom - r - 2, PERFORATION_STEP):
        draw.point((p, y), fill=WHITE if y < card.band_bottom else BLACK)


def _draw_flight_path(
    image: Image.Image, draw: ImageDraw.ImageDraw, card: Card, origin_width: int
) -> None:
    """A dotted line from the FROM value to an aeroplane just before the TO column."""
    cap = cap_height(_value_face())
    cy = card.label_baseline(1) + VALUE_DROP - cap // 2
    plane = sprite(AIRLINER, PLANE_LENGTH, 90)
    cx = card.to_column - PLANE_ROOM // 2 - 1
    plane.stamp(image, cx, cy, halo=False)
    start = card.main.left + origin_width + 6
    for x in range(start, cx - PLANE_LENGTH // 2 - 3, PATH_DOT_SPACING):
        draw.point((x, cy), fill=BLACK)


def _draw_message(draw: ImageDraw.ImageDraw, card: Card, message: str, signed: str) -> None:
    """The message and its signature as one block, centred below a rule."""
    if not (message or signed):
        return
    main = card.main
    rule_y = card.label_baseline(2) + VALUE_DROP + RULE_DROP
    draw.line((main.left, rule_y, main.right - 1, rule_y), fill=BLACK)
    face, values = _message_face(), _value_face()
    lines = message_lines(message, main.width) or []
    height = (len(lines) - 1) * MESSAGE_PITCH + cap_height(face) if lines else 0
    if signed:
        height += (SIGNATURE_DROP if lines else 0) + cap_height(values)
    top = rule_y + 1 + (main.bottom - rule_y - 1 - height) // 2
    baseline = top + cap_height(face)
    for line in lines:
        if line:  # an empty line only leaves a gap
            draw_text(draw, main.left, baseline, line, face)
        baseline += MESSAGE_PITCH
    if signed:
        baseline = top + height
        width = draw_text(draw, main.right, baseline, signed, values, align="right")
        dash_right = main.right - width - SIGNATURE_GAP
        y = baseline - cap_height(values) // 2
        draw.line((dash_right - SIGNATURE_DASH, y, dash_right - 1, y), fill=BLACK)


def _draw_stub(draw: ImageDraw.ImageDraw, card: Card, fields: dict[str, str]) -> None:
    """The stub: the gate (and the seat beside it) again, and a barcode down to the bottom.

    The barcode comes from the passenger, the route and the gate, not from the flight or
    the seat, so that it stays the same as on a printed copy of the card.
    """
    stub, labels, values = card.stub, _label_face(), _value_face()
    baseline = card.label_baseline(0)
    columns = [(stub.left, "GATE", fields["gate"])]
    if fields["seat"]:
        columns.append((card.stub_seat_column, "SEAT", fields["seat"]))
    for x, label, value in columns:
        draw_text(draw, x, baseline, label, labels, tracking=TRACKING)
        draw_text(draw, x, baseline + VALUE_DROP, value, values)
    top = card.label_baseline(1) - cap_height(labels)
    seed = "/".join(fields[key] for key in ("passenger", "origin", "destination", "gate"))
    for y, thickness in barcode(seed, stub.bottom - top):
        draw.rectangle((stub.left, top + y, stub.right - 1, top + y + thickness - 1), fill=BLACK)
