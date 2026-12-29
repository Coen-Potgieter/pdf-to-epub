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
    name = re.sub(r'[\\/:*?"<>|]+', " ", name)
    return re.sub(r"\s+", " ", name).strip()[:120], title, author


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
        out.append(f"{'  ' * (int(lvl) - 1)}- h{lvl}: {text(inner.replace('<br/>', ' / '))}{mark}")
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
    argv = sys.argv[1:]
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description="Convert one PDF from the inbox into a checked EPUB.")
    ap.add_argument("pdf", nargs="?")
    ap.add_argument("--out-dir", help="folder to put <Book>/ in (default: output/ in this repo)")
    ap.add_argument("--check", action="store_true", help="only check that the requirements are installed")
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
    if not find_ebook_convert():
        sys.exit("Calibre's ebook-convert not found: install Calibre from https://calibre-ebook.com")

    pdf = os.path.abspath(args.pdf)
    name, title, author = book_name(pdf, args.title, args.author)
    name = args.name or name
    outdir = os.path.join(os.path.abspath(os.path.expanduser(args.out_dir)) if args.out_dir
                          else os.path.join(ROOT, "output"), name)
    if os.path.isdir(outdir):
        # re-runs start clean - but only wipe a folder this script made (it has our report.md)
        if os.path.exists(os.path.join(outdir, "report.md")):
            shutil.rmtree(outdir)
        elif os.listdir(outdir):
            sys.exit(f"{outdir} already exists and wasn't made by this tool; use --name or --out-dir")
    os.makedirs(outdir, exist_ok=True)
    html_out = os.path.join(outdir, name + ".html")

    cmd = [sys.executable, os.path.join(TOOLS, "pdf2html.py"), pdf, "-o", html_out, "--epub", "--debug"]
    if title:
        cmd += ["--title", title]
    if author:
        cmd += ["--author", author]
    cmd += extra
    print("$", " ".join(repr(c) if " " in c else c for c in cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    log = (r.stdout + r.stderr).replace(ROOT + "/", "")
    print(log)
    if r.returncode != 0:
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
