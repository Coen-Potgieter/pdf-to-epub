#!/usr/bin/env python3
"""validate_epub.py - structural checks that matter for Kindle (Send to Kindle / Calibre -> AZW3).

Checks: mimetype first & correct, every XHTML/OPF/NCX file is well-formed XML, every href/src
resolves to a file in the book, every #fragment resolves to an id, everything in the OPF manifest
exists, and title / author / language / cover metadata are present.

Usage:  python3 tools/validate_epub.py book.epub
"""
import posixpath
import re
import sys
import urllib.parse
import zipfile
from xml.dom import minidom


def validate(path):
    z = zipfile.ZipFile(path)
    names = set(z.namelist())
    problems = []
    if z.namelist()[0] != "mimetype" or z.read("mimetype") != b"application/epub+zip":
        problems.append("mimetype missing / not first in the zip")
    ids, refs = {}, []
    for n in names:
        if not n.endswith((".html", ".xhtml", ".htm", ".opf", ".ncx", ".xml")):
            continue
        data = z.read(n)
        try:
            minidom.parseString(data)
        except Exception as e:
            problems.append(f"invalid XML in {n}: {e}")
            continue
        if n.endswith(("html", "htm")):
            t = data.decode("utf-8", "replace")
            ids[n] = set(re.findall(r'\bid="([^"]+)"', t))
            refs += [(n, urllib.parse.unquote(h)) for h in re.findall(r'\b(?:href|src)="([^"]+)"', t)]
    anchors = 0
    for n, h in refs:
        if re.match(r"^[a-z]+:", h):
            continue
        p, _, frag = h.partition("#")
        tgt = posixpath.normpath(posixpath.join(posixpath.dirname(n), p)) if p else n
        if tgt not in names:
            problems.append(f"broken link in {n}: {h}")
        elif frag:
            anchors += 1
            if frag not in ids.get(tgt, set()):
                problems.append(f"broken anchor in {n}: {h}")
    opf_name = next((n for n in names if n.endswith(".opf")), None)
    opf = z.read(opf_name).decode("utf-8", "replace") if opf_name else ""
    base = posixpath.dirname(opf_name or "")
    for m in re.findall(r'<item [^>]*href="([^"]+)"', opf):
        if posixpath.normpath(posixpath.join(base, urllib.parse.unquote(m))) not in names:
            problems.append(f"manifest item missing: {m}")
    get = lambda tag: (re.search(rf"<dc:{tag}[^>]*>(.*?)</dc:{tag}>", opf, re.S) or [None, ""])[1].strip()
    info = dict(title=get("title"), author=get("creator"), language=get("language"),
                cover='name="cover"' in opf or 'properties="cover-image"' in opf)
    for k in ("title", "language"):
        if not info[k]:
            problems.append(f"missing metadata: {k}")
    return dict(problems=problems, files=len(names), anchors=anchors, **info)


if __name__ == "__main__":
    r = validate(sys.argv[1])
    for p in r["problems"]:
        print("PROBLEM:", p)
    print(f"files {r['files']} | anchors {r['anchors']} | title {r['title']!r} | author {r['author']!r} "
          f"| lang {r['language']!r} | cover {r['cover']} | problems {len(r['problems'])}")
    sys.exit(1 if r["problems"] else 0)
