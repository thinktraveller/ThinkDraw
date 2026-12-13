"""Render local attachments and collect reviewable figure candidates."""

from contextlib import closing
from dataclasses import dataclass, field
from importlib.metadata import version
from io import BytesIO
from math import ceil, floor, hypot
from pathlib import Path
import re

from PIL import Image, ImageChops
import pypdfium2 as pdfium
from pypdfium2 import raw


EXTRACTION_VERSION = 3
CAPTION_PREFIX = r"^(?:fig(?:ure)?\.?|scheme|chart|table)\s+"
CAPTION = re.compile(CAPTION_PREFIX + r"([a-z]?\d+[a-z]?)\b", re.I)
MOLECULE = re.compile(r"^(?:compound\s+)?\(?([sS]?\d{1,3}[a-zA-Z]?)\)?[.:]?(?:\s+\S.*)?$", re.I)
ATOM_TEXT = re.compile(r"[A-Za-z]{1,3}[0-9+−-]{0,3}")
OBJECT_KIND = {
    raw.FPDF_PAGEOBJ_TEXT: "text",
    raw.FPDF_PAGEOBJ_PATH: "path",
    raw.FPDF_PAGEOBJ_IMAGE: "image",
    raw.FPDF_PAGEOBJ_SHADING: "shading",
    raw.FPDF_PAGEOBJ_FORM: "form",
}
Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class PageObject:
    kind: str
    level: int
    source_box: Box
    pixel_box: Box


@dataclass(frozen=True)
class TextSpan:
    text: str
    source_box: Box
    pixel_box: Box
    origin: str = "pdf_text"


@dataclass
class Candidate:
    kind: str
    pixel_box: Box
    parent: int | None = None
    label: str | None = None
    label_text: str | None = None
    caption: str | None = None
    reasons: list[str] = field(default_factory=list)


@dataclass
class Page:
    index: int
    display_label: str
    label_source: str
    rotation: int
    image: Image.Image
    source_box: Box
    pixel_to_source: tuple[float, float, float, float, float, float]
    dpi: int | None = None
    exif_orientation: int | None = None
    objects: list[PageObject] = field(default_factory=list)
    text_spans: list[TextSpan] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    ocr_status: str = "not_needed"


def processor_settings(dpi):
    return {
        "extraction_version": EXTRACTION_VERSION,
        "dpi": dpi,
        "pypdfium2": version("pypdfium2"),
        "pdfium": str(pdfium.PDFIUM_INFO),
        "pillow": version("Pillow"),
    }


def union_box(boxes):
    boxes = list(boxes)
    return tuple((min if i < 2 else max)(box[i] for box in boxes) for i in range(4))


def transform_box(box, transform_point):
    left, bottom, right, top = box
    corners = [transform_point(x, y) for x in (left, right) for y in (bottom, top)]
    return union_box((x, y, x, y) for x, y in corners)


def source_coordinates(pixel_box, affine):
    a, b, c, d, e, f = affine
    return transform_box(pixel_box, lambda x, y: (a * x + c * y + e, b * x + d * y + f))


def clipped_box(box, width, height, pad=0):
    return (
        max(0, min(width, floor(box[0]) - pad)),
        max(0, min(height, floor(box[1]) - pad)),
        max(0, min(width, ceil(box[2]) + pad)),
        max(0, min(height, ceil(box[3]) + pad)),
    )


def area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def gap(a, b):
    return hypot(max(0, a[0] - b[2], b[0] - a[2]), max(0, a[1] - b[3], b[1] - a[3]))


def show_pdf_page(pdf, index, dpi):
    with closing(pdf[index]) as page:
        scale = dpi / 72
        if ceil(page.get_width() * scale) * ceil(page.get_height() * scale) > 40_000_000:
            raise ValueError("render exceeds the page pixel limit; retry at lower DPI")
        with closing(page.render(scale=scale)) as rendered:
            bitmap_coords = rendered.get_posconv(page)
            image = rendered.to_pil().convert("RGB")
            origin = bitmap_coords.to_page(0, 0)
            right = bitmap_coords.to_page(image.width, 0)
            bottom = bitmap_coords.to_page(0, image.height)
            affine = (
                (right[0] - origin[0]) / image.width,
                (right[1] - origin[1]) / image.width,
                (bottom[0] - origin[0]) / image.height,
                (bottom[1] - origin[1]) / image.height,
                *origin,
            )
            label = pdf.get_page_label(index)
            result = Page(index, label or str(index + 1), "pdf_page_label" if label else "page_order",
                          page.get_rotation(), image, page.get_bbox(), affine, dpi)
            extract_pdf_objects(page, bitmap_coords, result)
    result.candidates = find_pdf_candidates(result)
    return result


def extract_pdf_objects(page, bitmap_coords, result):
    with closing(page.get_textpage()) as textpage:
        for obj in page.get_objects(textpage=textpage):
            kind = OBJECT_KIND.get(obj.type, str(obj.type))
            try:
                box = obj.get_bounds()
                container = obj.container
                while container is not None:
                    box = container.get_matrix().on_rect(*box)
                    container = container.container
                pixels = transform_box(box, bitmap_coords.to_bitmap)
                result.objects.append(PageObject(kind, obj.level, box, pixels))
                if kind == "text":
                    text = " ".join(obj.extract().split())
                    if text:
                        result.text_spans.append(TextSpan(text, box, pixels))
            except (pdfium.PdfiumError, UnicodeError) as error:
                result.issues.append(f"{kind} evidence unavailable: {error}")
        if textpage.count_chars() and not result.text_spans:
            result.issues.append("PDF text exists without positioned spans")


def find_pdf_candidates(page):
    width, height = page.image.size
    extent = (0, 0, width, height)
    scale = page.dpi / 72
    pad = max(1, round(3 * scale))
    captions = [span for span in page.text_spans if CAPTION.match(span.text)]
    labels = [(span, match[1]) for span in page.text_spans if (match := MOLECULE.fullmatch(span.text))]
    graphics = []
    has_page_raster = False
    for obj in page.objects:
        if obj.kind not in {"image", "path", "shading"}:
            continue
        box = clipped_box(obj.pixel_box, width, height, pad=1)
        coverage = area(box) / (width * height)
        if obj.kind == "image" and (coverage >= 0.72 or (coverage >= 0.5 and not page.text_spans)):
            has_page_raster = True
            continue
        if area(box) > 0 and (coverage < 0.90 or obj.kind == "image"):
            graphics.append(box)

    candidates = []
    if has_page_raster:
        page.ocr_status = "pending"
        scan_reasons = ["full_page_raster", "ocr_and_structure_review"]
        if graphics:
            scan_reasons.append("mixed_vector_and_raster")
        candidates.append(Candidate("scan", extent, reasons=scan_reasons))

    if not graphics:
        if candidates:
            return candidates
        reasons = list(page.issues)
        if captions:
            reasons.append("caption_without_nearby_graphics")
        if not page.text_spans and page.objects:
            reasons.append("content_without_positioned_graphics")
        return [Candidate("page", extent, reasons=reasons)] if reasons else []

    parent_caption = captions[0].text if len(captions) == 1 else None
    reasons = ["figure_review"]
    if not captions:
        reasons.append("caption_not_found_on_page")
    elif len(captions) > 1:
        reasons.append("multiple_captions_on_page")
    if any(span.text.lower().startswith("table") for span in captions):
        reasons.append("possible_table_or_conditions")
    parent_box = union_box([*graphics, *(span.pixel_box for span in captions)])
    figure_index = len(candidates)
    candidates.append(Candidate("figure", clipped_box(parent_box, width, height, pad),
                                caption=parent_caption, reasons=reasons))
    groups = [[] for _ in labels]
    ambiguous = set()
    for graphic in graphics:
        distances = sorted((gap(graphic, span.pixel_box), i) for i, (span, _) in enumerate(labels))
        if not distances or distances[0][0] > 65 * scale:
            continue
        closest, label_index = distances[0]
        if len(distances) > 1 and distances[1][0] - closest < 3 * scale:
            ambiguous.update(i for distance, i in distances if distance - closest < 3 * scale)
            continue
        groups[label_index].append(graphic)

    if ambiguous:
        reasons.append("shared_or_ambiguous_graphics")
    if not labels:
        reasons.append("molecule_labels_not_found")
    elif any(not group for group in groups):
        reasons.append("label_without_unique_graphics")
    for i, ((span, label), group) in enumerate(zip(labels, groups, strict=True)):
        if not group:
            continue
        shape = union_box(group)
        atom_boxes = [
            text.pixel_box for text in page.text_spans
            if ATOM_TEXT.fullmatch(text.text) and gap(shape, text.pixel_box) <= 7 * scale
        ]
        nearby = min(captions, key=lambda caption: gap(shape, caption.pixel_box), default=None)
        review = ["label_geometry_unverified"]
        if i in ambiguous:
            review.append("ambiguous_crop")
        if nearby is None or len(captions) > 1:
            review.append("caption_link_pending")
        candidates.append(Candidate(
            "molecule", clipped_box(union_box([shape, *atom_boxes]), width, height, pad),
            parent=figure_index, label=label, label_text=span.text, caption=nearby.text if nearby else None,
            reasons=review,
        ))
    figure = candidates[figure_index]
    children = candidates[figure_index + 1:]
    if children:
        figure_extent = union_box([
            figure.pixel_box,
            *(candidate.pixel_box for candidate in children),
            *(span.pixel_box for (span, _), group in zip(labels, groups, strict=True) if group),
        ])
        figure.pixel_box = clipped_box(figure_extent, width, height)
    return candidates


def pdf_pages(data, dpi, issues):
    with pdfium.PdfDocument(data) as pdf:
        if not len(pdf):
            raise ValueError("PDF has no pages")
        for index in range(len(pdf)):
            try:
                yield show_pdf_page(pdf, index, dpi)
            except (OSError, ValueError, pdfium.PdfiumError) as error:
                issues.append((index, str(error)))


def image_pages(data, *, vector_dpi=None):
    with Image.open(BytesIO(data)) as source:
        if vector_dpi is not None:
            if source.format != "WMF":
                raise ValueError("vector member is not a Windows metafile")
            source.load(dpi=vector_dpi)
        for index in range(getattr(source, "n_frames", 1)):
            source.seek(index)
            image = source.convert("RGBA")
            extent = (0, 0, *image.size)
            page = Page(index, str(index + 1), "image_order", 0, image, extent, (1, 0, 0, 1, 0, 0), dpi=vector_dpi,
                        exif_orientation=source.getexif().get(274))
            background = Image.new("RGBA", image.size, image.getpixel((0, 0)))
            if ImageChops.difference(image, background).getbbox(alpha_only=False):
                page.candidates.append(Candidate("image", extent, reasons=["raster_structure_review"]))
            yield page


def attachment_format(data, path: Path):
    if path.suffix.lower() in {".zip", ".docx", ".xlsx"}:
        return path.suffix.lower()[1:]
    return "pdf" if b"%PDF-" in data[:1024] or path.suffix.lower() == ".pdf" else "image"
