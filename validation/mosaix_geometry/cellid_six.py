"""Logical Pixel Address codec for the six-plane validation fixture."""
from validation.mosaix_geometry.fixture import SYSTEM

LAYERS = 6
TILES = 12
COLUMNS = 156
ROWS = 444
BASE = SYSTEM | (1 << 17)  # system=201, barrel=0, module=1
FIXED_MASK = ((1 << 11) - 1) | (0x3F << 17) | (0x1F << 27)


def encode(layer, tile, column, row):
    if not (type(layer) is int and 0 <= layer < LAYERS
            and type(tile) is int and 0 <= tile < TILES
            and type(column) is int and 0 <= column < COLUMNS
            and type(row) is int and 0 <= row < ROWS):
        raise ValueError("Pixel Address outside MOSAIX fixture")
    return BASE | (layer << 11) | ((tile + 1) << 23) | (column << 32) | (row << 40)


def decode(cellid):
    if type(cellid) is not int or not 0 <= cellid < (1 << 49) or cellid & FIXED_MASK != BASE:
        raise ValueError("Invalid fixed or reserved CellID fields")
    layer = (cellid >> 11) & 0x3F
    tile = ((cellid >> 23) & 0xF) - 1
    column = (cellid >> 32) & 0xFF
    row = cellid >> 40
    if not (layer < LAYERS and 0 <= tile < TILES and column < COLUMNS and row < ROWS):
        raise ValueError("Encoded Pixel Address outside MOSAIX fixture")
    return layer, tile, column, row
