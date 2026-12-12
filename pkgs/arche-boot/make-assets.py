"""Write the flat PNG pieces used by the GRUB and Plymouth themes.

Usage: python make-assets.py GRUB_DIR PLYMOUTH_DIR
"""
from pathlib import Path
import struct
import sys
import zlib

BLACK = (0, 0, 0, 255)
PANEL = (26, 26, 26, 255)      # Litho Dark panel
WHITE = (255, 255, 255, 255)
MUTED = (140, 140, 140, 255)   # Litho Dark muted text


def png(path, width, height, pixel):
    """Write an RGBA PNG; pixel(x, y) returns an (r, g, b, a) tuple."""
    rows = b''.join(
        b'\0' + b''.join(bytes(pixel(x, y)) for x in range(width)) for y in range(height)
    )

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

    header = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
                           + chunk(b'IDAT', zlib.compress(rows, 9)) + chunk(b'IEND', b''))


def solid(colour):
    return lambda x, y: colour


def grub(directory):
    # Nine-slice highlight for the selected entry: a panel with a white bar on the left.
    for part in ('n', 's', 'e', 'c', 'ne', 'se'):
        png(directory / f'select_{part}.png', 4, 4, solid(PANEL))
    for part in ('w', 'nw', 'sw'):
        png(directory / f'select_{part}.png', 3, 4, solid(WHITE))


def plymouth(directory):
    png(directory / 'dot.png', 8, 8, solid(WHITE))
    png(directory / 'dot@2x.png', 16, 16, solid(WHITE))
    for name, width, height, border in (('entry.png', 360, 40, 1), ('entry@2x.png', 720, 80, 2)):
        png(directory / name, width, height, lambda x, y, w=width, h=height, b=border:
            MUTED if x < b or y < b or x >= w - b or y >= h - b else BLACK)


if __name__ == '__main__':
    grub_dir, plymouth_dir = (Path(arg) for arg in sys.argv[1:3])
    grub(grub_dir)
    plymouth(plymouth_dir)
