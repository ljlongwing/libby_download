"""Shared ``--template`` folder layout for all downloaders (libby/chirp/fabuly)."""
from __future__ import annotations

import re
from pathlib import Path

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

TEMPLATE_TOKENS = ("title", "author", "author_initial", "year", "decade",
                   "genre", "language", "source", "service", "narrator", "slug")
_TOKEN_RE = re.compile(r"\{(\w+)\}")


def _san(s: str) -> str:
    s = _UNSAFE.sub("", s or "").strip().strip(".")
    return re.sub(r"\s+", " ", s)[:150]


def render_path_template(template: str, meta: dict) -> Path:
    """Turn a folder template like ``{author}/{title}`` into a relative Path.

    Tokens come from ``meta`` (each value is sanitised).  ``/`` and ``\\``
    split into sub-folders.  A path segment that renders empty (e.g.
    ``{genre}`` for a LibriVox book) is dropped rather than left blank.
    """
    author = str(meta.get("author") or "")
    year = re.sub(r"\D", "", str(meta.get("year") or ""))[:4]
    tokens = {
        "title": str(meta.get("title") or ""),
        "author": author,
        "author_initial": next((c.upper() for c in author if c.isalpha()), "#"),
        "year": year,
        "decade": (year[:3] + "0s") if len(year) == 4 else "",
        "genre": str(meta.get("genre") or "").split(";")[0].strip(),
        "language": str(meta.get("language") or ""),
        "source": str(meta.get("source") or ""),
        "service": str(meta.get("service") or ""),
        "narrator": str(meta.get("narrators") or meta.get("narrator") or "")
                    .split(";")[0].strip(),
        "slug": str(meta.get("slug") or meta.get("bookId")
                    or (f"lv{meta['librivox_id']}" if "librivox_id" in meta else "")),
    }
    segments = []
    for seg in re.split(r"[\\/]+", template.strip()):
        rendered = _TOKEN_RE.sub(lambda m: tokens.get(m.group(1), m.group(0)), seg)
        clean = _san(rendered)
        if clean:
            segments.append(clean)
    if not segments:
        segments = [_san(tokens["title"]) or "book"]
    return Path(*segments)


if __name__ == "__main__":  # self-check
    m = {"title": "A/B: C.", "author": "Doe, Jane", "service": "libby", "slug": "123"}
    assert render_path_template("{title}", m) == Path("AB C")
    assert render_path_template("{service}/{author}/{title} [{slug}]", m) == \
        Path("libby", "Doe, Jane", "AB C. [123]")
    assert render_path_template("{genre}/{title}", m) == Path("AB C")  # empty segment dropped
    assert render_path_template("../{title}", m) == Path("AB C")       # no escaping --out
    print("ok")
