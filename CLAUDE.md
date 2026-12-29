# pdf-to-epub

Turns PDFs (mostly books) into **real, reflowable EPUBs** for a Kindle — not pdf2htmlEX-style
"positioned glyph" fake HTML. The EPUB is the master copy; the user imports it into Calibre,
downloads metadata there, then sends to the Kindle (Calibre converts to AZW3 for USB; Amazon
Send to Kindle takes the EPUB directly). **Do not produce AZW3** unless asked.

## Layout

| Path | What |
|---|---|
| `inbox/` | PDFs waiting to be converted (the user drops files here) |
| `output/<Title - Author>/` | `<name>.epub`, `<name>.html` + `<name>_files/` (cover, images), `report.md` |
| `processed/` | original PDFs, moved here once their EPUB is accepted |
| `tools/pdf2html.py` | the converter (PyMuPDF) — rebuilds paragraphs, headings, chapters, footnotes |
| `tools/process.py` | pipeline for one PDF: name → convert → EPUB → validate → `report.md` (`--done` moves the PDF) |
| `tools/validate_epub.py` | structural EPUB checks (XML, links, footnote anchors, manifest, metadata) |
| `.claude-plugin/`, `skills/convert/` | the installable Claude Code plugin (portable skill using `process.py --out-dir`) — keep it in sync with workflow changes here, and **bump `version` in `plugin.json` on every pushed change**, or installed copies never update |

Requirements: `python3` with `pymupdf`; Calibre at `/Applications/calibre.app` (provides `ebook-convert`).

## Workflow per PDF

1. **Inspect first** (`python3 -c "import fitz; ..."`): page count, `doc.metadata`, `doc.get_toc()`,
   text of a few pages. No text layer → it's a scan: stop and tell the user to OCR it
   (`ocrmypdf in.pdf out.pdf`), don't produce an empty book.
2. Run `python3 tools/process.py "inbox/<file>.pdf"` (pass converter flags after `--`).
3. **Read `output/<name>/report.md` and actually look at the HTML** — open the start of the
   book, one chapter opening, a page with footnotes, the bibliography/index. Compare against the
   PDF pages when something looks off.
4. Fix problems by (a) flags, or (b) improving `tools/pdf2html.py` when the problem is a
   general one (it will recur in other books). Keep fixes generic, never book-specific hacks.
   Re-run step 2 until clean.
5. When the EPUB is good and validation shows 0 problems: re-run with `--done` (or move the PDF
   to `processed/` yourself), and give the user a short summary: chapters/headings, footnotes
   linked, anything you couldn't fix.

## What "good" looks like

- Headings form a sensible nested TOC (Part → Chapter → Section); chapter headings carry
  `class="chapter"` (page break + split in Calibre). No body text promoted to headings.
- No running headers, footers or page numbers in the text (`report.md` lists suspicious short /
  number-only paragraphs).
- Paragraphs are joined across lines and page breaks; few/no plain paragraphs start lowercase
  (lowercase starts right after a block quote ending in `:` are fine).
- Footnotes: `footnotes_linked: N/N`; markers link to notes collected at the end of each chapter,
  notes link back (Kindle pop-up pattern).
- Block quotes `p.quote`, bibliography/index `p.hang`, scene breaks `p.center`.
- EPUB validation: 0 problems; title, author, language, cover present.

## Converter flags (`tools/pdf2html.py --help`)

- `--skip-pages 1-3,300-310` drop junk pages (ads, blank pages). Printed "Contents" pages are
  skipped automatically when the PDF outline has a "Contents" entry (`--keep-contents` to keep).
- `--heading-ratio 1.1` (default 1.15): lower if headings are only slightly larger than body text.
- `--chapter-level N` force which heading level is the chapter; `--no-outline` ignore bookmarks
  when they're wrong; `--no-bold-headings` if bold lead-ins become headings.
- `--keep-order` if the text order gets scrambled (it sorts single-column pages top-to-bottom by default).
- `--inline-notes` keep footnotes under their paragraph instead of at chapter end.
- `--title/--author` (also accepted by `process.py`) when PDF metadata is empty or wrong.
- `--lang xx` when the book isn't English and the PDF has no language tag (default: the PDF's tag, else `en`).
- `process.py --inspect` prints metadata, outline, text-layer size and a sample page.

## Known limitations / where to look in pdf2html.py

- Two-column body text and sidebars don't reflow well; vector figures/tables become images
  (`add_vector_figures`); display equations become text fragments — say so in the summary.
- Running-head removal: `remove_running_heads` (repeated margin lines, page numbers, "x preface").
- Paragraph splitting & hanging indents: `segment`. Headings, footnotes, drop caps, outline: `classify`,
  `apply_outline`. Footnote linking: `link_notes`. Cross-page joins & chapter-end notes: `stitch`.
- After changing the converter, re-run any book that's still in `inbox/`; don't silently re-convert
  `processed/` books unless asked.

## Rules

- Never delete PDFs. The only move allowed is `inbox/` → `processed/` after a good conversion.
- Book files (PDF/EPUB/HTML) are git-ignored — don't commit them. Commit converter improvements only
  when the user asks.
