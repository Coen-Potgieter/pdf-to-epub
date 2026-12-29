# pdf-to-epub

Turn PDFs — mostly books — into **real, reflowable EPUBs** that read well on a Kindle or any e-reader.

Most PDF→EPUB converters either wrap each page as an image or emit "positioned glyph" HTML that
mimics the printed page, which is unreadable on a small screen. This project rebuilds the
*structure* of the book from the PDF's text layer instead: paragraphs, headings, chapters,
footnotes, block quotes and images — so the text reflows, the font size can be changed, and the
Kindle table of contents works.

Intended for DRM-free PDFs you own, public-domain books and papers.

## What it does

`tools/pdf2html.py` (built on [PyMuPDF](https://pymupdf.readthedocs.io/)) reads the positioned
text of every page and reconstructs a clean HTML book:

- **Running headers, footers and page numbers** are detected (lines repeated in the page margins,
  number-only lines) and removed.
- **Paragraphs** are rebuilt by joining lines and stitching text across page breaks, using
  indentation, line spacing, font changes and sentence endings to decide where a paragraph really
  ends. Hanging-indent blocks (bibliographies, indexes) are recognised separately.
- **Headings** are detected from font size and weight relative to the body text, then aligned with
  the PDF outline (bookmarks) when there is one, giving a nested Part → Chapter → Section TOC.
  Chapter headings get a page break and become split points in the EPUB.
- **Footnotes** are matched to their superscript markers and moved to the end of each chapter, with
  links both ways (the pattern Kindle shows as pop-up notes).
- **Block quotes, scene breaks, drop caps and images** are preserved; images are extracted with
  the orientation the page actually displays them in.
- Printed "Contents" pages, covers and repeated decorations are skipped.

The HTML is then converted to EPUB with Calibre's `ebook-convert`, and `tools/validate_epub.py`
checks the result: well-formed XHTML, every link, anchor and image resolves, manifest and metadata
are complete.

`tools/process.py` runs the whole pipeline for one PDF and writes a `report.md` that flags anything
suspicious — leftover page numbers, paragraphs that start lowercase (a likely missed join),
unlinked footnotes — so problems can be spotted without reading the whole book.

## Usage

Requirements: Python 3 with `pymupdf` (`pip install pymupdf`), and
[Calibre](https://calibre-ebook.com/) (provides `ebook-convert`).

```bash
python3 tools/process.py "inbox/book.pdf"                      # convert + validate + report.md
python3 tools/process.py "inbox/book.pdf" -- --skip-pages 1-2  # converter flags go after --
python3 tools/process.py "inbox/book.pdf" --done               # also move the PDF to processed/
```

Output lands in `output/<Title - Author>/`: the `.epub`, the intermediate `.html` with its images,
and `report.md`. Useful converter flags (`python3 tools/pdf2html.py --help` for all):

| Flag | When |
|---|---|
| `--skip-pages 1-3,300-310` | drop junk pages (ads, blanks) |
| `--heading-ratio 1.1` | headings are only slightly larger than body text |
| `--chapter-level N` | force which heading level counts as a chapter |
| `--no-outline` | the PDF's bookmarks are wrong |
| `--no-bold-headings` | bold lead-ins are wrongly becoming headings |
| `--keep-order` | text order gets scrambled |
| `--inline-notes` | keep footnotes under their paragraph |
| `--title` / `--author` | PDF metadata is missing or wrong |

Then add the EPUB to Calibre, use *Download metadata* for a better cover and description, and send
it to the device.

## With Claude Code

The repo is also set up as a [Claude Code](https://claude.com/claude-code) workspace: drop PDFs in
`inbox/`, run `claude`, and type `/convert`. The agent inspects each PDF, runs the pipeline, reads
the report and the HTML, compares against the PDF where something looks off, and fixes problems
with flags or by improving the converter. `CLAUDE.md` describes that workflow and what a "good"
conversion looks like.

## Limitations

- Scanned PDFs need OCR first (e.g. `ocrmypdf in.pdf out.pdf`).
- Two-column body text, tables, sidebars and vector charts don't reflow well.
- Notes keyed to printed page numbers (rather than superscript markers) can't be linked.
