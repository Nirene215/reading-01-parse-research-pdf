#!/usr/bin/env python3
"""Evidence-preserving native PDF extraction. See SKILL.md for review requirements.

Coordinates are PDF points, x rightward/y downward in the page's displayed crop.
Text reconstruction is heuristic; native glyphs and their boxes remain available.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import sys
from typing import Any

VERSION = "1.0.0"


def _median(values, default=10.0):
    values = list(values)
    return statistics.median(values) if values else default


def _box(items):
    items = list(items)
    return [round(min(x["x0"] for x in items), 3),
            round(min(x["top"] for x in items), 3),
            round(max(x["x1"] for x in items), 3),
            round(max(x["bottom"] for x in items), 3)]


def _inside(char, box):
    x = (char["x0"] + char["x1"]) / 2
    y = (char["top"] + char["bottom"]) / 2
    return box[0] <= x < box[2] and box[1] <= y < box[3]


def _glyph(char):
    return {"text": char.get("text", ""),
            "bbox": [round(float(char[k]), 3) for k in ("x0", "top", "x1", "bottom")],
            "font": char.get("fontname"), "size": round(float(char.get("size", 0)), 3),
            "upright": bool(char.get("upright", True))}


def _join_words(words):
    # Spaces inferred only at geometric word boundaries. The glyph array is exact.
    out = []
    previous = None
    for word in sorted(words, key=lambda w: w["x0"]):
        text = word.get("text", "")
        if previous is not None:
            gap = word["x0"] - previous["x1"]
            prev_text = previous.get("text", "")
            cjk = (prev_text and text and
                   "\u2e80" <= prev_text[-1] <= "\uffef" and
                   "\u2e80" <= text[0] <= "\uffef")
            if gap > 0.7 and not (cjk and gap < 3):
                out.append(" ")
        out.append(text)
        previous = word
    return "".join(out)


def _lines(words):
    """Group words by baseline, then split large horizontal gaps into segments."""
    rows = []
    for word in sorted(words, key=lambda w: (w["top"], w["x0"])):
        # Superscripts usually belong with their baseline; allow modest top shifts.
        height = max(1, word["bottom"] - word["top"])
        candidates = [r for r in rows[-5:]
                      if abs(r["top"] - word["top"]) <= max(2.5, height * .3)]
        if candidates:
            row = min(candidates, key=lambda r: abs(r["top"] - word["top"]))
            row["words"].append(word)
            row["top"] = _median(w["top"] for w in row["words"])
        else:
            rows.append({"top": word["top"], "words": [word]})
    result = []
    for row_id, row in enumerate(sorted(rows, key=lambda r: r["top"])):
        row_height = _median(w["bottom"] - w["top"] for w in row["words"])
        parts = []
        for word in sorted(row["words"], key=lambda w: w["x0"]):
            # A line gap large enough to be a gutter (or an uncertain column split).
            if parts and word["x0"] - parts[-1][-1]["x1"] > max(20, row_height * 1.8):
                parts.append([])
            if not parts:
                parts.append([])
            parts[-1].append(word)
        for part in parts:
            chars = [c for w in part for c in w.get("chars", [])]
            box = _box(part)
            result.append({"x0": box[0], "top": box[1], "x1": box[2], "bottom": box[3],
                           "text": _join_words(part), "words": part, "chars": chars,
                           "row": row_id, "size": _median(c.get("size", 10) for c in chars)})
    return result


def _gutters(lines, width):
    """Require repeated simultaneous left/right lines before claiming columns."""
    rows = {}
    for line in lines:
        rows.setdefault(line["row"], []).append(line)
    candidates = []
    for row, segments in rows.items():
        segments.sort(key=lambda x: x["x0"])
        for left, right in zip(segments, segments[1:]):
            lo, hi = left["x1"], right["x0"]
            if (hi - lo >= 18 and left["x1"] - left["x0"] > width * .12
                    and right["x1"] - right["x0"] > width * .12
                    and .2 * width < (lo + hi) / 2 < .8 * width):
                candidates.append({"lo": lo, "hi": hi, "row": row})
    clusters = []
    for candidate in candidates:
        center = (candidate["lo"] + candidate["hi"]) / 2
        matches = [c for c in clusters if abs(c["center"] - center) < width * .07]
        if matches:
            cluster = min(matches, key=lambda c: abs(c["center"] - center))
            cluster["samples"].append(candidate)
            cluster["center"] = _median((s["lo"] + s["hi"]) / 2 for s in cluster["samples"])
        else:
            clusters.append({"center": center, "samples": [candidate]})
    minimum = max(2, math.ceil(len(rows) * .12))
    good = []
    for cluster in clusters:
        samples = cluster["samples"]
        count = len({s["row"] for s in samples})
        if count >= minimum:
            # Intersection-like quantiles avoid a long line dragging the gutter.
            lo, hi = _median(s["lo"] for s in samples), _median(s["hi"] for s in samples)
            if hi - lo >= 12:
                good.append({"x": round((lo + hi) / 2, 3), "left": round(lo, 3),
                             "right": round(hi, 3), "supporting_rows": count})
    return sorted(good, key=lambda g: g["x"])


def _order(units, gutters, page_height=None, split_whitespace=True):
    """Spanning objects divide horizontal bands; columns are read within each band."""
    if not gutters:
        return sorted(units, key=lambda b: (b["top"], b["x0"])), []
    if split_whitespace and units:
        # A lower single-column section need not cross the old column gutter.
        # Split only at large whitespace spanning *all* occupied columns; ordinary
        # paragraph gaps or a short left column do not create such a gap.
        typical_height = _median(u["bottom"] - u["top"] for u in units if "words" in u)
        threshold = max(36, typical_height * 4, (page_height or 0) * .065)
        regions = []
        active = []
        bottom = None
        for unit in sorted(units, key=lambda u: (u["top"], u["x0"])):
            if bottom is not None and unit["top"] - bottom > threshold:
                regions.append(active)
                active = []
                bottom = None
            active.append(unit)
            bottom = unit["bottom"] if bottom is None else max(bottom, unit["bottom"])
        if active:
            regions.append(active)
        if len(regions) > 1:
            ordered = []
            bands = []
            offset = 0
            for region_index, region in enumerate(regions):
                items, local_bands = _order(region, gutters, page_height, split_whitespace=False)
                for item in items:
                    item["region"] = region_index
                    item["band"] = item.get("band", 0) + offset
                for band in local_bands:
                    band["index"] += offset
                    band["region"] = region_index
                    bands.append(band)
                ordered.extend(items)
                offset = max(item.get("band", 0) for item in items) + 1
            return ordered, bands
    xs = [g["x"] for g in gutters]
    spans = [u for u in units if any(u["x0"] < x - 2 and u["x1"] > x + 2 for x in xs)]
    spans.sort(key=lambda u: (u["top"], u["x0"]))
    # Spanning lines can overlap (superscript/formula); do not reorder the same unit twice.
    pending = [u for u in units if u not in spans]
    ordered = []
    bands = []

    def emit_band(items):
        if not items:
            return
        band_index = len(bands)
        for column in range(len(xs) + 1):
            column_items = [u for u in items
                            if sum((u["x0"] + u["x1"]) / 2 > x for x in xs) == column]
            for item in sorted(column_items, key=lambda u: (u["top"], u["x0"])):
                item["column"] = column + 1
                item["band"] = band_index
                ordered.append(item)
        bands.append({"index": band_index, "top": min(u["top"] for u in items),
                      "bottom": max(u["bottom"] for u in items)})

    for span in spans:
        before = [u for u in pending if (u["top"] + u["bottom"]) / 2 <
                  (span["top"] + span["bottom"]) / 2]
        emit_band(before)
        pending = [u for u in pending if u not in before]
        span["column"] = "spanning"
        span["band"] = len(bands)
        ordered.append(span)
    emit_band(pending)
    return ordered, bands


def _classify(line, body_size, page_number, height):
    text = line.get("text", "").strip()
    size = line.get("size", body_size)
    if re.match(r"^(?:fig(?:ure)?\.?|table|图|表)\s*[\dIVX一二三四五六七八九十]", text, re.I):
        return "caption", "caption_candidate"
    if re.match(r"^(?:references|bibliography|参考文献)\s*$", text, re.I):
        return "heading", "references_heading"
    if line["top"] > height * .75 and size < body_size * .83:
        return "footnote", "footnote_candidate"
    if size >= body_size * 1.23 and text:
        return "heading", "title_candidate" if page_number == 1 and line["top"] < height * .35 else "section_heading_candidate"
    if re.match(r"^(?:\d+(?:\.\d+){0,4}\.?|[IVX]+\.)\s+\S", text) and len(text) < 140:
        return "heading", "numbered_heading_candidate"
    if re.match(r"^\[\d+\]\s*\S", text):
        return "reference", "reference_entry_candidate"
    if re.search(r"[=∑∫√±≤≥]", text) and re.search(r"\(\s*\d+[a-z]?\s*\)\s*$", text):
        return "equation", "numbered_equation_candidate"
    return "paragraph", None


def _line_block(line, page_number, body_size, height):
    kind, candidate = _classify(line, body_size, page_number, height)
    return {"type": kind, "candidate": candidate, "text": line["text"],
            "bbox": [line[k] for k in ("x0", "top", "x1", "bottom")],
            "glyphs": [_glyph(c) for c in line["chars"]],
            "method": "native_glyphs_geometric_line",
            "text_basis": "native_glyphs_with_inferred_spaces",
            "confidence": "heuristic", "uncertainties": [],
            "column": line.get("column", 1), "band": line.get("band", 0),
            "region": line.get("region", 0),
            "font_size_median": round(line.get("size", body_size), 3)}


def _merge_lines(blocks, body_size):
    result = []
    for block in blocks:
        previous = result[-1] if result else None
        if (previous and previous["type"] == block["type"] == "paragraph"
                and previous.get("column") == block.get("column")
                and previous.get("band") == block.get("band")
                and -1 <= block["bbox"][1] - previous["bbox"][3] <= body_size * .65
                and abs(block["bbox"][0] - previous["bbox"][0]) < body_size * 1.5
                and abs(block["font_size_median"] - previous["font_size_median"]) < 1):
            previous.setdefault("line_bboxes", [previous["bbox"][:]]).append(block["bbox"][:])
            previous["text"] += "\n" + block["text"]
            previous["glyphs"].extend(block["glyphs"])
            previous["bbox"] = [min(previous["bbox"][0], block["bbox"][0]),
                                  min(previous["bbox"][1], block["bbox"][1]),
                                  max(previous["bbox"][2], block["bbox"][2]),
                                  max(previous["bbox"][3], block["bbox"][3])]
        else:
            result.append(block)
    return result


def _tables(page):
    found = []
    warnings = []
    try:
        candidates = page.find_tables()
    except Exception as exc:
        return [], ["table_detection_failed: " + type(exc).__name__ + ": " + str(exc)[:300]]
    for table in candidates:
        if len(table.rows) < 2 or max((len(r.cells) for r in table.rows), default=0) < 2:
            continue
        cells = []
        extracted_rows = []
        for r, row in enumerate(table.rows):
            extracted_row = []
            for c, box in enumerate(row.cells):
                if box is None:
                    cells.append({"row": r, "column": c, "bbox": None, "text": None,
                                  "status": "no_separate_cell_geometry",
                                  "uncertainties": ["May be a merged continuation; no rowspan/colspan inferred."]})
                    extracted_row.append(None)
                    continue
                glyphs = [ch for ch in page.chars if _inside(ch, box)]
                # Local extraction keeps line breaks without guessing scientific values.
                local = page.crop(box)
                text = local.extract_text(x_tolerance=2, y_tolerance=3) or ""
                cells.append({"row": r, "column": c, "bbox": [round(float(v), 3) for v in box],
                              "text": text, "glyphs": [_glyph(ch) for ch in glyphs],
                              "status": "extracted", "uncertainties": []})
                extracted_row.append(text)
            extracted_rows.append(extracted_row)
        box = [round(float(v), 3) for v in table.bbox]
        found.append({"type": "table", "bbox": box, "rows": extracted_rows, "cells": cells,
                      "text": "\n".join(" | ".join(v if v is not None else "[merged/absent cell]" for v in row)
                                        for row in extracted_rows),
                      "method": "pdfplumber_ruled_table_geometry", "confidence": "heuristic",
                      "uncertainties": ["Ruled-table detection only; merged cells and headers need visual review.",
                                          "Cross-page continuation is not automatically merged."]})
    return found, warnings


def _page_labels(path, password):
    try:
        from pypdf import PdfReader
        reader = PdfReader(path)
        if reader.is_encrypted and password:
            reader.decrypt(password)
        return reader.page_labels
    except Exception:
        return []


def _parse_pages(pages, total, maximum):
    if pages is None or pages == "":
        selected = list(range(1, min(total, maximum) + 1))
    elif isinstance(pages, str):
        selected = []
        for part in pages.split(","):
            if "-" in part:
                a, b = map(int, part.strip().split("-", 1))
                if b < a:
                    raise ValueError("Reversed page range: " + part)
                selected.extend(range(a, b + 1))
            else:
                selected.append(int(part.strip()))
        selected = sorted(set(selected))
    else:
        selected = sorted(set(int(x) for x in pages))
    if not selected or any(p < 1 or p > total for p in selected):
        raise ValueError("Pages must be physical 1-based page numbers within 1..%d" % total)
    if len(selected) > maximum:
        raise ValueError("Selected page count exceeds max_pages=%d; select a smaller range." % maximum)
    return selected


def _repeat_margins(pages):
    frequencies = {}
    for page in pages:
        for block in page["blocks"]:
            box = block["bbox"]
            if block["type"] in ("table", "image"):
                continue
            if box[3] < page["height"] * .12 or box[1] > page["height"] * .90:
                key = re.sub(r"\d+", "#", re.sub(r"\s+", " ", block["text"].strip()))
                if key:
                    frequencies.setdefault(key, []).append({
                        "page": page["page"], "center": (box[1] + box[3]) / (2 * page["height"]),
                        "size": block.get("font_size_median", 0)})
    threshold = max(2, math.ceil(len(pages) * .5))
    for page in pages:
        for block in page["blocks"]:
            box = block["bbox"]
            key = re.sub(r"\d+", "#", re.sub(r"\s+", " ", block.get("text", "").strip()))
            center = (box[1] + box[3]) / (2 * page["height"])
            size = block.get("font_size_median", 0)
            matching_pages = {entry["page"] for entry in frequencies.get(key, [])
                              if abs(entry["center"] - center) < .012
                              and abs(entry["size"] - size) <= max(1, size * .15)}
            repeated = len(matching_pages) >= threshold
            page_number = bool(re.fullmatch(r"(?:page\s*)?[-–]?\s*\d+\s*[-–]?", block.get("text", "").strip(), re.I))
            if block["type"] not in ("table", "image"):
                if repeated and box[3] < page["height"] * .12:
                    block["type"] = "header"
                    block["method"] += "+repeated_margin"
                elif box[1] > page["height"] * .90 and (repeated or page_number):
                    block["type"] = "footer"
                    block["method"] += "+margin_pattern"
        page["reading_order"] = [b["id"] for b in page["blocks"]]
        page["main_reading_order"] = [b["id"] for b in page["blocks"] if b["type"] not in ("header", "footer")]
        page["margin_blocks"] = [b["id"] for b in page["blocks"] if b["type"] in ("header", "footer")]


def _write_outputs(document, output_dir):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "document.json"
    md_path = output_dir / "document.md"
    json_path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# PDF extraction", "", "Status: " + document["status"], "",
             "Input SHA-256: `" + (document.get("input", {}).get("sha256") or "unavailable") + "`", "",
             "Coordinates: PDF points in pdfplumber's page frame (see page.crop_bbox), x rightward / y downward. Physical pages are 1-based.", "",
             "Text spaces, paragraph boundaries and reading order are reconstructed; native glyphs are retained in document.json.", ""]
    for issue in document.get("uncertainties", []):
        lines.append("- " + issue)
    for error in document.get("errors", []):
        lines.append("- ERROR: " + error)
    for page in document.get("pages", []):
        lines.extend(["", "## Page %d (label %s)" % (page["page"], page.get("page_label")), "",
                      "Status: " + page["status"], ""])
        for issue in page.get("uncertainties", []):
            lines.append("- " + issue)
        if page.get("preview"):
            lines.extend(["", "![Page preview](" + page["preview"] + ")", ""])
        for block in page["blocks"]:
            lines.extend(["", "### %s · %s" % (block["id"], block["type"]), "",
                          "bbox: `" + str(block["bbox"]) + "` · method: `" + block["method"] + "`", ""])
            if block["type"] == "table":
                lines.extend(["```text", block["text"], "```", "",
                              "Cell geometry and null/merged cells: see document.json."])
            elif block["type"] == "image":
                lines.append("[Image region; no scientific interpretation or image OCR inferred.]")
            else:
                # Fenced text preserves line boundaries and literal math/special characters.
                fence = "`" * max(3, max((len(x) for x in re.findall(r"`+", block["text"])), default=0) + 1)
                lines.extend([fence + "text", block["text"], fence])
            for issue in block.get("uncertainties", []):
                lines.append("- " + issue)
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def parse_pdf(path, output_dir, pages=None, password=None, render=False, max_pages=100, ocr=False):
    """Extract a native PDF; always write diagnostic JSON/Markdown for handled errors.

    pages: physical 1-based integer list or a string such as '1-3,5'.
    status: success (native extraction completed), partial, or failed. Success does
    not mean layout has been visually verified. Image-only pages remain partial.
    """
    source = Path(path).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    if source in (destination / "document.json", destination / "document.md"):
        raise ValueError("Output must not replace the source file")
    destination.mkdir(parents=True, exist_ok=True)
    document = {"schema_version": "1.0", "parser_version": VERSION,
                "input": {"path": str(source), "sha256": None},
                "status": "failed", "pages": [], "errors": [],
                "uncertainties": ["Reading order and structure labels are geometric candidates requiring visual review.",
                                  "Formula glyphs are retained; no LaTeX or scientific interpretation is invented.",
                                  "Paragraph line breaks are retained; hyphenated lines are not automatically joined."],
                "coordinate_system": {"unit": "PDF point (1/72 inch)", "origin": "pdfplumber page frame; see each page.crop_bbox for bounds/offset, not normalized to zero",
                                      "x_direction": "right", "y_direction": "down", "page_index_base": 1},
                "change_records": ["Read source only; no source PDF modifications.",
                                   "Inferred spaces, geometric line/paragraph grouping and reading order."]}
    try:
        if not source.is_file():
            raise FileNotFoundError("Input PDF does not exist: " + str(source))
        hasher = hashlib.sha256()
        with source.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                hasher.update(chunk)
        document["input"]["sha256"] = hasher.hexdigest()
        # Save an honest checkpoint before potentially expensive page processing.
        document["status"] = "partial"
        _write_outputs(document, destination)
        if max_pages < 1:
            raise ValueError("max_pages must be positive")
        try:
            import pdfplumber
        except ImportError as exc:
            raise RuntimeError("Missing pdfplumber. Install the declared requirements before parsing.") from exc
        document["engine"] = {"name": "pdfplumber", "version": pdfplumber.__version__}
        labels = _page_labels(source, password)
        with pdfplumber.open(source, password=password) as pdf:
            total = len(pdf.pages)
            document["input"]["total_pages"] = total
            selected = _parse_pages(pages, total, max_pages)
            document["input"]["selected_pages"] = selected
            document["input"]["omitted_pages"] = [p for p in range(1, total + 1) if p not in selected]
            if document["input"]["omitted_pages"]:
                document["uncertainties"].append("Only selected pages were parsed; omitted pages are listed in input.omitted_pages.")
            for number in selected:
                page = pdf.pages[number - 1]
                result = {"page": number, "page_label": labels[number - 1] if len(labels) >= number else str(number),
                          "width": float(page.width), "height": float(page.height),
                          "crop_bbox": [float(v) for v in page.bbox], "rotation": page.rotation,
                          "status": "success", "blocks": [], "reading_order": [], "uncertainties": []}
                document["pages"].append(result)
                try:
                    native_chars = list(page.chars)
                    result["native_glyph_count"] = len(native_chars)
                    # Save the raw audit before optional table/layout operations can fail.
                    result["native_glyphs"] = [_glyph(c) for c in native_chars]
                    if not native_chars or not any(c.get("text", "").strip() for c in native_chars):
                        result["status"] = "partial"
                        result["input_kind"] = "image_only_candidate" if page.images else "empty_or_vector_only"
                        result["uncertainties"].append("no_text_layer: no usable native text; inspect the rendered page and use an OCR-capable tool if needed.")
                    else:
                        result["input_kind"] = "native_text"
                    if any(not c.get("upright", True) for c in native_chars):
                        result["uncertainties"].append("Rotated/vertical glyphs detected; reading order requires manual review.")
                        result["status"] = "partial"
                    suspect = [c for c in native_chars if "\ufffd" in c.get("text", "") or "(cid:" in c.get("text", "")]
                    if suspect:
                        result["uncertainties"].append("unmapped_glyphs: %d glyphs contain replacement/CID strings; consult preview." % len(suspect))
                        result["status"] = "partial"
                    table_blocks, warnings = _tables(page)
                    result["uncertainties"].extend(warnings)
                    if warnings:
                        result["status"] = "partial"
                    table_boxes = [b["bbox"] for b in table_blocks]
                    words = page.extract_words(x_tolerance=2, y_tolerance=3, keep_blank_chars=False,
                                               use_text_flow=False, expand_ligatures=False, return_chars=True)
                    remaining_words = []
                    for word in words:
                        chars = [c for c in word.get("chars", []) if not any(_inside(c, box) for box in table_boxes)]
                        if not chars:
                            continue
                        if len(chars) != len(word.get("chars", [])):
                            word = dict(word, chars=chars, text="".join(c.get("text", "") for c in chars))
                            word.update(dict(zip(("x0", "top", "x1", "bottom"), _box(chars))))
                        remaining_words.append(word)
                    lines = _lines(remaining_words)
                    body_size = _median(c.get("size", 10) for c in native_chars if c.get("text", "").strip())
                    result["body_font_size_median"] = round(body_size, 3)
                    gutters = _gutters(lines, float(page.width))
                    result["layout"] = {"column_count_candidate": len(gutters) + 1, "gutters": gutters,
                                        "method": "repeated_line_gaps_then_global_whitespace_regions_then_spanning_bands",
                                        "large_whitespace_threshold": round(max(36, _median(
                                            line["bottom"] - line["top"] for line in lines) * 4,
                                            float(page.height) * .065), 3)}
                    units = lines[:]
                    for block in table_blocks:
                        units.append(dict(block, **dict(zip(("x0", "top", "x1", "bottom"), block["bbox"]))))
                    for image in page.images:
                        box = [round(float(image[k]), 3) for k in ("x0", "top", "x1", "bottom")]
                        units.append({"type": "image", "bbox": box, "text": "", "name": image.get("name"),
                                      "source_dimensions": list(image["srcsize"]) if image.get("srcsize") else None, "method": "pdf_image_object_bbox",
                                      "confidence": "native_geometry", "uncertainties": ["Image contents not transcribed."],
                                      **dict(zip(("x0", "top", "x1", "bottom"), box))})
                    ordered, bands = _order(units, gutters, float(page.height))
                    result["layout"]["bands"] = bands
                    blocks = []
                    for unit in ordered:
                        if unit.get("type") in ("table", "image"):
                            blocks.append({k: v for k, v in unit.items() if k not in ("x0", "top", "x1", "bottom")})
                        else:
                            blocks.append(_line_block(unit, number, body_size, float(page.height)))
                    blocks = _merge_lines(blocks, body_size)
                    for index, block in enumerate(blocks, 1):
                        block["id"] = "p%04d-b%04d" % (number, index)
                        block["page"] = number
                        block["page_label"] = result["page_label"]
                        block["source_sha256"] = document["input"]["sha256"]
                    result["blocks"] = blocks
                    if render or result["status"] == "partial":
                        try:
                            preview_dir = destination / "previews"
                            preview_dir.mkdir(exist_ok=True)
                            preview = preview_dir / ("page-%04d.png" % number)
                            page.to_image(resolution=110, antialias=True).save(str(preview))
                            result["preview"] = preview.relative_to(destination).as_posix()
                        except Exception as exc:
                            result["uncertainties"].append("preview_failed: " + type(exc).__name__ + ": " + str(exc)[:300])
                            result["status"] = "partial"
                    if ocr:
                        result["ocr"] = {"requested": True, "performed": False, "tesseract_executable": shutil.which("tesseract"),
                                         "reason": "This parser preserves native text; OCR requires a separately reviewed OCR tool. No text has been guessed."}
                        result["uncertainties"].append("OCR was requested but not performed; inspect preview and use an available OCR tool, retaining engine/language/boxes.")
                        result["status"] = "partial"
                except Exception as exc:
                    result["status"] = "partial"
                    result["uncertainties"].append("page_parse_failed: " + type(exc).__name__ + ": " + str(exc)[:500])
                if len(document["pages"]) == 1 or len(document["pages"]) % 5 == 0:
                    _write_outputs(document, destination)
            _repeat_margins(document["pages"])
            document["status"] = "partial" if any(p["status"] != "success" for p in document["pages"]) else "success"
            if pages is None and total > max_pages:
                document["status"] = "partial"
                document["uncertainties"].append("Document exceeds max_pages; an honest partial extraction was saved. Continue with another --pages range.")
    except Exception as exc:
        document["errors"].append(type(exc).__name__ + ": " + str(exc)[:700])
        document["status"] = "partial" if document["pages"] else "failed"
    _write_outputs(document, destination)
    return document


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Actual input PDF path")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--pages", help="Physical 1-based pages, e.g. 1-3,5")
    parser.add_argument("--password-env", help="Environment variable holding password; never logged")
    parser.add_argument("--max-pages", type=int, default=100)
    parser.add_argument("--render", action="store_true", help="Save real page PNG previews")
    parser.add_argument("--ocr", action="store_true", help="Flag OCR request; this native parser does not run OCR")
    args = parser.parse_args(argv)
    password = None
    if args.password_env:
        password = os.environ.get(args.password_env)
        if password is None:
            parser.error("Password environment variable is not set")
    result = parse_pdf(args.input, args.output_dir, pages=args.pages, password=password,
                       render=args.render, max_pages=args.max_pages, ocr=args.ocr)
    summary = {"status": result["status"], "pages_extracted": len(result["pages"]),
               "document": str(Path(args.output_dir).resolve() / "document.json"),
               "errors": result["errors"]}
    print(json.dumps(summary, ensure_ascii=False))
    return 2 if result["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
