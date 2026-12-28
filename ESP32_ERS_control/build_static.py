#!/usr/bin/env python3
"""Génère les assets statiques déployés sur l'ESP32.

La page principale est légère (sans le long texte d'explications), référence
style.css séparément, et le JavaScript est découpé en plusieurs petits
fichiers : chaque réponse HTTP reste petite pour ne pas saturer le tas lwIP
de l'ESP32 avec un client lent/WAN. Les explications sont servies par /aide
et la section État/mémoire par /etat.
"""
import gzip
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent / "static"
JS_CHUNK_GZ = 2400


def split_js_top(text):
    """Découpe le JS aux frontières de niveau supérieur (accolades à 0)."""
    segments = []
    depth = 0
    state = 0  # 0 normal, 1 simple quote, 2 double quote, 3 line comment, 4 block
    esc = False
    start = 0
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if state == 0:
            if c == "'":
                state = 1
            elif c == '"':
                state = 2
            elif c == "/" and i + 1 < n and text[i + 1] == "/":
                state = 3
                i += 1
            elif c == "/" and i + 1 < n and text[i + 1] == "*":
                state = 4
                i += 1
            elif c in "{([":
                depth += 1
            elif c in "})]":
                if depth > 0:
                    depth -= 1
            elif c == "\n" and depth == 0:
                if i + 1 < n and text[i + 1] not in " \t\r\n})]":
                    segments.append(text[start:i + 1])
                    start = i + 1
        elif state in (1, 2):
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif (state == 1 and c == "'") or (state == 2 and c == '"'):
                state = 0
        elif state == 3:
            if c == "\n":
                state = 0
        elif state == 4:
            if c == "*" and i + 1 < n and text[i + 1] == "/":
                state = 0
                i += 1
        i += 1
    if start < n:
        segments.append(text[start:])
    return segments


def split_js_chunks(text):
    chunks = []
    cur = ""
    for seg in split_js_top(text):
        cand = cur + seg
        if cur and len(gzip.compress(cand.encode(), 9, mtime=0)) > JS_CHUNK_GZ:
            chunks.append(cur)
            cur = seg
        else:
            cur = cand
    if cur:
        chunks.append(cur)
    return chunks


def main():
    template = (BASE / "index.template.html").read_text(encoding="utf-8")
    js = (BASE / "app.js").read_text(encoding="utf-8")
    start = template.index('<div class="card">\n<h2>Explications des paramètres</h2>')
    tail = template.index('</div>\n<script src=', start)
    explain_card = template[start:tail]
    page = template[:start] + template[tail:]
    chunks = split_js_chunks(js)
    tags = "\n".join(
        '<script src="/app_%d.js?v=7"></script>' % i for i in range(len(chunks)))
    page = re.sub(r'<script src="/app\.js(?:\?v=\d+)?"></script>', tags, page,
                  count=1)
    (BASE / "index.html").write_text(page, encoding="utf-8")
    for old in BASE.glob("app_*.js*"):
        old.unlink()
    for i, chunk in enumerate(chunks):
        (BASE / ("app_%d.js" % i)).write_text(chunk, encoding="utf-8")
        (BASE / ("app_%d.js.gz" % i)).write_bytes(
            gzip.compress(chunk.encode(), 9, mtime=0))
    css_href = "/style.css?v=6"
    m = re.search(r'<link rel="stylesheet" href="(/style\.css[^"]*)">', template)
    if m:
        css_href = m.group(1)
    aide = (
        '<!DOCTYPE html>\n<html>\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        '<title>Frisquet-ERS-control — Aide</title>\n'
        '<link rel="stylesheet" href="' + css_href + '">\n</head>\n<body>\n'
        '<div class="wrap">\n<p class="sub"><a href="/">← Retour</a></p>\n'
        + explain_card + '</div>\n</body>\n</html>\n'
    )
    (BASE / "aide.html").write_text(aide, encoding="utf-8")
    etat_tpl = (BASE / "etat.template.html").read_text(encoding="utf-8")
    (BASE / "etat.html").write_text(etat_tpl, encoding="utf-8")
    for name in ("index.html", "aide.html", "etat.html", "app.js", "etat.js",
                 "style.css"):
        data = (BASE / name).read_bytes()
        (BASE / (name + ".gz")).write_bytes(gzip.compress(data, 9, mtime=0))
    print("Static assets generated in", BASE, "(%d JS chunks)" % len(chunks))


if __name__ == "__main__":
    main()
