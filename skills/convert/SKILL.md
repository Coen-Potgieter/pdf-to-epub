---
name: convert
description: Convert PDF books into real, reflowable EPUBs for Kindle, Kobo, Apple Books or any e-reader - rebuilt paragraphs, chapters and TOC, linked footnotes, figures kept, headers and page numbers removed. Use when the user wants to convert a PDF to EPUB, read a PDF book on an e-reader or Kindle, or make a PDF "Kindle-ready".
argument-hint: "<file.pdf | folder> [--out-dir DIR]"
allowed-tools: Bash(python3 ${CLAUDE_PLUGIN_ROOT}/tools/*), Bash(python ${CLAUDE_PLUGIN_ROOT}/tools/*), Read, Grep, Glob
---

# PDF → reflowable EPUB

The converter rebuilds the book's structure from the PDF's text layer (it does not wrap pages as
images). Your job is to run it, **look at the result like a reader would**, and tune it with flags
until it is clean.

Scripts (use `python3` on macOS/Linux, `python` on Windows):
- `${CLAUDE_PLUGIN_ROOT}/tools/process.py` - full pipeline: convert → EPUB → validate → `report.md`
- `${CLAUDE_PLUGIN_ROOT}/tools/pdf2html.py --help` - every converter flag

## 1. Check requirements (once)

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/tools/process.py --check
```

Needs PyMuPDF and Calibre (for `ebook-convert`). If something is missing, **ask before
installing**: `python3 -m pip install pymupdf`; Calibre comes from https://calibre-ebook.com.

## 2. Inspect the PDF

For each PDF (from `$ARGUMENTS` or the conversation; for a folder, each `.pdf` in turn):

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/tools/process.py "book.pdf" --inspect
```

It prints page count, metadata, language tag, outline and a sample page.

- Little or no text layer → it's a scan. Stop and suggest OCR first (`ocrmypdf in.pdf out.pdf`),
  and warn that OCR'd books convert much less cleanly than born-digital PDFs.
- Empty or junk title/author in the metadata → pass `--title` / `--author` in step 3.
- Not English and no language tag → pass `-- --lang xx` in step 3.

## 3. Convert

Output goes into a folder named after the book, next to the PDF unless the user wants it elsewhere:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/tools/process.py "path/to/book.pdf" --out-dir "path/to"
python3 ${CLAUDE_PLUGIN_ROOT}/tools/process.py "book.pdf" --out-dir DIR --title "T" --author "A" -- --skip-pages 1-2
```

Converter flags go after `--`. It writes `<Book>/<Book>.epub`, `<Book>.html` (+ images) and
`report.md`.

## 4. Review - don't skip this

Read `report.md`, then **read the HTML itself**: the opening, one chapter start, a page with
footnotes, the end matter. When something looks wrong, compare with the PDF page
(`fitz.open(pdf)[n].get_text("dict")` shows fonts, sizes and positions).

What good looks like:
- Headings form a sensible nested TOC (Part → Chapter → Section); no body text promoted to headings.
- No running headers, footers or page numbers in the text (the report lists suspicious short and
  number-only paragraphs).
- Paragraphs joined across lines and pages; few plain paragraphs start lowercase.
- `footnotes_linked: N/N` - numbered markers link to notes at the end of each chapter and back
  (symbol markers like `*` or `†` aren't linked; mention it if the book uses them).
- Validation: 0 problems; title, author, language and cover present.

## 5. Fix with flags and re-run

| Problem | Flag (after `--`) |
|---|---|
| Junk pages (ads, blanks, publisher lists) | `--skip-pages 1-3,300-310` |
| Headings only slightly bigger than body text are missed | `--heading-ratio 1.1` |
| Wrong level used for chapters | `--chapter-level N` |
| PDF bookmarks are wrong | `--no-outline` |
| Bold lead-ins or ALL-CAPS lines become headings | `--no-bold-headings` |
| Wrong book language | `--lang fr` (or `de`, `es`, …) |
| Text order scrambled | `--keep-order` |
| Footnotes should stay under their paragraph | `--inline-notes` |
| Spurious images | `--no-images` |

Re-running into the same `--out-dir` replaces the previous result. Stop once remaining issues are
cosmetic (about 5 rounds at most).

Don't edit the files under `${CLAUDE_PLUGIN_ROOT}` - they are the installed plugin and get
replaced on update. If the converter itself gets something wrong that no flag fixes, tell the
user and suggest reporting it at https://github.com/Coen-Potgieter/pdf-to-epub/issues with a
short description of the PDF layout.

## 6. Report back

Give the EPUB path, the TOC shape (parts/chapters/sections), footnotes linked, and anything that
didn't convert well. Known limits: two-column body text, complex tables and display equations
don't reflow well.

Getting it onto a device: Kobo, Apple Books and most readers open the `.epub` directly. For a
Kindle, use Amazon's **Send to Kindle** (web, app or email), which takes EPUB; or add it to
Calibre, which can also fetch better metadata and a cover (*Download metadata*) and convert to
AZW3 for USB transfer.
