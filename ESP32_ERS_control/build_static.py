#!/usr/bin/env python3
"""Génère les assets statiques déployés sur l'ESP32.

La page / est servie avec le CSS et le JS intégrés dans un seul fichier HTML :
cela évite au navigateur d'ouvrir plusieurs connexions TCP simultanées lors du
chargement (le tas lwIP de l'ESP32 est très limité et se fragmente). Les
fichiers style.css et app.js restent servis séparément pour compatibilité.
"""
import gzip
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent / "static"


def main():
    template = (BASE / "index.template.html").read_text(encoding="utf-8")
    css = (BASE / "style.css").read_text(encoding="utf-8")
    js = (BASE / "app.js").read_text(encoding="utf-8")
    page = re.sub(
        r'<link rel="stylesheet" href="/style\.css[^"]*">',
        '<link rel="icon" href="data:,">\n<style>\n' + css + "\n</style>",
        template, count=1)
    page = re.sub(
        r'<script src="/app\.js[^"]*"></script>',
        "<script>\n" + js + "\n</script>",
        page, count=1)
    (BASE / "index.html").write_text(page, encoding="utf-8")
    for name in ("index.html", "app.js", "style.css"):
        data = (BASE / name).read_bytes()
        (BASE / (name + ".gz")).write_bytes(gzip.compress(data, 9, mtime=0))
    print("Static assets generated in", BASE)


if __name__ == "__main__":
    main()
