"""Compare decoded PNG samples in their original axes and channels."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import struct

import numpy as np
from PIL import Image


# Pillow preserves these sample types. Palette/implicit alpha and 16-bit color
# need a different decoder to avoid hiding differences in the original samples.
_NATIVE_MODES = {
    (8, 0): "L", (16, 0): "I;16", (8, 2): "RGB", (8, 4): "LA", (8, 6): "RGBA",
}
_MAX_PIXELS = 32_000_000


@dataclass(frozen=True)
class DecodedPNG:
    samples: np.ndarray
    contract: dict
    sha256: str


def decode_png(data: bytes) -> DecodedPNG:
    if len(data) < 33 or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        raise ValueError("expected a lossless PNG with an IHDR chunk")
    width, height, depth, color_type = struct.unpack_from(">IIBB", data, 16)
    if not width or not height or width * height > _MAX_PIXELS:
        raise ValueError(f"PNG dimensions are outside the supported range: {width}x{height}")
    mode = _NATIVE_MODES.get((depth, color_type))
    if mode is None:
        raise ValueError(f"unsupported PNG samples: bit depth {depth}, color type {color_type}")
    with Image.open(BytesIO(data)) as image:
        if image.format != "PNG" or image.mode != mode or image.size != (width, height):
            raise ValueError("decoder did not preserve the PNG sample model")
        if image.get_format_mimetype() == "image/apng" or "transparency" in image.info:
            raise ValueError("animated PNG and implicit tRNS transparency require a different protocol")
        image.verify()
    with Image.open(BytesIO(data)) as image:
        samples = np.asarray(image)
        if samples.ndim == 2:
            samples = samples[..., np.newaxis]
        dtype = np.uint16 if depth == 16 else np.uint8
        if samples.shape != (height, width, len(image.getbands())) or samples.dtype != dtype:
            raise ValueError("decoder did not preserve PNG dimensions, channels or bit depth")
        profile = image.info.get("icc_profile")
        contract = {
            "width_px": width,
            "height_px": height,
            "mode": mode,
            "channels": list(image.getbands()),
            "bit_depth": depth,
            "dpi": image.info.get("dpi"),
            "icc_sha256": sha256(profile).hexdigest() if profile else None,
            "gamma": image.info.get("gamma"),
            "srgb": image.info.get("srgb"),
            "chromaticity": list(image.info["chromaticity"]) if "chromaticity" in image.info else None,
        }
    return DecodedPNG(samples, contract, sha256(data).hexdigest())


def _difference(reference: DecodedPNG, output: np.ndarray, destination: Path) -> dict:
    channels_changed = reference.samples != output
    changed = channels_changed.any(axis=2)
    count = int(np.count_nonzero(changed))
    mask = Image.fromarray(changed.astype(np.uint8) * 255)
    bounds = mask.getbbox()
    first_pixel = None
    if bounds is not None:
        y = bounds[1]
        x = int(changed[y].argmax())
        first_pixel = {"xy": [x, y], "reference": reference.samples[y, x].tolist(), "output": output[y, x].tolist()}
    mask.save(destination, format="PNG")
    return {
        "status": "different" if count else "match",
        "pixels": int(changed.size),
        "different_pixels": count,
        "different_fraction": count / changed.size,
        "different_by_channel": dict(zip(reference.contract["channels"], channels_changed.sum(axis=(0, 1)).tolist())),
        "difference_bbox_xyxy_exclusive": bounds,
        "first_different_pixel": first_pixel,
        "difference_image": destination.name,
    }


def compare_png(reference: DecodedPNG, output: DecodedPNG, destination: Path, *, rotate_180: bool = False) -> dict:
    shape_fields = ("width_px", "height_px", "mode", "channels", "bit_depth")
    mismatches = [key for key in shape_fields if reference.contract[key] != output.contract[key]]
    comparison = {"reference": reference.contract, "output": output.contract,
                  "reference_sha256": reference.sha256, "output_sha256": output.sha256}
    if mismatches:
        return {**comparison, "status": "incompatible", "mismatches": mismatches, "different_pixels": None}
    comparison.update(_difference(reference, output.samples, destination))
    if rotate_180 and comparison["different_pixels"]:
        diagnostic = destination.with_name(f"{destination.stem}-rotation-180.png")
        comparison["rotation_180_diagnostic"] = _difference(reference, output.samples[::-1, ::-1], diagnostic)
    return comparison
