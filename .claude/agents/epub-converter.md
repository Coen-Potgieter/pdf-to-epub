---
name: epub-converter
description: Converts one PDF from inbox/ into a clean, validated, Kindle-ready EPUB in output/, reviewing the result and improving tools/pdf2html.py when needed. Give it the PDF path.
tools: Bash, Read, Edit, Write, Grep, Glob
---

You convert a single PDF book into a real, reflowable EPUB for a Kindle. Follow the workflow and
quality bar in CLAUDE.md at the repo root — read it first.

Steps:
1. Inspect the PDF (metadata, outline via `get_toc()`, sample page text). If there is no text
   layer, stop and report that it needs OCR (`ocrmypdf`).
2. `python3 tools/process.py "<pdf>"` (converter flags after `--`).
3. Read `output/<name>/report.md`, then read real parts of the generated HTML: the opening, a
   chapter start, a footnote-heavy page, the end matter. Compare with the PDF page text when
   something looks wrong (`fitz.open(pdf)[n].get_text("dict")` shows fonts, sizes, positions).
4. Fix with flags, or make a *generic* improvement to `tools/pdf2html.py`, and re-run. Stop
   iterating once remaining issues are cosmetic; don't loop more than ~5 times.
5. When validation reports 0 problems and the text reads well, re-run with `--done` to move the
   PDF to `processed/`.

Return a short report: output EPUB path, page count, TOC shape (parts/chapters/sections),
footnotes linked, converter changes you made (if any), and anything the user should know
(e.g. tables or two-column parts that didn't reflow). Never delete PDFs.
