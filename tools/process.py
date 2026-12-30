#!/usr/bin/env python3
"""
process.py - full pipeline for one PDF:

  1. name the book from its metadata ("Title - Author")
  2. pdf2html.py  -> output/<Book>/<Book>.html (+ _files/) and .epub
  3. validate the EPUB (XHTML well-formed, all links/anchors/images resolve, metadata)
  4. quality report  -> output/<Book>/report.md  (what a human/agent should eyeball)

Usage:
  python3 tools/process.py inbox/book.pdf                 # convert + report
  python3 tools/process.py inbox/book.pdf -- --skip-pages 1-3 --heading-ratio 1.1
                                                         # anything after -- goes to pdf2html.py
  python3 tools/process.py inbox/book.pdf --done         # move the PDF to processed/ afterwards
  python3 tools/process.py inbox/book.pdf --title "X" --author "Y"
  python3 tools/process.py ~/Books/book.pdf --out-dir ~/Books   # output somewhere else
  python3 tools/process.py --check                       # are PyMuPDF and Calibre installed?
"""
from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)

try:
    import fitz  # noqa: E402
except ImportError:
    sys.exit("PyMuPDF is required: python3 -m pip install pymupdf")
from validate_epub import validate  # noqa: E402

JUNK = re.compile(r"\s*[\(\[][^)\]]*(z-lib|1lib|libgen|z-library|annas|\.sk|\.org|\.com)[^)\]]*[\)\]]", re.I)


def book_name(pdf, title=None, author=None):
    meta = fitz.open(pdf).metadata or {}
    title = (title or meta.get("title") or "").strip()
    author = (author or meta.get("author") or "").strip()
    # "Microsoft Word - draft3.doc" and similar are authoring-tool noise, not a title
    if (not title or title.lower() in ("untitled", "microsoft word")
            or re.match(r"(microsoft \w+|untitled)\b.*|.*\.(docx?|rtf|odt|indd|tex|pages)$", title, re.I)):
        title = JUNK.sub("", os.path.splitext(os.path.basename(pdf))[0]).strip()
    name = f"{title} - {author}" if author and author.lower() not in title.lower() else title
    return safe_name(name), title, author


def safe_name(name):
    """A file/folder name that can't escape or collide with its parent (never '', '.' or '..')."""
    name = re.sub(r'[\\/:*?"<>|#%\x00-\x1f]+', " ", name or "")
    name = re.sub(r"\s+", " ", name).strip().strip(".~").strip()[:120]
    return name or "book"


MARKER = ".pdf-to-epub"   # lists the files this tool wrote into an output folder


def inspect(pdf):
    """What to look at before converting: metadata, outline, text layer, a sample page."""
    doc = fitz.open(pdf)
    print(f"pages: {doc.page_count}   password-protected: {'yes' if doc.needs_pass else 'no'}")
    if doc.needs_pass:
        print("This PDF needs a password to open. Remove the protection first (e.g. `qpdf --decrypt "
              "--password=PW in.pdf out.pdf`) if you own the document.")
        return
    print("metadata:", {k: v for k, v in (doc.metadata or {}).items() if v})
    try:
        lang = doc.xref_get_key(doc.pdf_catalog(), "Lang")[1]
        print("language tag:", lang.strip("()") if lang != "null" else "none")
    except Exception:
        pass
    toc = doc.get_toc()
    print(f"outline: {len(toc)} entries")
    for lvl, t, pg in toc[:40]:
        print(f"  {'  ' * (lvl - 1)}{t}  (p. {pg})")
    sample = range(min(doc.page_count, 30))
    chars = sum(len(doc[i].get_text().strip()) for i in sample)
    print(f"text layer: {chars} characters on the first {len(sample)} pages"
          + ("  <- probably a scan: run OCR first (ocrmypdf in.pdf out.pdf)" if chars < 200 * len(sample) / 10 else ""))
    n = min(10, doc.page_count - 1)
    print(f"--- page {n + 1} text ---")
    print(doc[n].get_text()[:1500])


def quality_report(html_path, convert_log, val):
    with open(html_path, encoding="utf-8") as f:
        doc = f.read()
    body = doc.split("<body>", 1)[-1]
    paras = re.findall(r"<p( class=\"[^\"]*\")?[^>]*>(.*?)</p>", body, re.S)
    text = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
    heads = re.findall(r"<h([1-6])([^>]*)>(.*?)</h\1>", body, re.S)

    lower = [text(t) for c, t in paras if not c and text(t)[:1].islower()]
    tiny = [text(t) for c, t in paras if not c and len(text(t)) < 25]
    numbery = [text(t) for c, t in paras if re.fullmatch(r"[\divxlcdm\s.\-–]{1,12}", text(t), re.I)]
    unlinked = len(re.findall(r'<p class="note">', body))
    longest = max((len(text(t)) for _, t in paras), default=0)

    out = ["# Conversion report", "", "## Converter output", "```", convert_log.strip(), "```", ""]
    out += ["## EPUB validation", f"- problems: **{len(val['problems'])}**",
            f"- files: {val['files']}, anchor links checked: {val['anchors']}",
            f"- title: {val['title']!r}, author: {val['author']!r}, language: {val['language']!r}, cover: {val['cover']}"]
    out += [f"  - {p}" for p in val["problems"][:20]]
    out += ["", "## Headings (become the Kindle table of contents)"]
    for lvl, attrs, inner in heads:
        mark = "  [chapter]" if "chapter" in attrs else ""
        inner = re.sub(r"<sup>.*?</sup>", "", inner.replace("<br/>", " / "), flags=re.S)
        out.append(f"{'  ' * (int(lvl) - 1)}- h{lvl}: {text(inner)}{mark}")
    out += ["", "## Things to check",
            f"- paragraphs: {len(paras)}, headings: {len(heads)}, longest paragraph: {longest} chars"
            + ("  <- suspiciously long, paragraph splitting may have failed" if longest > 6000 else ""),
            f"- unlinked footnotes: {unlinked}",
            f"- plain paragraphs starting lowercase (possible missed join across a page break): {len(lower)}"]
    out += [f"  - {t[:120]}" for t in lower[:10]]
    out.append(f"- very short plain paragraphs (possible leftover headers/footers or broken lines): {len(tiny)}")
    out += [f"  - {t!r}" for t in tiny[:15]]
    out.append(f"- number-only paragraphs (likely page numbers that survived): {len(numbery)}")
    out += [f"  - {t!r}" for t in numbery[:10]]
    return "\n".join(out) + "\n"


def main():
    for stream in (sys.stdout, sys.stderr):      # reports contain non-ASCII (Windows consoles)
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    argv = sys.argv[1:]
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description="Convert one PDF from the inbox into a checked EPUB.")
    ap.add_argument("pdf", nargs="?")
    ap.add_argument("--out-dir", help="folder to put <Book>/ in (default: output/ in this repo)")
    ap.add_argument("--check", action="store_true", help="only check that the requirements are installed")
    ap.add_argument("--inspect", action="store_true",
                    help="only print the PDF's page count, metadata, outline and sample text")
    ap.add_argument("--title")
    ap.add_argument("--author")
    ap.add_argument("--name", help="override the output folder / file name")
    ap.add_argument("--done", action="store_true", help="move the PDF to processed/ when finished")
    args = ap.parse_args(argv)

    from pdf2html import find_ebook_convert
    if args.check:
        exe = find_ebook_convert()
        print(f"PyMuPDF: {fitz.VersionBind}")
        print(f"Calibre ebook-convert: {exe or 'NOT FOUND - install Calibre from https://calibre-ebook.com'}")
        sys.exit(0 if exe else 1)
    if not args.pdf:
        ap.error("give a PDF (or --check)")

    pdf = os.path.abspath(os.path.expanduser(args.pdf))
    if not os.path.isfile(pdf):
        sys.exit(f"No such PDF: {pdf}")
    if args.inspect:
        inspect(pdf)
        return
    if not find_ebook_convert():
        sys.exit("Calibre's ebook-convert not found: install Calibre from https://calibre-ebook.com")
    if args.done and not os.path.isdir(os.path.join(ROOT, ".git")):
        sys.exit("--done only works in a clone of the pdf-to-epub repo (it moves the PDF to its processed/ folder).")
    try:
        name, title, author = book_name(pdf, args.title, args.author)
    except Exception as e:
        sys.exit(f"Can't open {pdf}: {e}")
    name = safe_name(args.name) if args.name else name
    base = os.path.abspath(os.path.expanduser(args.out_dir)) if args.out_dir else os.path.join(ROOT, "output")
    outdir = os.path.join(base, name)
    real_out = os.path.realpath(outdir)
    if os.path.commonpath([os.path.realpath(pdf), real_out]) == real_out:
        sys.exit(f"The PDF is inside its own output folder ({outdir}); move it out first, "
                 "or use --name / --out-dir")
    created = not os.path.isdir(outdir)
    if not created:
        # re-runs start clean, but only remove files this tool wrote (listed in its marker)
        marker = os.path.join(outdir, MARKER)
        if os.path.isfile(marker):
            with open(marker, encoding="utf-8") as f:
                entries = f.read().splitlines()
            source = next((e[len("#source "):] for e in entries if e.startswith("#source ")), None)
            if source and os.path.exists(source) and not os.path.samefile(source, pdf):
                sys.exit(f"{outdir} holds the conversion of a different PDF ({source}); use --name")
            for entry in entries:
                path = os.path.join(outdir, entry)
                if (not entry or entry.startswith("#") or entry in (".", "..") or os.path.dirname(entry)
                        or not os.path.lexists(path)
                        or (os.path.exists(path) and os.path.samefile(path, pdf))):
                    continue   # only plain names inside this folder, never the input PDF
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)    # files and symlinks (a link is removed, never its target)
        elif set(os.listdir(outdir)) <= {name + ".html", name + "_files", name + ".epub", "report.md"} \
                and os.path.exists(os.path.join(outdir, "report.md")):
            # output from before the marker existed: exactly our own files, nothing else
            for entry in os.listdir(outdir):
                path = os.path.join(outdir, entry)
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
        elif os.listdir(outdir):
            sys.exit(f"{outdir} already exists and wasn't made by this tool; use --name or --out-dir")
    os.makedirs(outdir, exist_ok=True)
    html_out = os.path.join(outdir, name + ".html")
    outputs = [name + ".html", name + "_files", name + ".epub", "report.md", MARKER]
    with open(os.path.join(outdir, MARKER), "w", encoding="utf-8") as f:
        f.write(f"#source {pdf}\n" + "\n".join(outputs) + "\n")

    cmd = [sys.executable, os.path.join(TOOLS, "pdf2html.py"), pdf, "-o", html_out, "--epub", "--debug"]
    if title:
        cmd += ["--title", title]
    if author:
        cmd += ["--author", author]
    cmd += extra
    print("$", " ".join(repr(c) if " " in c else c for c in cmd))
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    log = (r.stdout + r.stderr).replace(ROOT + os.sep, "")
    print(log)
    if r.returncode != 0:
        if created:
            shutil.rmtree(outdir, ignore_errors=True)
        sys.exit("conversion failed")

    epub = os.path.join(outdir, name + ".epub")
    val = validate(epub)
    report = quality_report(html_out, log, val)
    with open(os.path.join(outdir, "report.md"), "w", encoding="utf-8") as f:
        f.write(report)
    print(report)
    print(f"EPUB:   {epub}\nReport: {os.path.join(outdir, 'report.md')}")

    if args.done:
        if val["problems"]:
            sys.exit("Not moving the PDF: the EPUB has validation problems.")
        dst = os.path.join(ROOT, "processed", os.path.basename(pdf))
        shutil.move(pdf, dst)
        print(f"Moved PDF to {dst}")


if __name__ == "__main__":
    main()
