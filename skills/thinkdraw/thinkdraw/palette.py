"""Atom label colors from ChemDraw 23.1.1.3 Colors → By Element, in 8-bit RGB."""

# Use black for unlisted elements and all bonds. A local custom palette in
# ChemDraw does not affect this offline renderer.
ELEMENT_RGB = {
    6: (0, 0, 0),         # C
    7: (0, 0, 255),       # N
    8: (255, 0, 0),       # O
    9: (128, 255, 128),   # F
    11: (255, 0, 255),    # Na
    15: (255, 128, 255),  # P
    16: (225, 225, 0),    # S
    17: (0, 255, 64),     # Cl
    26: (0, 64, 0),       # Fe
    28: (128, 128, 128),  # Ni
    29: (211, 123, 44),   # Cu
    35: (128, 64, 64),    # Br
    47: (192, 192, 192),  # Ag
    79: (255, 255, 128),  # Au
}

DRAWING_PALETTE = {z: tuple(c / 255 for c in rgb) for z, rgb in ELEMENT_RGB.items()}


def cdxml_channels(rgb: tuple[int, int, int]) -> dict[str, str]:
    # ChemDraw truncates some channels on import. Round up to six decimal
    # places so that, for example, sulfur reads back as 225, 225, 0.
    return {key: f"{((value * 1_000_000 + 254) // 255) / 1_000_000:.6f}"
            for key, value in zip("rgb", rgb, strict=True)}
