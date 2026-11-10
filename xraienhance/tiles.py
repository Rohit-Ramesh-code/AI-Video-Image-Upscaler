"""Square tiles with a stored size.

setTileSize only stores an integer. CalculateTileSize_video picks a catalog
resolution closest to the frame. Overlap is this project's default because the
blend loop was not extracted.
"""

from __future__ import annotations

from xraienhance.contracts import DEFAULT_OVERLAP, TILE_ALIGNMENT


def align(value: int, alignment: int = TILE_ALIGNMENT) -> int:
    if value <= 0:
        return alignment
    return ((value + alignment - 1) // alignment) * alignment


def choose_tile(frame_width: int, frame_height: int, requested: int, catalog: list[tuple[int, int]] | None = None) -> int:
    """Match the video selector when a catalog of sizes is supplied.

    A single catalog pair is used as the tile. Several pairs pick the width
    closest to the frame. With no catalog, the stored tile size is aligned.
    """
    if catalog:
        if len(catalog) == 1:
            return align(catalog[0][0])
        best = min(catalog, key=lambda pair: abs(pair[0] - frame_width))
        return align(best[0])
    side = min(frame_width, frame_height, requested)
    return align(side)


def iter_tiles(width: int, height: int, tile: int, overlap: int = DEFAULT_OVERLAP):
    if tile <= 0:
        raise ValueError("tile must be positive")
    step = max(1, tile - overlap * 2)
    y = 0
    while y < height:
        x = 0
        y1 = min(height, y + tile)
        y0 = max(0, y1 - tile)
        while x < width:
            x1 = min(width, x + tile)
            x0 = max(0, x1 - tile)
            yield x0, y0, x1, y1
            if x1 == width:
                break
            x += step
        if y1 == height:
            break
        y += step


def cut_rgb(rgb: bytes, width: int, x0: int, y0: int, x1: int, y1: int) -> bytes:
    out = bytearray((x1 - x0) * (y1 - y0) * 3)
    dst = 0
    for y in range(y0, y1):
        src = (y * width + x0) * 3
        count = (x1 - x0) * 3
        out[dst : dst + count] = rgb[src : src + count]
        dst += count
    return bytes(out)


def paste_rgb(canvas: bytearray, width: int, tile: bytes, x0: int, y0: int, x1: int, y1: int) -> None:
    src = 0
    row = (x1 - x0) * 3
    for y in range(y0, y1):
        dst = (y * width + x0) * 3
        canvas[dst : dst + row] = tile[src : src + row]
        src += row
