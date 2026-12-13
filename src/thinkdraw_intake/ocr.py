"""Optional offline scan OCR from the installed Windows language resources."""

from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import subprocess

from .extract import CAPTION, CAPTION_PREFIX, MOLECULE, TextSpan, source_coordinates


SCRIPT = Path(__file__).with_name("windows_ocr.ps1")


def ocr_settings(language):
    if language is None:
        return None
    if not isinstance(language, str) or not re.fullmatch(r"[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*", language):
        raise ValueError("OCR language must be a Windows language tag such as en-US")
    return {
        "engine": "Windows.Media.Ocr",
        "language": language,
        "platform": platform.version(),
        "script_sha256": sha256(SCRIPT.read_bytes()).hexdigest(),
    }


def recognize(path, language):
    if os.name != "nt":
        raise ValueError("Windows OCR is unavailable on this platform")
    powershell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    completed = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-File", str(SCRIPT),
         "-ImagePath", str(path), "-LanguageTag", language],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if completed.returncode:
        diagnostic = next((line.strip() for line in completed.stderr.splitlines() if line.strip()), "")
        raise ValueError(diagnostic or f"Windows OCR exited with status {completed.returncode}")
    return json.loads(completed.stdout)


def add_scan_text(page, preview, language):
    try:
        lines = recognize(preview, language)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        page.ocr_status = "failed"
        page.issues.append(f"Windows OCR unavailable: {error}")
        return
    if not lines:
        page.ocr_status = "no_text"
        return
    page.ocr_status = "recognized"
    for line in lines:
        box = tuple(line["box"])
        page.text_spans.append(TextSpan(line["text"], source_coordinates(box, page.pixel_to_source), box, "ocr"))
    acquired = [span for span in page.text_spans if span.origin == "ocr"]
    captions = [span.text for span in acquired if re.match(CAPTION_PREFIX, span.text, flags=re.I)]
    labels = [(match[1], span.text) for span in acquired if (match := MOLECULE.fullmatch(span.text))]
    scan = page.candidates[0]
    if len(captions) == 1:
        scan.caption = captions[0]
        if not CAPTION.match(scan.caption):
            scan.reasons.append("ocr_caption_number_unresolved")
    if len(labels) == 1:
        scan.label, scan.label_text = labels[0]
    scan.reasons.append("ocr_text_unverified")
