#!/usr/bin/env python3
"""
pdf2html.py - turn a PDF into *reflowable, semantic* HTML for Calibre / Kindle.

Unlike pdf2htmlEX (which absolutely positions every glyph to mimic the page),
this rebuilds the document structure:

  * real <p> paragraphs - lines are re-joined, hyphenated words are repaired,
    paragraphs that continue across page breaks are stitched back together
  * <h1>/<h2>/<h3> headings from font sizes and/or the PDF's bookmarks,
    with class="chapter" on chapter headings so Calibre splits & builds a TOC
  * running headers, footers and page numbers are removed
  * italics / bold / superscripts preserved, footnotes kept as small text
  * images extracted to a side folder
  * no fixed positions, fonts or sizes - the Kindle controls the layout

Usage:
  python3 pdf2html.py book.pdf                  # -> book.html + book_files/
  python3 pdf2html.py book.pdf --epub --azw3    # also run Calibre's ebook-convert
  python3 pdf2html.py book.pdf --skip-pages 1-4 # drop cover / printed TOC pages

Needs: pip install pymupdf
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import hashlib
import html
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field

try:
    import fitz  # PyMuPDF
except ImportError:
    sys.exit("PyMuPDF is required:  pip install pymupdf")

LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi",
             "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
PAGE_NUM_RE = re.compile(r"^\W*(?:page\s+)?(\d{1,4}|[ivxlcdm]{1,7})(?:\s+of\s+\d+)?\W*$", re.I)
CHAPTER_RE = re.compile(r"^\s*(chapter|part|book|prologue|epilogue|introduction|preface|"
                        r"foreword|afterword|appendix|acknowledg|contents)\b", re.I)
MATH_FONT_RE = re.compile(r"^(?:[A-Z]{6}\+)?(cm(mi|sy|ex|bsy|mib)|msam|msbm|eu[frsx]|lasy|rsfs|stmary|wasy|"
                          r"esint|txsy|pxsy)|math|symbol|mt ?extra|stix|dingbat|wingding", re.I)
STARTS_HEADING_RE = re.compile(r"\s*(\d+\.\s|(part|appendix|chapter|book)\s+[ivxlc\d]+\b)", re.I)
LABEL_RE = re.compile(r"^(chapter|part|book|section)\s+([0-9]+|[ivxlcdm]+|[a-z]+)\.?$", re.I)
WORD_RE = re.compile(r"[A-Za-z\u00C0-\u024F]+(?:-[A-Za-z\u00C0-\u024F]+)*")


# --------------------------------------------------------------------------- model
@dataclass
class Run:
    text: str
    size: float
    bold: bool = False
    italic: bool = False
    sup: bool = False
    page: int = -1
    link: str | None = None       # footnote id (on a marker in the text)

    def style(self):
        return (self.bold, self.italic, self.sup)


@dataclass
class Line:
    runs: list
    x0: float
    y0: float
    x1: float
    y1: float
    page: int

    @property
    def text(self):
        return "".join(r.text for r in self.runs)

    @property
    def size(self):
        return dominant_size(self.runs)


@dataclass
class Para:
    kind: str                     # "p" | "h" | "img" | "note"
    page: int
    runs: list = field(default_factory=list)
    lines: list = field(default_factory=list)
    level: int = 0
    chapter: bool = False
    indented: bool = False
    hanging: bool = False         # bibliography/index style: first line out, rest indented
    centered: bool = False
    page_start: bool = False      # first text paragraph on its page
    block_start: bool = False     # first paragraph of a PDF text block
    img: str | None = None
    heading_parts: list = field(default_factory=list)

    @property
    def text(self):
        return "".join(r.text for r in self.runs).strip()

    @property
    def size(self):
        return dominant_size(self.runs)

    @property
    def all_bold(self):
        rs = [r for r in self.runs if r.text.strip()]
        return bool(rs) and all(r.bold for r in rs)


def dominant_size(runs):
    c = collections.Counter()
    for r in runs:
        n = len(r.text.strip())
        if n:
            c[round(r.size * 2) / 2] += n
    return c.most_common(1)[0][0] if c else 0.0


def clean(t):
    for k, v in LIGATURES.items():
        t = t.replace(k, v)
    t = re.sub(r"[\u2000-\u200a\u202f\u205f]", " ", t)
    # glyphs without any Unicode mapping come out as U+FFFD, drawn as boxes by e-readers
    t = t.replace("\ufffd", "")
    return CTRL_RE.sub("", t).replace("\t", " ")



def image_flips(transform):
    """(flip_x, flip_y) needed to show a stored image the way the page draws it.

    PyMuPDF gives the image's transform in top-down page coordinates, where an upright image
    has a > 0 and d > 0; a negative a/d means the PDF stores it mirrored and flips it on display.
    Rotated (non axis-aligned) placements are left alone.
    """
    if not transform:
        return (False, False)
    a, b, c, d = transform[:4]
    if abs(b) > 1e-3 or abs(c) > 1e-3:
        return (False, False)
    return (a < 0, d < 0)


def reorient_image(data, ext, flip_x, flip_y):
    """Flip encoded image bytes; returns (bytes, ext)."""
    pix = fitz.Pixmap(data)
    if pix.n - pix.alpha >= 4 or pix.colorspace is None or pix.colorspace.n not in (1, 3):
        pix = fitz.Pixmap(fitz.csRGB, pix)
    n, w, h, stride = pix.n, pix.width, pix.height, pix.stride
    src = pix.samples
    rows = [src[y * stride:y * stride + w * n] for y in range(h)]
    if flip_y:
        rows.reverse()
    if flip_x:
        rows = [b"".join(r[i:i + n] for i in range(len(r) - n, -1, -n)) for r in rows]
    out = fitz.Pixmap(pix.colorspace, w, h, b"".join(rows), bool(pix.alpha))
    if ext in ("jpg", "jpeg") and not pix.alpha:
        return out.tobytes("jpeg", jpg_quality=92), "jpeg"
    return out.tobytes("png"), "png"

def is_terminal(t):
    """Does this text end a sentence (so a paragraph could legitimately end here)?"""
    t = t.rstrip()
    if not t:
        return True
    core = t.rstrip("\"”’')»]")
    if not core:
        return True
    if core != t and core[-1].isalnum():
        return True
    return core[-1] in ".!?…:;"


def parse_ranges(spec, n):
    pages = set()
    if not spec:
        return pages
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            pages.update(range(int(a), int(b or n) + 1))
        elif part:
            pages.add(int(part))
    return {p - 1 for p in pages}


# --------------------------------------------------------------------------- extraction
def extract_page(page, pno, keep_order=False, figures=True):
    """Return a list of ('text', [Line]) / ('img', dict) items in reading order."""
    flags = fitz.TEXT_PRESERVE_IMAGES | fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP
    d = page.get_text("dict", flags=flags)
    items = []
    for b in d["blocks"]:
        if b["type"] == 1:
            items.append(("img", b))
            continue
        lines = []
        for l in b["lines"]:
            dx, dy = l["dir"]
            if abs(dy) > 0.1 or dx < 0:          # rotated / vertical text: skip
                continue
            runs = []
            for s in l["spans"]:
                t = clean(s["text"])
                if MATH_FONT_RE.search(s["font"]):
                    # math/symbol fonts put unmapped glyphs in the private-use area (boxes on an
                    # e-reader); text fonts may use it for ligatures, so only strip it here
                    t = re.sub("[\ue000-\uf8ff]", "", t)
                if not t:
                    continue
                font = s["font"].lower()
                fl = s["flags"]
                runs.append(Run(
                    t, s["size"],
                    bold=bool(fl & 16) or any(w in font for w in ("bold", "black", "heavy", "semibold", "demi")),
                    italic=bool(fl & 2) or "italic" in font or "oblique" in font,
                    sup=bool(fl & 1), page=pno,
                ))
            # small raised digits = footnote markers (some PDFs don't flag them as superscript)
            dom = dominant_size(runs) if runs else 0
            for r in runs:
                if r.text.strip().isdigit() and len(r.text.strip()) <= 3 and r.size < 0.75 * dom:
                    r.sup = True
            if runs and "".join(r.text for r in runs).strip():
                x0, y0, x1, y1 = l["bbox"]
                lines.append(Line(runs, x0, y0, x1, y1, pno))
        lines = merge_same_baseline(lines)
        if lines:
            items.append(("text", lines))
    if figures:
        items = add_vector_figures(page, items)
    if not keep_order and not is_multicolumn(items, page.rect):
        items.sort(key=lambda it: (round(item_bbox(it)[1]), item_bbox(it)[0]))
    return items



def add_vector_figures(page, items):
    """Render vector drawings (diagrams, charts) as images, with the labels drawn on them.

    Line art isn't an image object, so it would otherwise vanish and leave its labels behind as
    stray text. Rules, frames and boxes around ordinary text are left alone.
    """
    try:
        drawings = page.get_drawings()
        if not drawings:
            return items
        clusters = page.cluster_drawings(drawings=drawings)
    except Exception:
        return items
    area = page.rect.width * page.rect.height
    sizes = collections.Counter(round(l.size, 1) for k, v in items if k == "text" for l in v
                                for _ in range(max(1, len(l.text))))
    page_size = sizes.most_common(1)[0][0] if sizes else 10
    regions = []
    for r in clusters:
        r = fitz.Rect(r)
        if r.width < 40 or r.height < 30 or r.width * r.height > 0.7 * area:
            continue
        paths = sum(1 for d in drawings if fitz.Rect(d["rect"]).intersects(r))
        # a box around running text (sidebar, framed quote) keeps its text: count real words inside
        inside = [l for k, v in items if k == "text" for l in v
                  if fitz.Rect(l.x0, l.y0, l.x1, l.y1).intersects(r)]
        words = sum(len(l.text.split()) for l in inside if len(l.text.split()) > 4)
        if words > 25 or (paths < 2 and any(len(l.text.split()) >= 3 for l in inside)):
            continue
        # a decorative frame around a title: large text made of real words stays text
        if any(l.size >= 1.15 * page_size and len(re.findall(r"[^\W\d_]{3,}", l.text)) >= 2 for l in inside):
            continue
        # pull in labels on the drawing, and short ones ("A", "B′") just outside its edges
        near = r + (-12, -12, 12, 12)
        for k, v in items:
            if k != "text":
                continue
            for l in v:
                lr = fitz.Rect(l.x0, l.y0, l.x1, l.y1)
                toks = l.text.split()
                label = 0 < len(toks) <= 8 and all(len(t) <= 3 for t in toks)
                if lr.intersects(r) or (lr.intersects(near) and label):
                    r |= lr
        regions.append(r + (-3, -3, 3, 3))
    if not regions:
        return items
    out = []
    for kind, v in items:
        if kind == "text":
            v = [l for l in v if not any(fitz.Rect(l.x0, l.y0, l.x1, l.y1).intersects(r) for r in regions)]
            if not v:
                continue
        out.append((kind, v))
    for r in regions:
        r &= page.rect
        try:
            pix = page.get_pixmap(clip=r, dpi=200)
        except Exception:
            continue
        out.append(("img", {"type": 1, "bbox": tuple(r), "image": pix.tobytes("png"), "ext": "png",
                            "width": pix.width, "height": pix.height, "vector": True}))
    return out

def item_bbox(it):
    kind, v = it
    if kind == "img":
        return v["bbox"]
    return (min(l.x0 for l in v), min(l.y0 for l in v), max(l.x1 for l in v), max(l.y1 for l in v))


def is_multicolumn(items, rect):
    """True if two narrow text blocks sit side by side (then trust the PDF's own order)."""
    boxes = [item_bbox(it) for it in items if it[0] == "text"]
    boxes = [b for b in boxes if b[2] - b[0] < rect.width * 0.48 and b[3] - b[1] > 30]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            if min(a[3], b[3]) - max(a[1], b[1]) > 20 and (a[2] <= b[0] or b[2] <= a[0]):
                return True
    return False


def merge_same_baseline(lines):
    """PyMuPDF sometimes splits one visual line into several; glue them back."""
    out = []
    for ln in lines:
        if out:
            p = out[-1]
            h = min(p.y1 - p.y0, ln.y1 - ln.y0) or 1
            same_row = abs((p.y0 + p.y1) / 2 - (ln.y0 + ln.y1) / 2) < 0.35 * h
            raised_small = ln.size < 0.85 * p.size and ln.y0 >= p.y0 - 2 and ln.y1 <= p.y1 + 2
            if (same_row or raised_small) and ln.x0 >= p.x1 - 2:
                if raised_small and not same_row:
                    for r in ln.runs:
                        r.sup = True
                elif ln.x0 - p.x1 > 0.15 * p.size and not p.text.endswith(" ") and not ln.text.startswith(" "):
                    p.runs.append(Run(" ", p.size))
                p.runs.extend(ln.runs)
                p.x1, p.y0, p.y1 = max(p.x1, ln.x1), min(p.y0, ln.y0), max(p.y1, ln.y1)
                continue
        out.append(ln)
    return out


# --------------------------------------------------------------------------- converter
class Converter:
    def __init__(self, path, args):
        self.args = args
        self.doc = fitz.open(path)
        if self.doc.needs_pass:
            sys.exit("PDF is password protected.")
        self.skip = parse_ranges(args.skip_pages, len(self.doc))
        if not args.keep_contents:
            self.skip_contents_pages()
        self.words = set()
        self.stats = {}

    def skip_contents_pages(self):
        """Drop the printed table of contents (the EPUB gets its own)."""
        is_contents = lambda t: re.fullmatch(r"\W*(table of )?contents\W*", t, re.I)
        toc = self.doc.get_toc(simple=True)
        for i, (lvl, title, page) in enumerate(toc):
            if is_contents(title):
                end = next((p for l, t, p in toc[i + 1:] if l <= lvl and p > page), page + 1)
                self.skip.update(range(page - 1, end - 1))
                return
        # no outline entry: a page near the front headed "Contents" whose lines mostly end in
        # page numbers, plus the pages that continue it
        ends_in_number = re.compile(r".*[\s.](\d{1,4}|[ivxlc]{1,7})\s*$", re.I)
        def numbered_share(lines):
            lines = [l for l in lines if len(l.strip()) > 2]
            return sum(1 for l in lines if ends_in_number.match(l)) / max(1, len(lines))
        n = len(self.doc)
        for pno in range(min(n, max(10, n // 8))):
            lines = [l for l in self.doc[pno].get_text().splitlines() if l.strip()]
            if not any(is_contents(l.strip()) for l in lines[:4]) or numbered_share(lines) < 0.4:
                continue
            self.skip.add(pno)
            for nxt in range(pno + 1, min(n, pno + 15)):
                more = [l for l in self.doc[nxt].get_text().splitlines() if l.strip()]
                if numbered_share(more) < 0.5:
                    break
                self.skip.add(nxt)
            return

    # ---- helpers ---------------------------------------------------------
    def join_runs(self, dst, src):
        """Append runs `src` to `dst` as a continuation (new line / page)."""
        src = [dataclasses.replace(r) for r in src]
        if not src:
            return
        if not dst:
            src[0].text = src[0].text.lstrip()
            dst.extend(src)
            return
        # find last non-empty run in dst
        last = dst[-1]
        last.text = last.text.rstrip()
        prev = "".join(r.text for r in dst).rstrip()
        src[0].text = src[0].text.lstrip()
        nxt = "".join(r.text for r in src)
        sep = " "
        if prev.endswith("\xad"):
            last.text = last.text[:-1]
            sep = ""
        elif prev.endswith("-") and len(prev) >= 2 and prev[-2].isalpha() and nxt[:1].isalpha():
            m1 = re.search(r"([A-Za-z\u00C0-\u024F]+)-$", prev)
            m2 = re.match(r"([A-Za-z\u00C0-\u024F]+)", nxt)
            a, b = (m1.group(1) if m1 else ""), (m2.group(1) if m2 else "")
            joined, hyph = (a + b).lower(), (a + "-" + b).lower()
            keep_hyphen = (hyph in self.words and joined not in self.words) or nxt[:1].isupper()
            if not keep_hyphen:
                last.text = last.text[:-1]
            sep = ""
        elif prev.endswith(("—", "–", "/")):
            sep = ""
        if sep:
            last.text += sep
        dst.extend(src)

    # ---- passes ----------------------------------------------------------
    def run(self):
        pages = []
        for pno in range(len(self.doc)):
            if pno in self.skip:
                continue
            page = self.doc[pno]
            pages.append((pno, page.rect, extract_page(page, pno, self.args.keep_order, not self.args.no_images)))

        all_lines = [ln for _, _, items in pages for kind, v in items if kind == "text" for ln in v]
        if sum(len(l.text.strip()) for l in all_lines) < 50 * max(1, len(pages)) * 0.1:
            print("WARNING: almost no text layer found - this looks like a scanned PDF.\n"
                  "         Run OCR first, e.g.:  ocrmypdf input.pdf ocr.pdf", file=sys.stderr)
        if not all_lines:
            sys.exit("No text found.")

        # vocabulary for de-hyphenation decisions
        for ln in all_lines:
            for w in WORD_RE.findall(ln.text):
                self.words.add(w.lower())

        # body font size
        sc = collections.Counter()
        for ln in all_lines:
            for r in ln.runs:
                sc[round(r.size * 2) / 2] += len(r.text.strip())
        self.body = sc.most_common(1)[0][0]

        self.remove_running_heads(pages)

        # typical line pitch for body text
        pitches = []
        for _, _, items in pages:
            for kind, lines in items:
                if kind != "text":
                    continue
                for a, b in zip(lines, lines[1:]):
                    if abs(a.size - self.body) < 1 and abs(b.size - self.body) < 1:
                        d = b.y0 - a.y0
                        if 0 < d < 3 * self.body:
                            pitches.append(d)
        self.pitch = statistics.median(pitches) if pitches else self.body * 1.2

        # page geometry (body column) & indentation convention
        self.geom = {}
        indented_lines = body_lines = 0
        for pno, rect, items in pages:
            pl = [l for k, v in items if k == "text" for l in v]
            bodyl = [l for l in pl if abs(l.size - self.body) < 1] or pl
            xs = [round(l.x0) for l in bodyl]
            x1s = sorted(l.x1 for l in bodyl)
            if xs:
                left = collections.Counter(xs).most_common(1)[0][0]
                right = x1s[int(len(x1s) * 0.9)] if x1s else rect.width
            else:
                left, right = rect.width * 0.1, rect.width * 0.9
            self.geom[pno] = (left, max(right, left + 50), rect)
            for x in xs:
                body_lines += 1
                if 2.5 < x - left < 40:
                    indented_lines += 1
        self.indent_conv = body_lines > 0 and indented_lines / body_lines > 0.03

        paras = self.segment(pages)
        self.classify(paras)
        self.link_notes(paras)
        stream = self.stitch(paras)
        self.stats.update(pages=len(pages), body=self.body, pitch=round(self.pitch, 1),
                          indent_convention=self.indent_conv, paragraphs=len(stream))
        return stream

    def remove_running_heads(self, pages):
        n = len(pages)
        thresh = 3 if n >= 6 else 2
        counts = collections.Counter()
        cands = []
        for pno, rect, items in pages:
            text_lines = [l for k, v in items if k == "text" for l in v]
            if not text_lines:
                continue
            first, last = text_lines[0], text_lines[-1]
            seen = set()
            for l in text_lines:
                in_zone = l.y1 < rect.height * 0.12 or l.y0 > rect.height * 0.88 or l is first or l is last
                if not in_zone:
                    continue
                key = re.sub(r"\s+", " ", l.text.strip().lower())
                key = re.sub(r"\b[ivxlcdm]+\b", "#", re.sub(r"\d+", "#", key))
                cands.append((l, key, rect))
                if key not in seen:
                    counts[key] += 1
                    seen.add(key)
        drop = set()
        for l, key, rect in cands:
            t = l.text.strip()
            edge = l.y1 < rect.height * 0.12 or l.y0 > rect.height * 0.88
            if PAGE_NUM_RE.match(t) and (edge or len(t) <= 4) and l.size < self.body * 1.12:
                drop.add(id(l))
            elif counts[key] >= thresh and l.size < self.body * 1.12:
                drop.add(id(l))
            elif (edge and l.size < self.body * 1.12 and len(t) <= 70 and not is_terminal(t)
                  and re.match(r"^(\d{1,4}|[ivxlcdm]{1,7})\s+\D|.*\D\s(\d{1,4}|[ivxlcdm]{1,7})$", t)):
                drop.add(id(l))
        self.stats["running_lines_removed"] = len(drop)
        for i, (pno, rect, items) in enumerate(pages):
            new = []
            for k, v in items:
                if k == "text":
                    v = [l for l in v if id(l) not in drop]
                    if not v:
                        continue
                new.append((k, v))
            pages[i] = (pno, rect, new)

    def segment(self, pages):
        """Split text blocks into paragraphs; collect images."""
        paras = []
        img_dir = self.args.assets_dir
        img_hash_pages = collections.defaultdict(set)
        img_candidates = []
        for pno, rect, items in pages:
            left, right, _ = self.geom[pno]
            colw = right - left
            first_on_page = True
            for kind, v in items:
                if kind == "img":
                    b = v
                    x0, y0, x1, y1 = b["bbox"]
                    w, h = x1 - x0, y1 - y0
                    if self.args.no_images or w < 30 or h < 30 or not b.get("image"):
                        continue
                    if pno == 0 and w * h > 0.5 * rect.width * rect.height:
                        continue  # cover - used as the ebook cover, not repeated in the text
                    has_text = any(k == "text" for k, _ in items)
                    if has_text and w * h > 0.85 * rect.width * rect.height:
                        continue  # page background
                    hsh = hashlib.md5(b["image"]).hexdigest()
                    img_hash_pages[hsh].add(pno)
                    p = Para("img", pno)
                    img_candidates.append((p, hsh, b))
                    paras.append(p)
                    continue
                lines = v
                bl = min(l.x0 for l in lines)
                lref = min(left, bl) if abs(bl - left) < 15 else bl
                # lines wrapped beside a picture in the left margin are shifted, not indented
                pics = [b["bbox"] for k2, b in items if k2 == "img" and b["bbox"][0] < lref + 20]
                beside = lambda l: any(y0 - 2 <= (l.y0 + l.y1) / 2 <= y1 + 2 and x1 <= l.x0 + 3
                                       for x0, y0, x1, y1 in pics)
                isind = lambda l: 2.5 < l.x0 - lref < 0.5 * colw and not beside(l)
                # hanging indents: indented lines follow *full-width* lines (continuations)
                trans = [(a, b) for a, b in zip(lines, lines[1:]) if isind(b)]
                full = sum(1 for a, b in trans if a.x1 >= right - 0.08 * colw or not is_terminal(a.text))
                hanging = (len(lines) >= 3 and len(trans) >= 2 and full / len(trans) > 0.6
                           and sum(map(isind, lines)) / len(lines) > 0.3 and not all(map(isind, lines)))
                # line gap measured at top *and* bottom: an inline drop cap makes the first line
                # taller, which must not look like a paragraph break
                def gap(a, b):
                    first = next((r for r in a.runs if r.text.strip()), None)
                    if first is not None and first.size >= 1.5 * a.size:
                        return min(b.y0 - a.y0, b.y1 - a.y1)
                    return b.y0 - a.y0
                cur: Para | None = None
                prev: Line = lines[0]
                for ln in lines:
                    ind = isind(ln)
                    new = cur is None
                    first_run = next((r for r in ln.runs if r.text.strip()), None)
                    if (cur is not None and first_run is not None and first_run.sup
                            and first_run.text.strip().isdigit() and ln.size < self.body * 0.95):
                        new = True
                    elif cur is not None and hanging:
                        if not ind or gap(prev, ln) > 1.35 * self.pitch * max(1, ln.size / self.body) \
                                or ln.y0 < prev.y0 - 2:
                            new = True
                    elif cur is not None:
                        if gap(prev, ln) > 1.35 * self.pitch * max(1, ln.size / self.body) or ln.y0 < prev.y0 - 2:
                            new = True
                        elif abs(ln.size - prev.size) > 0.6:
                            new = True
                        elif ind and not isind(prev):
                            # a stray indent in mid-sentence (previous line unfinished, this one
                            # starts lowercase) is a layout glitch, not a new paragraph
                            same_style = (all(r.bold for r in prev.runs if r.text.strip())
                                          == all(r.bold for r in ln.runs if r.text.strip()))
                            if is_terminal(prev.text) or not ln.text.lstrip()[:1].islower() \
                                    or not same_style:
                                new = True
                        elif (not self.indent_conv and prev.x1 < right - max(0.12 * colw, 2 * self.body)
                              and is_terminal(prev.text)):
                            new = True
                        elif all(r.bold for r in prev.runs if r.text.strip()) != \
                                all(r.bold for r in ln.runs if r.text.strip()) and len(prev.text) < 100:
                            new = True
                    if new:
                        cur = Para("p", pno, indented=ind, hanging=hanging,
                                   block_start=True if cur is None else False, page_start=first_on_page)
                        first_on_page = False
                        paras.append(cur)
                    cur.lines.append(ln)
                    self.join_runs(cur.runs, ln.runs)
                    prev = ln

        # write images (skip logos/decorations repeated on many pages)
        written = 0
        for p, hsh, b in img_candidates:
            if len(img_hash_pages[hsh]) > 3:
                p.kind = "drop"
                continue
            name = f"img_{hsh[:10]}"
            ext = (b.get("ext") or "png").lower()
            data = b["image"]
            flip = image_flips(b.get("transform"))
            if any(flip):
                try:
                    data, ext = reorient_image(data, ext, *flip)
                    name += "_r"
                except Exception:
                    pass  # keep the image as stored rather than lose it
            if ext not in ("png", "jpg", "jpeg", "gif"):
                try:
                    pix = fitz.Pixmap(data)
                    if pix.n - pix.alpha >= 4:
                        pix = fitz.Pixmap(fitz.csRGB, pix)
                    data, ext = pix.tobytes("png"), "png"
                except Exception:
                    p.kind = "drop"
                    continue
            fn = f"{name}.{ext}"
            os.makedirs(img_dir, exist_ok=True)
            fp = os.path.join(img_dir, fn)
            if not os.path.exists(fp):
                with open(fp, "wb") as f:
                    f.write(data)
                written += 1
            p.img = f"{os.path.basename(img_dir)}/{fn}"
        self.stats["images"] = sum(1 for p, _, _ in img_candidates if p.img)
        return [p for p in paras if p.kind != "drop"]

    def classify(self, paras):
        body, ratio = self.body, self.args.heading_ratio

        # centered lines (scene breaks, epigraphs, titles)
        for p in paras:
            if p.kind != "p" or len(p.lines) > 2:
                continue
            left, right, _ = self.geom[p.page]
            colw = right - left
            x0, x1 = min(l.x0 for l in p.lines), max(l.x1 for l in p.lines)
            if (abs((x0 + x1) / 2 - (left + right) / 2) < 0.06 * colw and x1 - x0 < 0.75 * colw
                    and x0 - left > 0.1 * colw):
                p.centered = True

        # footnotes: small text at the bottom of a page after the body
        by_page = collections.defaultdict(list)
        for p in paras:
            by_page[p.page].append(p)
        for pno, ps in by_page.items():
            rect = self.geom[pno][2]
            for p in reversed(ps):
                if p.kind != "p":
                    continue
                if p.size <= body * 0.88 and p.lines[0].y0 > rect.height * 0.55 and not p.hanging:
                    p.kind = "note"
                else:
                    break

        # heading candidates by font size
        cands = [p for p in paras if p.kind == "p" and p.size >= body * ratio
                 and 0 < len(p.text) <= 250 and len(p.lines) <= 4]
        sizes = sorted({p.size for p in cands}, reverse=True)
        clusters = []
        for s in sizes:
            if clusters and clusters[-1][-1] - s < 0.8:
                clusters[-1].append(s)
            else:
                clusters.append([s])
        size_level = {s: min(i + 1, 3) for i, c in enumerate(clusters) for s in c}
        for p in cands:
            p.kind, p.level = "h", size_level[p.size]
            p.size_level = p.level

        if not self.args.no_bold_headings:
            lvl = min(len(clusters) + 1, 4)
            for i, p in enumerate(paras):
                if (p.kind == "p" and p.all_bold and len(p.lines) == 1 and len(p.text) <= 80
                        and abs(p.size - body) <= 1.5 and not is_terminal(p.text.rstrip(":"))
                        and i + 1 < len(paras) and paras[i + 1].kind == "p"
                        and not paras[i + 1].all_bold):
                    p.kind, p.level = "h", lvl
            # body-size ALL-CAPS lines standing alone before body text ("1. PHYSICAL MEANING OF ...",
            # "THE REMOTE CAUSE", "PREFACE"): a common way to set headings without a bigger font.
            # Up to three such lines in a row form one (wrapped) heading.
            def caps_line(p, comma_ok=False):
                t = p.text.strip()
                if not (p.kind == "p" and len(p.lines) <= 3 and 0 < len(t) <= 80 * len(p.lines)
                        and abs(p.size - body) <= 1.5):
                    return False
                letters = re.sub(r"[\W\d_]", "", t)
                if (not letters or not letters.isupper() or "***" in t or "=" in t
                        or (t.endswith((",", ";")) and not comma_ok) or re.match(r"BY\s", t)):
                    return False
                if CHAPTER_RE.match(t) or LABEL_RE.match(t.rstrip(".")) or re.fullmatch(
                        r"(appendix|part|book)\s+[ivxlc\d]+\.?", t, re.I):
                    return True        # PREFACE, PART II, APPENDIX IV
                words = [w for w in t.split() if re.search(r"[^\W\d_]", w)]
                return (len(letters) >= 6 and len(words) >= 2
                        and any(len(re.sub(r"[\W_]", "", w)) >= 4 for w in words))
            i = 0
            while i < len(paras):
                j = i
                # a line ending in a comma only counts when the title continues on the next line
                cont = lambda k: (caps_line(paras[k]) or (k + 1 < len(paras) and caps_line(paras[k], True)
                                                          and caps_line(paras[k + 1])))
                while j < len(paras) and j - i < 3 and paras[j].page == paras[i].page and cont(j):
                    j += 1
                    if j < len(paras) and STARTS_HEADING_RE.match(paras[j].text):
                        break   # "1. NEXT SECTION" / "PART II" starts a heading of its own
                if j > i and j < len(paras) and (paras[j].kind == "img" or paras[j].kind == "p" and (
                        not paras[j].text.isupper() or STARTS_HEADING_RE.match(paras[j].text))):
                    for q in paras[i:j]:
                        q.kind, q.level = "h", lvl   # consecutive heading lines are merged below
                i = max(j, i + 1)

        # drop caps: a huge 1-2 letter "heading" at the left edge of the paragraph that follows,
        # reaching down beside its first lines. A centred "IV" above the text is a chapter number.
        def is_drop_cap(p, nxt):
            if not (p.kind == "h" and len(p.text.strip()) <= 2 and p.text.strip()[:1].isalpha()
                    and nxt.kind == "p" and nxt.page == p.page and p.size >= 1.6 * body):
                return False
            first, cap = nxt.lines[0], p.lines[0]
            left = min(min(l.x0 for l in nxt.lines), self.geom[p.page][0])
            return (abs(cap.x0 - left) < body                    # at the paragraph's left margin
                    and cap.x1 <= first.x0 + 2                   # beside (not above) the first line
                    and p.lines[-1].y1 > first.y0 + 0.3 * (first.y1 - first.y0))
        for i, p in enumerate(paras[:-1]):
            nxt = paras[i + 1]
            if is_drop_cap(p, nxt):
                cap, rest = p.text.strip(), nxt.runs[0].text.lstrip()
                m = re.match(r"[^\W\d_]+", rest)
                w = m.group(0).lower() if m else ""
                # one-letter words: "I" + "am" -> "I am", but "I" + "t was" -> "It was"
                sep = " " if (cap in ("A", "I", "O") and w and w in self.words
                              and (cap + w).lower() not in self.words) else ""
                nxt.runs[0].text = cap + sep + rest
                p.kind = "drop"
        paras[:] = [p for p in paras if p.kind != "drop"]

        # merge consecutive heading paragraphs on the same page ("Chapter 1" / "The Title")
        merged = []
        for p in paras:
            m = merged[-1] if merged else None
            if (p.kind == "h" and m is not None and m.kind == "h" and m.page == p.page
                    and ((len(m.heading_parts) == 1 and len(m.text) <= 12) or abs(m.size - p.size) < 0.8
                         or abs(dominant_size(m.heading_parts[-1]) - p.size) < 0.8)
                    and len(p.text) <= 150 and not re.match(r"^\d+\.\d", p.text)
                    and not (len(m.text) > 12 and STARTS_HEADING_RE.match(p.text))):
                m = merged[-1]
                m.heading_parts.append(p.runs)
                m.level = min(m.level, p.level)
                continue
            if p.kind == "h":
                p.heading_parts = [p.runs]
            merged.append(p)
        paras[:] = merged

        self.apply_outline(paras)

        # bare numbers / single symbols as headings: real chapter numbers ("1", "II") come in a
        # sequence; an isolated "5" from a table or an "x" from a formula is not a heading
        hs = [p for p in paras if p.kind == "h" and not getattr(p, "outline", False)]
        nums = [bare_number(heading_text(p)) for p in hs]
        # chapter numbers rise in reading order on different pages (I, II … / XIII, XIV … / 7, 8 …)
        seen = {}
        sequence = False
        for p, n in zip(hs, nums):
            if n is None:
                continue
            if n - 1 in seen and seen[n - 1] < p.page:
                sequence = True
                break
            seen.setdefault(n, p.page)
        for p, n in zip(hs, nums):
            core = re.sub(r"[\W_]", "", heading_text(p))
            if (n is not None and not sequence) or (n is None and len(core) <= 1):
                p.kind, p.centered, p.heading_parts = "p", True, []

        # which level marks chapters?
        hs = [p for p in paras if p.kind == "h"]
        outline_mode = any(getattr(p, "outline", False) for p in hs)
        if self.args.chapter_level or not outline_mode:
            lc = collections.Counter(p.level for p in hs)
            chap_lvl = self.args.chapter_level or next((l for l in sorted(lc) if lc[l] >= 2), None)
            for p in hs:
                p.chapter = p.level == chap_lvl
        for p in hs:
            if CHAPTER_RE.match(heading_text(p)) and p.level <= 2:
                p.chapter = True
        self.stats["headings"] = sum(p.kind == "h" for p in paras)
        self.stats["chapters"] = sum(p.chapter for p in paras)

    def apply_outline(self, paras):
        toc = self.doc.get_toc(simple=True)
        if not toc or self.args.no_outline:
            return
        norm = lambda s: re.sub(r"[^a-z0-9]+", "", s.lower())
        matched = 0
        lvl_map = {}
        npages = len(self.doc)
        # a top-level entry spanning most of the book (the book's own title wrapping everything)
        # is not a real level: lift its children so the true chapters count as chapters
        toc = [list(e) for e in toc]
        tops = [i for i, e in enumerate(toc) if e[0] == 1] + [len(toc)]
        for a, b in zip(tops, tops[1:]):
            end = toc[b][2] if b < len(toc) else npages + 1
            if b - a > 2 and end - toc[a][2] > 0.6 * npages:
                for e in toc[a + 1:b]:
                    e[0] = max(1, e[0] - 1)
        maxlvl = max(l for l, _, _ in toc)
        for i, (lvl, title, page) in enumerate(toc):
            nxt = next((p for l, t, p in toc[i + 1:] if l <= lvl), npages + 1)
            is_chapter = lvl == 1 or (lvl == 2 and nxt - page >= 5)
            nt = norm(title)
            if not nt:
                continue
            short = len(nt) < 3          # "I", "V", "12": only an exact match counts
            title_num = bare_number(title.split()[-1]) if title.split() else None
            for k, p in enumerate(paras):
                if p.page not in (page - 1, page) or p.kind not in ("p", "h"):
                    continue
                # ignore superscripts: a footnote marker on a heading ("Schools.¹") breaks the match
                parts = p.heading_parts if p.kind == "h" and p.heading_parts else [p.runs]
                txt = norm(" ".join("".join(r.text for r in part if not r.sup) for part in parts))
                if not txt or len(txt) > len(nt) + 40:
                    continue
                raw = " ".join("".join(r.text for r in part if not r.sup) for part in parts)
                same_num = title_num is not None and bare_number(raw) == title_num   # "IV" ~ "Chapter IV"
                if txt == nt or same_num or (not short and len(txt) >= 3 and (
                        txt.endswith(nt) or nt.endswith(txt) or txt.startswith(nt) or nt.startswith(txt))):
                    if p.kind == "p":
                        p.heading_parts = [p.runs]
                    if getattr(p, "size_level", 0):
                        lvl_map.setdefault(p.size_level, lvl)
                    p.kind, p.level = "h", min(lvl, 6)
                    p.chapter = is_chapter
                    p.outline = True
                    # a bare "CHAPTER II." line just above the title belongs to the heading
                    lab = paras[k - 1] if k else None
                    if (lab is not None and lab.kind in ("p", "h") and lab.page == p.page
                            and not getattr(lab, "outline", False)
                            and LABEL_RE.match(lab.text.strip())):
                        p.heading_parts = [lab.runs] + (p.heading_parts or [p.runs])
                        lab.kind = "drop"
                    matched += 1
                    break
        if matched:
            for p in paras:   # headings not in the outline: same size as an outline heading -> same level
                if p.kind == "h" and not getattr(p, "outline", False):
                    sl = getattr(p, "size_level", 0)
                    p.level = lvl_map.get(sl, min(maxlvl + 1, 6))
                    p.chapter = False
                    if p.level == 1 and not CHAPTER_RE.match(heading_text(p)):
                        p.kind, p.centered = "p", True   # title page / dedication text
                        if p.heading_parts:
                            runs = []
                            for part in p.heading_parts:
                                runs += part + [Run(" ", part[0].size)]
                            p.runs = runs[:-1]
        paras[:] = [p for p in paras if p.kind != "drop"]
        self.stats["outline_matches"] = f"{matched}/{len(toc)}"

    def link_notes(self, paras):
        """Pair footnote markers in the text with the notes at the bottom of the same page."""
        notes, prev = {}, None
        for p in paras:
            if p.kind != "note":
                continue
            m = re.match(r"\s*(\d{1,3})(?!\d)", p.text)
            first = next((r for r in p.runs if r.text.strip()), None)
            if m and not ((first is not None and first.sup) or re.match(r"\s*\d{1,3}\.?\s+[A-Z\u2018\u201c\"'(]", p.text)):
                m = None
            if m:
                notes.setdefault((p.page, int(m.group(1))), p)
                p.note_num = int(m.group(1))
                prev = p
            elif prev is not None and p.page - prev.page in (0, 1):   # note continued from previous page
                self.join_runs(prev.runs, p.runs)
                p.kind = "drop"
            else:
                p.kind = "p"                # small text that isn't a footnote
        paras[:] = [p for p in paras if p.kind != "drop"]

        n = 0
        for p in paras:
            if p.kind not in ("p", "h"):
                continue
            for r in p.runs:
                t = r.text.strip()
                if not (r.sup and t.isdigit()):
                    continue
                for pg in (r.page, r.page + 1, r.page - 1):
                    note = notes.get((pg, int(t)))
                    if note is not None and not getattr(note, "fid", None):
                        n += 1
                        r.link = note.fid = f"fn{n}"
                        break
        # strip the printed number from linked notes (it's re-added as a back-link)
        for p in paras:
            if p.kind == "note" and getattr(p, "fid", None):
                num = str(p.note_num)
                for r in p.runs:
                    if not r.text.strip():
                        continue
                    r.text = re.sub(r"^\s*" + num + r"\s*", "", r.text, count=1)
                    break
                p.runs = [r for r in p.runs if r.text] or p.runs
        self.stats["footnotes_linked"] = f"{n}/{sum(p.kind == 'note' for p in paras)}"

    def stitch(self, paras):
        """Join paragraphs split by page/block breaks; defer images; collect notes per chapter."""
        out, deferred, chapter_notes = [], [], []
        last_p = None  # last body paragraph still open for merging
        inline = self.args.inline_notes

        def flush():
            out.extend(deferred)
            deferred.clear()

        def flush_notes():
            if chapter_notes:
                out.append(Para("notesep", chapter_notes[0].page))
                out.extend(chapter_notes)
                chapter_notes.clear()

        for p in paras:
            if p.kind == "img" or (p.kind == "note" and inline):
                deferred.append(p)
                continue
            if p.kind == "note":
                chapter_notes.append(p)
                continue
            if p.kind == "h" and p.chapter:
                flush()
                flush_notes()
            if p.kind == "p" and last_p is not None and not p.centered and not last_p.centered \
                    and abs(p.size - last_p.size) < 0.6:
                prev_t = last_p.text
                starts_lower = p.text[:1].islower()
                hyphen = prev_t.endswith("-")
                merge = False
                if p.hanging and last_p.hanging:
                    merge = (p.page_start or p.block_start) and p.indented
                elif p.page_start and p.page != last_p.page:
                    if self.indent_conv:
                        merge = not p.indented or starts_lower
                    else:
                        merge = not is_terminal(prev_t) or starts_lower
                elif p.block_start:
                    merge = (not is_terminal(prev_t) and starts_lower) or hyphen
                if merge:
                    self.join_runs(last_p.runs, p.runs)
                    last_p.lines.extend(p.lines)
                    continue
            flush()
            out.append(p)
            last_p = p if p.kind == "p" else None
        flush()
        flush_notes()
        return out


def bare_number(t):
    """'12', '12.', 'XIV' -> int; anything else -> None."""
    t = t.strip().rstrip(".").strip()
    if t.isdigit():
        return int(t)
    if not re.fullmatch(r"[IVXLCDM]+", t):       # uppercase only: an italic "x" is a variable
        return None
    vals = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    digits = [vals[ch] for ch in t.lower()]
    return sum(-d if i + 1 < len(digits) and d < digits[i + 1] else d for i, d in enumerate(digits))


def smallcaps(part):
    """An all-lowercase heading line is a small-caps font storing lowercase glyphs:
    show it as capitals, the way the page displays it."""
    letters = "".join(r.text for r in part if not r.sup)
    if re.search(r"[a-z]", letters) and not re.search(r"[A-Z]", letters):
        return [dataclasses.replace(r, text=r.text.upper()) if not r.sup else r for r in part]
    return part


def heading_text(p):
    return " ".join("".join(r.text for r in part).strip() for part in (p.heading_parts or [p.runs]))


# --------------------------------------------------------------------------- output
def runs_html(runs, ignore_bold=False):
    groups = []
    for r in runs:
        st = (False if ignore_bold else r.bold, r.italic, r.sup, r.link)
        if groups and groups[-1][0] == st:
            groups[-1][1].append(r.text)
        else:
            groups.append((st, [r.text]))
    parts = []
    for (b, i, s, link), texts in groups:
        t = html.escape("".join(texts), quote=False)
        if not t.strip():
            parts.append(t)
            continue
        lead = t[: len(t) - len(t.lstrip())]
        trail = t[len(t.rstrip()):]
        t = t.strip()
        if s:
            t = f"<sup>{t}</sup>"
        if link:
            t = f'<a class="fnref" id="ref-{link}" href="#{link}">{t}</a>'
        if i:
            t = f"<i>{t}</i>"
        if b:
            t = f"<b>{t}</b>"
        parts.append(lead + t + trail)
    return re.sub(r"\s{2,}", " ", "".join(parts)).strip()


def render(stream, title, author, lang, indent_conv, body):
    esc = lambda s: html.escape(s or "")
    p_css = ("p { margin: 0; text-indent: 1.4em; }\np.first, p.center, p.note { text-indent: 0; }"
             if indent_conv else
             "p { margin: 0 0 0.8em 0; text-indent: 0; }")
    out = [f"""<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" lang="{esc(lang)}" xml:lang="{esc(lang)}">
<head>
<meta charset="utf-8"/>
<title>{esc(title)}</title>
<meta name="author" content="{esc(author)}"/>
<style>
body {{ line-height: 1.4; }}
{p_css}
p {{ text-align: justify; }}
h1, h2, h3, h4, h5, h6 {{ text-align: center; text-indent: 0; margin: 1.5em 0 1em 0; line-height: 1.2; page-break-after: avoid; }}
h1 {{ font-size: 1.6em; }} h2 {{ font-size: 1.35em; }} h3 {{ font-size: 1.15em; }} h4, h5, h6 {{ font-size: 1em; }}
.chapter {{ page-break-before: always; margin-top: 3em; }}
p.center {{ text-align: center; margin: 0.8em 0; }}
p.note {{ font-size: 0.8em; margin: 0.4em 0; }}
hr.notes {{ width: 30%; margin: 2em auto 1em 0; border: 0; border-top: 1px solid; }}
a.fnref, a.fnback {{ text-decoration: none; }}
p.hang {{ text-indent: -1.5em; margin: 0 0 0.2em 1.5em; text-align: left; }}
p.quote {{ font-size: 0.92em; margin: 0.6em 1.5em; text-indent: 0; }}
div.img {{ text-align: center; margin: 1em 0; page-break-inside: avoid; }}
div.img img {{ max-width: 100%; height: auto; }}
</style>
</head>
<body>
"""]
    after_heading = True
    for p in stream:
        if p.kind == "h":
            lvl = max(1, min(p.level, 6))
            parts = []
            for part in p.heading_parts or [p.runs]:
                prev = "".join(r.text for r in parts[-1]).rstrip() if parts else ""
                nxt = "".join(r.text for r in part).lstrip()
                if re.search(r"[^\W\d_]-$", prev) and nxt[:1].islower():
                    # a word hyphenated across heading lines: rejoin instead of breaking the line
                    head = [dataclasses.replace(r) for r in parts[-1]]
                    while head and not head[-1].text.strip():
                        head.pop()
                    head[-1].text = head[-1].text.rstrip()[:-1]
                    parts[-1] = head + [dataclasses.replace(part[0], text=part[0].text.lstrip())] + part[1:]
                else:
                    parts.append(part)
            parts = [smallcaps(part) for part in parts]
            inner = " <br/>".join(runs_html(part, ignore_bold=True) for part in parts)
            cls = ' class="chapter"' if p.chapter else ""
            out.append(f"<h{lvl}{cls}>{inner}</h{lvl}>")
            after_heading = True
        elif p.kind == "notesep":
            out.append('<hr class="notes"/>')
        elif p.kind == "img":
            out.append(f'<div class="img"><img src="{html.escape(p.img)}" alt=""/></div>')
        elif p.kind in ("p", "note"):
            t = runs_html(p.runs)
            if not t:
                continue
            cls = ("note" if p.kind == "note" else "center" if p.centered
                   else "hang" if p.hanging
                   else "quote" if p.size and p.size <= body * 0.95 else "first" if after_heading else "")
            fid = getattr(p, "fid", None)
            if p.kind == "note" and fid:
                out.append(f'<p class="note" id="{fid}"><a class="fnback" href="#ref-{fid}">{p.note_num}</a> {t}</p>')
            else:
                out.append(f'<p class="{cls}">{t}</p>' if cls else f"<p>{t}</p>")
            after_heading = after_heading if p.kind == "note" else p.centered
    out.append("</body>\n</html>\n")
    return "\n".join(out)



def clean_epub_toc(epub, stream):
    """Calibre copies a heading's text into the TOC verbatim, footnote markers included
    ("The Ionian Schools.1"). Rewrite those TOC entries without the markers."""
    # compare letters/digits only, case-blind: Calibre curls quotes, small caps are upper-cased late
    squash = lambda t: re.sub(r"[\W_]+", "", html.unescape(t)).lower()
    fixes = {}
    for p in stream:
        if p.kind != "h":
            continue
        parts = p.heading_parts or [p.runs]
        if not any(r.sup for part in parts for r in part):
            continue
        full = " ".join("".join(r.text for r in part) for part in parts)
        clean = " ".join("".join(r.text for r in smallcaps(part) if not r.sup).strip() for part in parts)
        fixes[squash(full)] = html.escape(re.sub(r"\s+", " ", clean).strip(),
                                                                    quote=False)
    if not fixes:
        return
    def fix(m):
        new = fixes.get(squash(m.group(2)))
        return m.group(1) + new + m.group(3) if new else m.group(0)
    tmp = epub + ".tmp"
    with zipfile.ZipFile(epub) as zin, zipfile.ZipFile(tmp, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename.endswith(".ncx"):
                data = re.sub(r"(<text>)(.*?)(</text>)", fix, data.decode("utf-8"), flags=re.S).encode("utf-8")
            elif "nav" in info.filename.lower() and info.filename.endswith((".xhtml", ".html")):
                data = re.sub(r"(<a\b[^>]*>)([^<]*?)(</a>)", fix, data.decode("utf-8")).encode("utf-8")
            zout.writestr(info, data)   # keeps each entry's compression (mimetype stays stored, first)
    os.replace(tmp, epub)

def find_ebook_convert():
    exe = shutil.which("ebook-convert")
    for c in (exe, "/Applications/calibre.app/Contents/MacOS/ebook-convert",
              r"C:\Program Files\Calibre2\ebook-convert.exe"):
        if c and os.path.exists(c):
            return c
    return None


def main():
    ap = argparse.ArgumentParser(description="Convert a PDF into clean, reflowable HTML (for Calibre/Kindle).")
    ap.add_argument("pdf")
    ap.add_argument("-o", "--output", help="output .html (default: next to the PDF)")
    ap.add_argument("--title"), ap.add_argument("--author"), ap.add_argument("--lang", help="book language, e.g. en, fr, de-DE (default: the PDF's own language tag, else en)")
    ap.add_argument("--skip-pages", help="1-based pages to ignore, e.g. '1-3,250-260'")
    ap.add_argument("--heading-ratio", type=float, default=1.15,
                    help="text this many times bigger than body text becomes a heading (default 1.15)")
    ap.add_argument("--chapter-level", type=int, help="force which heading level marks chapters (1-3)")
    ap.add_argument("--no-bold-headings", action="store_true", help="don't treat short bold lines as headings")
    ap.add_argument("--no-outline", action="store_true", help="ignore the PDF's bookmarks")
    ap.add_argument("--no-images", action="store_true")
    ap.add_argument("--inline-notes", action="store_true",
                    help="keep footnotes next to their paragraph instead of at the end of each chapter")
    ap.add_argument("--keep-order", action="store_true", help="use the PDF's internal text order instead of top-to-bottom")
    ap.add_argument("--keep-contents", action="store_true", help="keep the printed table-of-contents pages")
    ap.add_argument("--epub", action="store_true", help="also build an EPUB with Calibre")
    ap.add_argument("--azw3", action="store_true", help="also build an AZW3 with Calibre")
    ap.add_argument("--debug", action="store_true", help="print detection statistics")
    args = ap.parse_args()

    out = os.path.abspath(args.output or os.path.splitext(args.pdf)[0] + ".html")
    base = os.path.splitext(out)[0]
    args.assets_dir = base + "_files"

    conv = Converter(args.pdf, args)
    if not args.lang:
        try:
            tag = conv.doc.xref_get_key(conv.doc.pdf_catalog(), "Lang")[1].strip("()")
        except Exception:
            tag = ""
        args.lang = tag if re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", tag) else "en"
    stream = conv.run()
    meta = conv.doc.metadata or {}
    title = args.title or meta.get("title") or os.path.basename(base)
    author = args.author or meta.get("author") or ""

    with open(out, "w", encoding="utf-8") as f:
        f.write(render(stream, title, author, args.lang, conv.indent_conv, conv.body))

    # cover image from page 1 (handy for Calibre)
    cover = None
    try:
        os.makedirs(args.assets_dir, exist_ok=True)
        cover = os.path.join(args.assets_dir, "cover.jpg")
        conv.doc[0].get_pixmap(dpi=150).save(cover)
    except Exception:
        cover = None

    s = conv.stats
    print(f"Wrote {out}")
    print(f"  {s['pages']} pages -> {s['paragraphs']} blocks, {s['headings']} headings "
          f"({s['chapters']} chapters), {s.get('images', 0)} images, "
          f"{s['running_lines_removed']} header/footer lines removed")
    if args.debug:
        for k, v in s.items():
            print(f"  {k}: {v}")

    targets = [e for e, on in (("epub", args.epub), ("azw3", args.azw3)) if on]
    if targets:
        exe = find_ebook_convert()
        if not exe:
            sys.exit("Calibre's ebook-convert not found; install Calibre or add it to PATH.")
        # realpath: on macOS the temp dir is under the /var -> /private/var symlink, and Calibre
        # silently drops images whose resolved path looks "outside the document root".
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="pdf2html_"))
        src = os.path.join(tmp, "book.html")
        with open(out, encoding="utf-8") as f:
            page_html = f.read()
        rel = os.path.basename(args.assets_dir) + "/"
        page_html = page_html.replace(f'src="{html.escape(rel)}', 'src="images/')
        with open(src, "w", encoding="utf-8") as f:
            f.write(page_html)
        if os.path.isdir(args.assets_dir):
            shutil.copytree(args.assets_dir, os.path.join(tmp, "images"))
        for ext in targets:
            dst = base + "." + ext
            cmd = [exe, src, dst, "--title", title, "--language", args.lang,
                   "--preserve-cover-aspect-ratio", "--smarten-punctuation",
                   "--level1-toc", "//h:h1", "--level2-toc", "//h:h2", "--level3-toc", "//h:h3",
                   "--chapter", "//*[@class='chapter']", "--chapter-mark", "none",
                   "--page-breaks-before", "//*[@class='chapter']"]
            if author:
                cmd += ["--authors", author]
            if cover:
                cmd += ["--cover", cover]
            print(f"Building {dst} ...")
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                print(r.stdout[-2000:], r.stderr[-2000:], file=sys.stderr)
                sys.exit(f"ebook-convert failed for {ext}")
            if ext == "epub":
                clean_epub_toc(dst, stream)
            print(f"Wrote {dst}")
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
