---
name: convert
description: Convert every PDF waiting in inbox/ into a Kindle-ready EPUB in output/. Use when the user says "convert", "process the inbox", or drops a PDF in inbox/. Optional argument - a specific PDF file name.
---

# Convert the inbox

1. List PDFs: `ls inbox/*.pdf` (if an argument was given, only that file). If there are none,
   tell the user to drop PDFs into `inbox/` and stop.
2. For **one** PDF: do the work yourself, following the workflow in CLAUDE.md.
   For **several** PDFs: start one `epub-converter` agent per PDF (in parallel), passing the
   PDF path, and wait for their reports. If two agents both want to change
   `tools/pdf2html.py`, prefer running them one after another instead.
3. Finish with a summary table: book → EPUB path, chapters, footnotes linked, issues.
   Remind the user of the next step: add the EPUB to Calibre → *Download metadata* (better
   cover + description) → send to the Kindle (Calibre makes the AZW3 for USB; Send to Kindle
   takes the EPUB).
