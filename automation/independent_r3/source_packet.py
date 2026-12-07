"""Local evidence-to-Responses input renderer for R3 source review.

No network calls and no persistent article copies: extraction and rendered PDF pages
live in memory or a TemporaryDirectory, which is removed before return. Unknown or
unreadable content raises an error instead of being silently omitted.
"""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
import html.parser
import io
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any
from xml.etree import ElementTree as ET

from PIL import Image

try:
    import openpyxl
except ImportError:
    openpyxl = None

TEXT_CHUNK = 14_000
MAX_NESTING = 6
# Per-source visual corrections for rotated publisher pages. Key by exact source
# bytes so unrelated PDFs and already-reviewed packets retain their images.
PDF_PAGE_ROTATIONS_CLOCKWISE = {
    # Breslow et al., printed p. 258: Table 2 sits sideways next to upright Table 3.
    "0dfc46d4d714759ae88ad5d48dd186d0b1810a298ab8751be024c90e5d3e58e3": {5: 90},
    # Oishi et al. (PMID 3368406): physical pages 7–10 contain Tables IV–VII
    # rotated 90 degrees clockwise in the published PDF; normalize those page
    # visuals to upright for both review packets while retaining original text.
    "dd9246458302e5e636db09bb800dfcb11c4bf627e94f6f38d07021905e6d9442": {7: 90, 8: 90, 9: 90, 10: 90},
    "16aa9845e63d4d3e3e940bfe884fb344d4b5a6c874a7e2a88423a17ace142a1d": {4: 90, 5: 90},
    # Table 1 on physical page 3 (print p. 217) is rotated within an otherwise
    # upright OUP page. Keep the original page image and add a table-only view.
    "7b8dd288a2f919915a6a8846082e6f7c33d3870cc0957fbb59176452f2a6422a": {3: 90},
    # Table 3 on physical page 6 (print p. 931) is rotated on the publisher page.
    "f0694e9f516e322fec0ec5b8eeeb4712a12b9fe214d90226e4fba622a060a1b9": {6: 90, 8: 90, 9: 90},
    # OUP Table 2 on physical page 5 (print p. 330) is printed sideways.
    "3c74ed65ce608090a78250511ac9398d511639f6bc41bd6d1287f0c74192bd5b": {5: 90},
    # Tables 3 and 4 on physical pages 6–7 (print pp. 1887–1888) are sideways.
    "450784920ac81d5d27d2ae09ad6a9f4ea9a45c8c07204c67523cd8a9eec480ac": {6: 90, 7: 90},
    # Several EPIC renal-cancer tables are printed sideways in the 2015 Wiley
    # PDF. Keep the original page image/text, and append upright table views.
    "13fbfb31d093ddbdb64f218909f495abb78d38859bf9e1e2623bde2b3b55fe92": {4: 90, 6: 90, 7: 90, 11: 90, 12: 90},
    # In the Japanese Aichi bladder-cancer paper, Tables 2–4 are printed sideways.
    # Rotate only those exact-source page visuals clockwise; retain their layout text.
    "3aaccf70744112d6e6d83d2aa17fdb1ab7fce8d52f5c8e4000cf42972f623365": {6: 90, 7: 90, 8: 90},
    # Table 3 in the JANUS sarcosine paper is sideways on physical page 7.
    "81fde1479d411871542510d06a07333b4e8a216a7da220ad5a8c4c971dfb15de": {7: 90},
    # Table 2 in the EPIC macronutrient paper is sideways on physical page 5.
    "d882c87b62778aeed7e250c03bbfb7518ec12538d74243270c9895ba68df825e": {5: 90},
    # Table 2 (baseline characteristics) is a landscape table on physical page 4.
    "5dccb7cc396df4f16aabbb22e6cf190222e9373e17ec53fde87c2a3ce922d5b8": {4: 90},
}
# Normalized crop boxes for rotated tables embedded within narrative pages.
# Rotation direction comes from PDF_PAGE_ROTATIONS_CLOCKWISE above; the crop is
# emitted as a separate visual so the original layout and text remain intact.
PDF_ADDITIONAL_VISUAL_CROPS = {
    "0dfc46d4d714759ae88ad5d48dd186d0b1810a298ab8751be024c90e5d3e58e3": {
        5: {"box": (0.065, 0.093, 0.458, 0.941), "label": "upright crop of Table 2 and footnotes (print page 258)"},
    },
    "7b8dd288a2f919915a6a8846082e6f7c33d3870cc0957fbb59176452f2a6422a": {
        3: {"box": (0.037, 0.099, 0.455, 1.0), "label": "upright crop of Table 1 (print page 217)"},
    },
    "f0694e9f516e322fec0ec5b8eeeb4712a12b9fe214d90226e4fba622a060a1b9": {
        6: {"box": (0.08, 0.10, 0.92, 0.90), "label": "upright crop of Table 3 (print page 931)"},
        8: {"box": (0.08, 0.10, 0.92, 0.90), "label": "upright crop of Table 4 (print page 933)"},
        9: {"box": (0.08, 0.10, 0.92, 0.90), "label": "upright crop of Table 5 (print page 934)"},
    },
    "3c74ed65ce608090a78250511ac9398d511639f6bc41bd6d1287f0c74192bd5b": {
        5: {"box": (0.11, 0.04, 0.47, 0.98), "label": "upright crop of Table 2 (print page 330)"},
    },
    "13fbfb31d093ddbdb64f218909f495abb78d38859bf9e1e2623bde2b3b55fe92": {
        4: {"box": (0.00, 0.00, 1.00, 1.00), "label": "upright full-page view containing Table 1 (print page 1956)"},
        6: {"box": (0.10, 0.04, 0.90, 0.96), "label": "upright crop of Table 2 (print page 1958)"},
        7: {"box": (0.00, 0.05, 0.49, 0.96), "label": "upright continuation crop of Table 2 (print page 1959)"},
        11: {"box": (0.05, 0.04, 0.95, 0.96), "label": "upright crop of Table 4 (print page 1963)"},
        12: {"box": (0.05, 0.04, 0.95, 0.96), "label": "upright continuation crop of Table 4 (print page 1964)"},
    },
    "d882c87b62778aeed7e250c03bbfb7518ec12538d74243270c9895ba68df825e": {
        5: {"box": (0.09, 0.07, 0.47, 0.96), "label": "upright crop of Table 2 (print page 639)"},
    },
}
# Source-hash-bound pages whose continuation layout is a table/figure even
# when the caption is absent on that page. Values are one-based PDF pages.
PDF_REQUIRED_VISUAL_PAGES = {
    "4e3aeac8695eeed9c07b7ad7fe24f7f7d31707882b496ee60ff2b9397d76b18f": {2, 3, 4},
    "08ac045883ed467929d57d488e9e652bac27630fe7d0069a385406ca710ed0cd": {4, 5, 6, 7, 8},
    "13fbfb31d093ddbdb64f218909f495abb78d38859bf9e1e2623bde2b3b55fe92": {4, 6, 7, 9, 10, 11, 12},
    "3aaccf70744112d6e6d83d2aa17fdb1ab7fce8d52f5c8e4000cf42972f623365": {6, 7, 8},
    "81fde1479d411871542510d06a07333b4e8a216a7da220ad5a8c4c971dfb15de": {7},
    "d882c87b62778aeed7e250c03bbfb7518ec12538d74243270c9895ba68df825e": {5, 6, 7, 8},
}
# Exact-source HTML publications where the complete bibliography is a separate
# publisher section outside the selected body container. Append only the linked
# citation entries for this source; generic page chrome and URL attributes stay
# excluded.
HTML_APPENDED_SECTIONS_BY_SHA256 = {
    "a3e3729593bf873aa59ee94716c2a3eb5be4382571a4cf2c5b76f8a944a208e9": {
        "root": "#backmatter",
        "selector": ".biblioentry .citation-content",
        "heading": "REFERENCES",
    },
    "cbec6d4c692da20125e2c25ad015c3a9b0f24ee516a517f16c1fd48c38672713": {
        "root": "#backmatter",
        "selector": ".biblioentry .citation-content",
        "heading": "REFERENCES",
    },
}


def _text_item(component: str, locator: str, text: str) -> list[dict[str, Any]]:
    """Split text without dropping characters."""
    if not text:
        return [{"type": "input_text", "text": f"COMPONENT ID {component} | {locator}\n[No selectable text on this page.]"}]
    out = []
    start = 0
    chunks = []
    while start < len(text):
        end = min(start + TEXT_CHUNK, len(text))
        if end < len(text):
            cut = text.rfind("\n", start + TEXT_CHUNK // 2, end)
            if cut > start:
                end = cut + 1
        chunks.append(text[start:end])
        start = end
    for i, chunk in enumerate(chunks, 1):
        suffix = f" (text part {i}/{len(chunks)})" if len(chunks) > 1 else ""
        out.append({"type": "input_text", "text": f"COMPONENT ID {component} | {locator}{suffix}\n{chunk}"})
    return out


def _rgb_image_parts(raw: bytes, component: str, locator: str) -> list[dict[str, Any]]:
    """Encode every image frame/pixel; oversized images are tiled with overlap."""
    out: list[dict[str, Any]] = []
    if raw.startswith(b"II\xbc\x01"):
        import imagecodecs
        decoded = Image.fromarray(imagecodecs.jpegxr_decode(raw))
    else:
        decoded = Image.open(io.BytesIO(raw))
    with decoded as image:
        frames = getattr(image, "n_frames", 1)
        for frame_index in range(frames):
            image.seek(frame_index)
            frame = image.copy()
            if "A" in frame.getbands() or "transparency" in frame.info:
                rgba = frame.convert("RGBA")
                white = Image.new("RGBA", rgba.size, "white")
                white.alpha_composite(rgba)
                frame = white.convert("RGB")
            else:
                frame = frame.convert("RGB")
            width, height = frame.size
            tiles = []
            if width <= 3200 and height <= 4000:
                tiles.append((0, 0, frame))
            else:
                step_x, step_y, tile_w, tile_h = 2240, 3040, 2400, 3200
                for y in range(0, height, step_y):
                    for x in range(0, width, step_x):
                        tiles.append((x, y, frame.crop((x, y, min(x + tile_w, width), min(y + tile_h, height)))))
            for tile_no, (x, y, tile) in enumerate(tiles, 1):
                bio = io.BytesIO()
                tile.save(bio, format="JPEG", quality=92, subsampling=0)
                frame_suffix = f" frame {frame_index + 1}/{frames}" if frames > 1 else ""
                tile_suffix = f" tile {tile_no}/{len(tiles)} (x={x}, y={y})" if len(tiles) > 1 else ""
                loc = f"{locator}{frame_suffix}{tile_suffix}"
                out.append({"type": "input_text", "text": f"COMPONENT ID {component} | {loc}"})
                out.append({
                    "type": "input_image",
                    "image_url": "data:image/jpeg;base64," + base64.b64encode(bio.getvalue()).decode("ascii"),
                    "detail": "high",
                })
    return out


def _pdf_data(data: bytes, component: str, label: str, return_audit: bool = False, all_slide_pages: bool = False):
    """Extract every page; visually render only scanned/table/figure/complex pages."""
    audit: dict[str, Any] = {
        "component_id": component, "label": label,
        "source_sha256": hashlib.sha256(data).hexdigest(), "pages": [],
    }
    out: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="r3-465-pdf-") as td:
        pdf = Path(td) / "source.pdf"
        pdf.write_bytes(data)
        info = subprocess.run(["pdfinfo", str(pdf)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if info.returncode:
            raise ValueError(f"{label}: pdfinfo failed ({info.returncode}): {info.stderr.decode('utf-8','replace')[:400]}")
        m_pages = re.search(rb"(?m)^Pages:\s+(\d+)", info.stdout)
        if not m_pages:
            raise ValueError(f"{label}: pdfinfo did not report page count")
        page_count = int(m_pages.group(1))
        if page_count < 1:
            raise ValueError(f"{label}: PDF has no pages")
        image_listing = subprocess.run(["pdfimages", "-list", str(pdf)], stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, check=False)
        if image_listing.returncode:
            raise ValueError(f"{label}: pdfimages -list failed ({image_listing.returncode}): {image_listing.stderr.decode('utf-8','replace')[:400]}")
        images_by_page: dict[int, list[dict[str, Any]]] = {i: [] for i in range(1, page_count + 1)}
        for line in image_listing.stdout.decode("utf-8", "replace").splitlines():
            fields = line.split()
            if len(fields) >= 15 and fields[0].isdigit() and fields[1].isdigit() and fields[3].isdigit() and fields[4].isdigit():
                pg, typ, width, height = int(fields[0]), fields[2], int(fields[3]), int(fields[4])
                size = fields[-2]
                if pg in images_by_page:
                    try:
                        xppi, yppi = float(fields[-4]), float(fields[-3])
                    except (ValueError, IndexError):
                        xppi = yppi = 0.0
                    images_by_page[pg].append({"type": typ, "width": width, "height": height, "size": size,
                                               "xppi": xppi, "yppi": yppi})
        tx = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False)
        if tx.returncode:
            raise ValueError(f"{label}: pdftotext failed ({tx.returncode}): {tx.stderr.decode('utf-8','replace')[:400]}")
        page_texts = tx.stdout.decode("utf-8", "replace").split("\f")
        if page_texts and not page_texts[-1].strip():
            page_texts.pop()
        if len(page_texts) != page_count:
            raise ValueError(f"{label}: pdftotext page count {len(page_texts)} != PDF page count {page_count}")

        needs_visual: list[bool] = []
        reasons_per_page: list[list[str]] = []
        for index, layout in enumerate(page_texts, 1):
            compact = re.sub(r"\s+", "", layout)
            chars = len(compact)
            reasons: list[str] = []
            page_images = images_by_page[index]
            image_count = sum(img["type"] == "image" for img in page_images)
            full_page_scans = [img for img in page_images if img["type"] == "image" and
                               img["width"] >= 3000 and img["height"] >= 3000 and
                               250 <= img["xppi"] <= 1200 and 250 <= img["yppi"] <= 1200]
            significant_images = [img for img in page_images if img["type"] == "image" and
                                  ((img["width"] >= 900 and img["height"] >= 600 and
                                    50 <= img["xppi"] <= 800 and 50 <= img["yppi"] <= 800) or
                                   (img["width"] >= 600 and img["height"] >= 400 and
                                    50 <= img["xppi"] <= 800 and 50 <= img["yppi"] <= 800 and
                                    re.match(r"^(?:[5-9]\d|\d{3,})", img["size"])))]
            if chars == 0:
                reasons.append("image-only-or-scanned-page" if image_count else "no-selectable-text-blank-or-scan")
            elif chars < 100:
                reasons.append("sparse-text-or-scan")
            if full_page_scans:
                reasons.append("full-page-raster-scan")
            elif significant_images and "image-only-or-scanned-page" not in reasons:
                reasons.append("significant-embedded-figure-image")
            rows = [line for line in layout.splitlines() if line.strip()]
            # pdftotext -layout places right-column captions after text from
            # the other column on the same line. Both belong to the same page.
            captions = [line for line in rows if re.search(
                r"(?i)(?:^|[ \t]{2,})(?:(?:supplementary|supplemental|supporting)\s+)?"
                r"(?:table|figure|fig\.)\s*[-–:]?\s*(?:[A-Z]?\d+|[IVXLCDM]+)\b",line.lstrip())]
            if captions:
                reasons.append("table-or-figure-caption")
            if index in PDF_REQUIRED_VISUAL_PAGES.get(audit["source_sha256"], set()):
                reasons.append("source-hash-bound-required-visual-page")
            if all_slide_pages:
                reasons.append("original-supplement-slide")
            reasons = list(dict.fromkeys(reasons))
            visual = bool(reasons)
            needs_visual.append(visual)
            reasons_per_page.append(reasons)
            audit["pages"].append({
                "page": index, "text_characters_without_whitespace": chars,
                "embedded_image_count": image_count, "significant_embedded_image_count": len(significant_images),
                "full_page_raster_scan_count": len(full_page_scans),
                "visual_included": visual, "visual_reasons": reasons,
                "image_sha256": None, "ocr_characters": 0,
            })
            if not visual:
                out.extend(_text_item(component, f"{label}, page {index}/{page_count}", layout))

        selected = [i for i, include in enumerate(needs_visual, 1) if include]
        for index in selected:
            prefix = str(Path(td) / f"page-{index:04d}")
            render = subprocess.run(["pdftoppm", "-f", str(index), "-l", str(index), "-cropbox", "-png", "-r", "220", str(pdf), prefix],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            if render.returncode:
                raise ValueError(f"{label} page {index}: Poppler render failed ({render.returncode}): {render.stderr.decode('utf-8','replace')[:400]}")
            rendered = sorted(Path(td).glob(f"page-{index:04d}-*.png"))
            if len(rendered) != 1:
                raise ValueError(f"{label} page {index}: expected one rendered page, found {len(rendered)}")
            image_bytes = rendered[0].read_bytes()
            crop_spec = PDF_ADDITIONAL_VISUAL_CROPS.get(audit["source_sha256"], {}).get(index)
            # For mixed prose/table layouts, preserve the whole-page orientation;
            # use the source-bound rotation direction on the table crop below.
            rotation = PDF_PAGE_ROTATIONS_CLOCKWISE.get(audit["source_sha256"], {}).get(index, 0) if not crop_spec else 0
            if rotation:
                try:
                    with Image.open(io.BytesIO(image_bytes)) as frame:
                        rotated = frame.rotate(360 - rotation, expand=True)
                        buffer = io.BytesIO()
                        rotated.save(buffer, format="PNG")
                        image_bytes = buffer.getvalue()
                except Exception as exc:
                    raise ValueError(f"{label} page {index}: source-bound visual rotation failed") from exc
                audit["pages"][index - 1]["manual_rotation_degrees_clockwise"] = rotation
            audit["pages"][index - 1]["image_sha256"] = hashlib.sha256(image_bytes).hexdigest()
            ocr_text = ""
            if any(x in reasons_per_page[index - 1] for x in ("sparse-text-or-scan", "image-only-or-scanned-page", "no-selectable-text-blank-or-scan", "full-page-raster-scan")):
                ocr = subprocess.run(["tesseract", str(rendered[0]), "stdout", "-l", "eng"],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
                if ocr.returncode == 0:
                    ocr_text = ocr.stdout.decode("utf-8", "replace")
                    audit["pages"][index - 1]["ocr_characters"] = len(re.sub(r"\s+", "", ocr_text))
                    audit["pages"][index - 1]["ocr_status"] = "completed"
                else:
                    audit["pages"][index - 1]["ocr_status"] = "failed"
                    audit["pages"][index - 1]["ocr_error"] = ocr.stderr.decode("utf-8", "replace")[:300]
            layout = page_texts[index - 1]
            loc = f"{label}, page {index}/{page_count} (visual: {', '.join(reasons_per_page[index - 1])})"
            if rotation:
                loc += f" | full page rotated {rotation} degrees clockwise for reading"
            text = layout + (("\n[Local OCR text]\n" + ocr_text) if ocr_text.strip() else "")
            out.extend(_text_item(component, loc, text))
            out.extend(_rgb_image_parts(image_bytes, component, loc))
            if crop_spec:
                try:
                    with Image.open(io.BytesIO(rendered[0].read_bytes())) as frame:
                        left, top, right, bottom = crop_spec["box"]
                        crop = frame.crop((round(left * frame.width), round(top * frame.height),
                                           round(right * frame.width), round(bottom * frame.height)))
                        rotation = PDF_PAGE_ROTATIONS_CLOCKWISE[audit["source_sha256"]][index]
                        crop = crop.rotate(360 - rotation, expand=True)
                        crop_buffer = io.BytesIO()
                        crop.save(crop_buffer, format="PNG")
                        crop_bytes = crop_buffer.getvalue()
                except Exception as exc:
                    raise ValueError(f"{label} page {index}: source-bound rotated table crop failed") from exc
                crop_hash = hashlib.sha256(crop_bytes).hexdigest()
                audit["pages"][index - 1].setdefault("additional_visuals", []).append({
                    "label": crop_spec["label"], "image_sha256": crop_hash,
                    "rotation_degrees_clockwise": rotation, "normalized_crop_box": list(crop_spec["box"]),
                })
                crop_loc = f"{label}, page {index}/{page_count} ({crop_spec['label']}; source-hash-bound visual crop)"
                out.extend(_rgb_image_parts(crop_bytes, component, crop_loc))
        audit["page_count"] = page_count
        audit["visual_page_count"] = len(selected)
        audit["selected_visual_pages"] = selected
    return (out, audit) if return_audit else out


def pdf_page_audit(source_file: str | Path, component_name: str) -> dict[str, Any]:
    """Return page-level reasons and hashes; no page text or image bytes are retained."""
    path = Path(source_file)
    if not path.is_file():
        raise FileNotFoundError(path)
    _, audit = _pdf_data(path.read_bytes(), str(component_name), path.name, return_audit=True)
    return audit


def _html_text(data: bytes, component: str, label: str) -> list[dict[str, Any]]:
    """Extract article-visible text; omit scripts, UI chrome, metadata and URL attributes."""
    try:
        from bs4 import BeautifulSoup, NavigableString, Tag
    except ImportError as exc:
        raise RuntimeError(f"{label}: BeautifulSoup is required for safe HTML article extraction") from exc
    soup = BeautifulSoup(data, "html.parser")
    source_sha256 = hashlib.sha256(data).hexdigest()
    appended_sections = []
    appendix_spec = HTML_APPENDED_SECTIONS_BY_SHA256.get(source_sha256)
    if appendix_spec:
        # Preserve a copy before removing bibliography/citation widgets from
        # the main body scope. These source-bound entries are part of the
        # requested publication, not generic references elsewhere on the page.
        root = soup.select_one(appendix_spec["root"])
        nodes = [deepcopy(node) for node in root.select(appendix_spec["selector"])] if root else []
        if not nodes:
            raise ValueError(f"{label}: required source-bound HTML section {appendix_spec['root']!r} is missing")
        appended_sections.append((appendix_spec["heading"], nodes, root))
    # Prefer the publisher's scientific-body container before falling back to
    # a generic article/main element. Several layouts place site chrome, ads,
    # cookie prompts, and script-visible text inside the outer <article>.
    scope = (soup.select_one(
        ".pg_article #articleContent,.article.fulltext-view,.c-article-body,.article-body,.article__body,.body.u-font-serif,#articleContent"
    ) or soup.find("article") or soup.find("main") or soup.body or soup)
    for _, _, root in appended_sections:
        if root is not scope and root in scope.descendants:
            root.decompose()
    for node in list(scope.select("script,style,noscript,template,nav,footer,form,iframe,button,input,select,textarea,meta,link")):
        node.decompose()
    # Avoid bibliography, citation widgets, publisher menus, and author/citation metadata.
    for node in list(scope.select(".references, #references, .ref-list, .reference-list, [role=navigation], .article-meta, .citation-meta, .publication-meta, .metrics, .share-tools, .social-links, .widget-AdBlock, .widget-SolrResourceMetadata, .widget-UserCommentBody, .gdpr-cookie-body, .advertisement, .ad-slot")):
        node.decompose()
    inline_visuals = len(scope.select("img,svg,canvas,video,object,embed"))

    block_tags = {"p", "div", "section", "article", "main", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "figure", "figcaption", "blockquote"}
    def render(node):
        if isinstance(node, NavigableString):
            return str(node)
        if not isinstance(node, Tag):
            return ""
        if node.has_attr("hidden") or node.get("aria-hidden") == "true":
            return ""
        name = (node.name or "").lower()
        if name in ("table",):
            return "\n" + "".join(render(child) for child in node.children) + "\n"
        if name == "tr":
            cells = [render(child).strip() for child in node.find_all(["th", "td"], recursive=False)]
            return " | ".join(cells) + "\n"
        if name in ("td", "th"):
            return "".join(render(child) for child in node.children)
        if name in block_tags:
            return "\n" + "".join(render(child) for child in node.children) + "\n"
        return "".join(render(child) for child in node.children)

    text = render(scope)
    for heading, nodes, _ in appended_sections:
        entries = [render(node).strip() for node in nodes]
        entries = [entry for entry in entries if entry]
        if not entries:
            raise ValueError(f"{label}: source-bound HTML section {heading!r} has no visible text")
        text += f"\n\n{heading}\n" + "\n".join(entries)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    preface = f"Inline visual elements present in selected HTML component: {inline_visuals}. Supply those images as separate labeled components if available.\n" if inline_visuals else ""
    return _text_item(component, label + " (article HTML body)", preface + text)


def _xml_text(data: bytes, component: str, label: str) -> list[dict[str, Any]]:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"{label}: malformed XML: {exc}") from exc
    out: list[str] = []
    def visit(el):
        tag = el.tag.split("}")[-1] if isinstance(el.tag, str) else str(el.tag)
        attrs = " ".join(f"{k.split('}')[-1]}={v}" for k, v in el.attrib.items())
        if attrs:
            out.append(f"\n<{tag} {attrs}> ")
        elif tag in ("title", "p", "caption", "fig", "table", "tr", "th", "td", "sec", "supplementary-material"):
            out.append(f"\n<{tag}> ")
        if el.text:
            out.append(el.text)
        for child in el:
            visit(child)
            if child.tail:
                out.append(child.tail)
        if tag in ("title", "p", "caption", "fig", "table", "tr", "th", "td", "sec", "supplementary-material"):
            out.append(f"\n</{tag}>\n")
    visit(root)
    return _text_item(component, label, "".join(out))


def _spreadsheet(data: bytes, component: str, label: str, depth: int) -> list[dict[str, Any]]:
    if openpyxl is None:
        raise RuntimeError(f"{label}: openpyxl is required to read XLSX content")
    wb_values = openpyxl.load_workbook(io.BytesIO(data), read_only=False, data_only=False, keep_links=True)
    wb_cached = openpyxl.load_workbook(io.BytesIO(data), read_only=False, data_only=True, keep_links=True)
    out: list[dict[str, Any]] = []
    workbook_meta = [f"Workbook: {label}"]
    for ws in wb_values.worksheets:
        cached = wb_cached[ws.title]
        workbook_meta.append(f"Sheet {ws.title!r} state={ws.sheet_state}, dimensions={ws.calculate_dimension()}")
        if ws.merged_cells.ranges:
            workbook_meta.append("Merged ranges: " + ", ".join(map(str, ws.merged_cells.ranges)))
        if ws.auto_filter.ref:
            workbook_meta.append("Auto-filter: " + str(ws.auto_filter.ref))
        sheet_lines = []
        for row in ws.iter_rows():
            cells = []
            for cell in row:
                value = cell.value
                if value is None:
                    continue
                text = str(value)
                if isinstance(value, str) and value.startswith("="):
                    cached_value = cached[cell.coordinate].value
                    text += f" [cached value: {cached_value!s}]"
                if cell.comment:
                    text += f" [comment by {cell.comment.author}: {cell.comment.text}]"
                cells.append(f"{cell.coordinate}={text}")
            if cells:
                sheet_lines.append(" | ".join(cells))
        out.extend(_text_item(component, f"{label}, sheet {ws.title} (all populated cells)", "\n".join(sheet_lines) or "[No populated cells.]"))
        for image_no, img in enumerate(getattr(ws, "_images", []), 1):
            try:
                raw = img._data()
            except Exception as exc:
                raise ValueError(f"{label}, sheet {ws.title}, image {image_no}: cannot read embedded image") from exc
            anchor = img.anchor._from.cell if hasattr(img.anchor, "_from") else "unknown"
            out.extend(_rgb_image_parts(raw, component, f"{label}, sheet {ws.title}, embedded image {image_no}, anchor={anchor}"))
        for chart_no, chart in enumerate(getattr(ws, "_charts", []), 1):
            xml = ET.tostring(chart._write(), encoding="utf-8")
            out.extend(_xml_text(xml, component, f"{label}, sheet {ws.title}, chart {chart_no} (series/labels/data references)"))
    if wb_values.defined_names:
        workbook_meta.append("Defined names: " + "; ".join(f"{k}={v.attr_text}" for k, v in wb_values.defined_names.items()))
    out[0:0] = _text_item(component, f"{label}, workbook and sheet inventory", "\n".join(workbook_meta))
    wb_values.close(); wb_cached.close()

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        extra = [n for n in z.namelist() if n.startswith(("xl/media/", "xl/charts/", "xl/embeddings/")) and not n.endswith("/")]
        for name in extra:
            raw = z.read(name)
            ext = PurePosixPath(name).suffix.lower()
            loc = f"{label}, embedded {name}"
            if name.startswith("xl/media/"):
                try:
                    out.extend(_rgb_image_parts(raw, component, loc))
                except Exception as exc:
                    raise ValueError(f"{loc}: unsupported or corrupt embedded image") from exc
            elif ext in (".xml", ".vml"):
                out.extend(_xml_text(raw, component, loc))
            elif ext in (".xlsx", ".docx", ".pdf", ".zip", ".txt", ".csv"):
                out.extend(_parse(raw, ext, component, loc, depth + 1))
            else:
                raise ValueError(f"{loc}: unhandled embedded spreadsheet object ({ext or 'no extension'})")
    return out


def _docx(data: bytes, component: str, label: str, depth: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        if "word/document.xml" not in names:
            raise ValueError(f"{label}: DOCX package has no main document XML")

        # Extract visible Word content rather than dumping OOXML: its attributes are
        # style/revision metadata, while table row and cell boundaries carry meaning.
        w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        wp = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
        a = "http://schemas.openxmlformats.org/drawingml/2006/main"
        q = lambda ns, name: f"{{{ns}}}{name}"

        def parse_xml(name: str):
            try:
                return ET.fromstring(z.read(name))
            except ET.ParseError as exc:
                raise ValueError(f"{label}, DOCX {name}: malformed XML: {exc}") from exc

        rels: dict[str, str] = {}
        rel_name = "word/_rels/document.xml.rels"
        if rel_name in names:
            for rel in parse_xml(rel_name):
                rid, target = rel.attrib.get("Id"), rel.attrib.get("Target")
                if rid and target:
                    rels[rid] = PurePosixPath("word", target).as_posix()

        def content_text(node) -> str:
            pieces: list[str] = []

            def visit(el):
                if not isinstance(el.tag, str):
                    return
                if el.tag in (q(w, "del"), q(w, "moveFrom"), q(w, "delText")):
                    return
                if el.tag in (q(w, "t"), q(a, "t")):
                    if el.text:
                        pieces.append(el.text)
                    return
                if el.tag == q(w, "tab"):
                    pieces.append("\t")
                    return
                if el.tag in (q(w, "br"), q(w, "cr")):
                    pieces.append("\n")
                    return
                if el.tag in (q(w, "footnoteReference"), q(w, "endnoteReference")):
                    kind = "Footnote" if el.tag == q(w, "footnoteReference") else "Endnote"
                    note_id = el.attrib.get(q(w, "id"), "")
                    pieces.append(f" [{kind} {note_id}] ")
                    return
                if el.tag == q(wp, "docPr"):
                    alt = el.attrib.get("descr") or el.attrib.get("title")
                    if alt:
                        pieces.append(f" [Image: {alt}] ")
                    rid = el.attrib.get(q(r, "id"))
                    if rid in rels:
                        pieces.append(f" [Embedded image: {PurePosixPath(rels[rid]).name}] ")
                    return
                for child in list(el):
                    visit(child)

            visit(node)
            return "".join(pieces)

        def paragraph_text(p) -> str:
            text = content_text(p).strip()
            if not text:
                return ""
            ppr = p.find(q(w, "pPr"))
            style = ppr.find(q(w, "pStyle")) if ppr is not None else None
            style_id = style.attrib.get(q(w, "val"), "") if style is not None else ""
            if style_id.lower() == "title":
                return f"\n# {text}\n"
            if style_id.lower().startswith("heading"):
                return f"\n## {text}\n"
            if style_id.lower() == "caption":
                return f"\nCaption: {text}\n"
            numpr = ppr.find(q(w, "numPr")) if ppr is not None else None
            if numpr is not None:
                text = "• " + text
            return text

        def table_text(tbl, level: int = 0) -> str:
            lines = [f"[Table, nesting level {level + 1}]"]
            for row_no, tr in enumerate(tbl.findall(q(w, "tr")), 1):
                cells = []
                for tc in tr.findall(q(w, "tc")):
                    tcpr = tc.find(q(w, "tcPr"))
                    merge = []
                    if tcpr is not None:
                        span = tcpr.find(q(w, "gridSpan"))
                        if span is not None:
                            count = span.attrib.get(q(w, "val"), "")
                            if count and count != "1":
                                merge.append(f"spans {count} columns")
                        vm = tcpr.find(q(w, "vMerge"))
                        if vm is not None:
                            merge.append("vertical merge continues" if vm.attrib.get(q(w, "val")) != "restart" else "vertical merge starts")
                    content = []
                    for child in tc:
                        if child.tag == q(w, "p"):
                            value = paragraph_text(child)
                            if value:
                                content.append(value)
                        elif child.tag == q(w, "tbl"):
                            content.append(table_text(child, level + 1))
                    cell = " ".join(re.sub(r"\s+", " ", value).strip() for value in content if value.strip())
                    if merge:
                        cell = (cell + " [" + "; ".join(merge) + "]").strip()
                    cells.append(cell or "[blank]")
                lines.append(f"Row {row_no}: " + " | ".join(cells))
            lines.append("[End table]")
            return "\n".join(lines)

        root = parse_xml("word/document.xml")
        body = root.find(f".//{q(w, 'body')}")
        if body is None:
            raise ValueError(f"{label}, DOCX word/document.xml: missing document body")
        body_parts = []
        for child in body:
            if child.tag == q(w, "p"):
                value = paragraph_text(child)
                if value:
                    body_parts.append(value)
            elif child.tag == q(w, "tbl"):
                body_parts.append(table_text(child))
        body_text = re.sub(r"\n{3,}", "\n\n", "\n".join(body_parts)).strip()
        if not body_text:
            raise ValueError(f"{label}, DOCX word/document.xml: no visible text or tables")
        out.extend(_text_item(component, f"{label}, DOCX main text and tables", body_text))

        # Notes, comments, and headers/footers are separate visible document content.
        ancillary = [n for n in names if n in ("word/footnotes.xml", "word/endnotes.xml", "word/comments.xml") or
                     re.fullmatch(r"word/(?:header|footer)\d+\.xml", n)]
        for name in sorted(ancillary):
            root = parse_xml(name)
            chunks = [paragraph_text(p) for p in root.iter(q(w, "p"))]
            chunks = [x for x in chunks if x]
            if chunks:
                out.extend(_text_item(component, f"{label}, DOCX {PurePosixPath(name).name} visible text", "\n".join(chunks)))

        # Preserve chart labels and cached values, without exposing OOXML attributes.
        for name in sorted(n for n in names if n.startswith("word/charts/") and n.endswith(".xml")):
            root = parse_xml(name)
            vals = [el.text for el in root.iter() if isinstance(el.tag, str) and el.tag.split("}")[-1] in ("t", "v") and el.text]
            if vals:
                out.extend(_text_item(component, f"{label}, DOCX chart {PurePosixPath(name).name} labels and values", " | ".join(vals)))

        for name in sorted(n for n in names if n.startswith("word/media/")):
            try:
                out.extend(_rgb_image_parts(z.read(name), component, f"{label}, DOCX embedded image {name}"))
            except Exception as exc:
                raise ValueError(f"{label}: unreadable DOCX media {name}") from exc
        for name in sorted(n for n in names if n.startswith("word/embeddings/")):
            raw = z.read(name); ext = PurePosixPath(name).suffix.lower()
            if ext in (".xlsx", ".docx", ".pdf", ".zip", ".txt", ".csv", ".xml"):
                out.extend(_parse(raw, ext, component, f"{label}, embedded {name}", depth + 1))
            else:
                raise ValueError(f"{label}: unsupported DOCX embedded object {name}")
    return out


def _archive(data: bytes, component: str, label: str, depth: int) -> list[dict[str, Any]]:
    if depth > MAX_NESTING:
        raise ValueError(f"{label}: nested archive depth exceeds {MAX_NESTING}")
    out: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        members = [m for m in z.infolist() if not m.is_dir()]
        if not members:
            raise ValueError(f"{label}: empty archive")
        seen = set()
        for member in members:
            pp = PurePosixPath(member.filename)
            if pp.is_absolute() or ".." in pp.parts:
                raise ValueError(f"{label}: unsafe archive member path {member.filename!r}")
            norm = str(pp)
            if norm in seen:
                raise ValueError(f"{label}: duplicate archive member {norm!r}")
            seen.add(norm)
            raw = z.read(member)
            ext = pp.suffix.lower()
            if not ext and raw.startswith(b"PK\x03\x04"):
                ext = ".zip"
            out.extend(_parse(raw, ext, component, f"{label} > {norm}", depth + 1))
    return out


def _legacy_word(data: bytes, component: str, label: str) -> list[dict[str, Any]]:
    from bs4 import BeautifulSoup
    from urllib.parse import unquote, urlsplit
    if not data.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
        raise ValueError(f"{label}: invalid Word binary signature")
    with tempfile.TemporaryDirectory(prefix="metauro-word-") as tmp:
        root=Path(tmp).resolve()
        original=root/"supplement.doc"
        original.write_bytes(data)
        cp=subprocess.run(["/usr/bin/qlmanage","-p","-o",str(root),str(original)],capture_output=True,timeout=70)
        previews=list(root.rglob("Preview.html"))
        if cp.returncode or len(previews)!=1:
            raise ValueError(f"{label}: local Word preview unavailable")
        preview=previews[0]
        html=preview.read_bytes()
        soup=BeautifulSoup(html,"html.parser")
        rows=len(soup.select("table tr"))
        cells=len(soup.select("table td, table th"))
        if not soup.get_text(" ",strip=True) or re.search(r"\btable\s*[sS]?\d",soup.get_text(" ",strip=True),re.I) and not cells:
            raise ValueError(f"{label}: legacy Word table layout did not survive rendering")
        parts=_html_text(html,component,f"{label}, original Word layout with {rows} table rows and {cells} cells")
        for index,image in enumerate(soup.select("img[src]"),1):
            url=image["src"]
            if url.startswith("data:image/") and ";base64," in url:
                image_bytes=base64.b64decode(url.split(";base64,",1)[1],validate=True)
            else:
                target=(preview.parent/unquote(urlsplit(url).path)).resolve()
                if urlsplit(url).scheme or not target.is_relative_to(root) or not target.is_file():
                    raise ValueError(f"{label}: Word preview image missing")
                image_bytes=target.read_bytes()
            locator = f"{label}, Word image {index}"
            if image_bytes.startswith(b"%PDF-"):
                parts.extend(_pdf_data(image_bytes, component, locator, all_slide_pages=True))
            else:
                parts.extend(_rgb_image_parts(image_bytes, component, locator))
        return parts


def _parse(data: bytes, ext: str, component: str, label: str, depth: int = 0) -> list[dict[str, Any]]:
    if depth > MAX_NESTING:
        raise ValueError(f"{label}: nested source depth exceeds {MAX_NESTING}")
    ext = ext.lower()
    if data.startswith(b"%PDF-") or ext == ".pdf":
        return _pdf_data(data, component, label)
    if data.startswith(b"PK\x03\x04"):
        if ext in (".docx", ".docm"):
            return _docx(data, component, label, depth)
        if ext in (".xlsx", ".xlsm"):
            return _spreadsheet(data, component, label, depth)
        return _archive(data, component, label, depth)
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".bmp", ".webp") or data.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8")):
        return _rgb_image_parts(data, component, label)
    if ext in (".xml", ".jats") or data.lstrip().startswith(b"<?xml"):
        return _xml_text(data, component, label)
    if ext in (".html", ".htm", ".xhtml") or data.lstrip().lower().startswith((b"<!doctype html", b"<html")):
        return _html_text(data, component, label)
    if ext in (".txt", ".text", ".md", ".csv", ".tsv", ".json", ".bib", ".ris") or (not ext and b"\x00" not in data[:4096]):
        text = data.decode("utf-8-sig", "replace")
        parts = _text_item(component, label, text)
        replacements = text.count("\ufffd")
        if replacements:
            parts.insert(0, {"type": "input_text", "text": f"COMPONENT ID {component} | {label}: encoding note: {replacements} replacement characters; bytes were not discarded."})
        return parts
    if ext == ".xls":
        raise RuntimeError(f"{label}: legacy .xls requires a local XLS reader; no conversion attempted")
    if ext==".doc":
        return _legacy_word(data,component,label)
    if ext==".rtf":
        raise RuntimeError(f"{label}: RTF requires local layout-preserving conversion")
    raise ValueError(f"{label}: unsupported or unreadable format {ext or '(no extension)'}; refusing to skip content")


def parts(source_file: str | Path, component_name: str) -> list[dict[str, Any]]:
    """Render a local component into Responses API input_text/input_image items.

    PDF pages with ordinary narrative text are text-only. Scanned/sparse pages receive
    local Tesseract OCR and a visual; tables, figures, and complex layouts are rendered
    with their page text and locator.
    """
    path = Path(source_file)
    if not path.is_file():
        raise FileNotFoundError(path)
    if path.name.endswith("-slides.pdf") and (path.parent/"slide_layout_audit.json").is_file():
        import json
        audit=json.loads((path.parent/"slide_layout_audit.json").read_text())
        data=path.read_bytes()
        if hashlib.sha256(data).hexdigest()!=audit["rendered_sha256"]:
            raise ValueError("Slide representation changed")
        return _pdf_data(data,str(component_name),path.name,all_slide_pages=True)
    return _parse(path.read_bytes(), path.suffix.lower(), str(component_name), path.name)
