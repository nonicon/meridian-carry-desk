"""Generate the Meridian Carry Desk avatar as a PNG using only the standard library.

The image is a deep-navy disc with a gold meridian ring, a meridian ellipse,
and a rising teal carry curve, drawn pixel by pixel so the repository needs
no image dependencies and the avatar can be regenerated anywhere.
Run it once to regenerate ``avatar.png`` beside this file.
"""

from __future__ import annotations

import math
from pathlib import Path
import struct
import zlib

SIZE = 512
NAVY = (10, 26, 47)
NAVY_EDGE = (16, 42, 72)
GOLD = (212, 175, 55)
TEAL = (45, 212, 191)
WHITE = (240, 244, 248)


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _blend(base: tuple[int, int, int], over: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
    return tuple(round(b + (o - b) * alpha) for b, o in zip(base, over))  # type: ignore[return-value]


def render() -> bytes:
    centre = SIZE / 2.0
    rows: list[bytes] = []
    for y in range(SIZE):
        row = bytearray(b"\x00")
        for x in range(SIZE):
            dx = (x - centre) / centre
            dy = (y - centre) / centre
            radius = math.hypot(dx, dy)
            # Radial navy background, lighter toward the rim.
            colour = _blend(NAVY, NAVY_EDGE, min(1.0, radius))
            # Gold meridian ring.
            if abs(radius - 0.78) < 0.022:
                colour = _blend(colour, GOLD, 0.95)
            # Meridian ellipse (the vertical great circle of a globe).
            ellipse = math.hypot(dx / 0.34, dy) if abs(dy) < 0.80 else 9.0
            if abs(ellipse - 0.78) < 0.030 and radius < 0.82:
                colour = _blend(colour, GOLD, 0.55)
            # Equator line.
            if abs(dy) < 0.012 and radius < 0.78:
                colour = _blend(colour, GOLD, 0.45)
            # Rising carry curve across the disc.
            curve_y = 0.34 - 0.55 * (dx + 0.62) / 1.24 - 0.10 * math.sin((dx + 0.62) * 4.2)
            if -0.62 < dx < 0.62 and abs(dy - curve_y) < 0.026:
                colour = _blend(colour, TEAL, 0.96)
            # Terminal dot at the end of the curve.
            if math.hypot(dx - 0.62, dy - (0.34 - 0.55 - 0.10 * math.sin(1.24 * 4.2))) < 0.055:
                colour = WHITE
            row.extend(colour)
        rows.append(bytes(row))
    png = b"\x89PNG\r\n\x1a\n"
    png += _chunk(b"IHDR", struct.pack(">IIBBBBB", SIZE, SIZE, 8, 2, 0, 0, 0))
    png += _chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
    png += _chunk(b"IEND", b"")
    return png


def main() -> int:
    out = Path(__file__).resolve().parent / "avatar.png"
    out.write_bytes(render())
    print(f"wrote {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
