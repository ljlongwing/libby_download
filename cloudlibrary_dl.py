#!/usr/bin/env python3
"""
cloudlibrary_dl.py – CloudLibrary (yourcloudlibrary.com) audiobook downloader.

EDUCATIONAL PURPOSES ONLY:
This tool is intended for personal, educational use with titles you have
borrowed from your own library. Redistribution is strictly prohibited.

Workflow
--------
1. Open a browser via Playwright (manual login on the first run; the session
   is saved afterwards).
2. List your current audiobook loans (the web app's own "My Books" JSON).
3. For each pick, open the CloudLibrary player and capture the two Findaway
   responses it makes: the book metadata and the playlist of MP3 URLs.
4. Download each MP3 (one file per chapter/part), tag it, and write a .cue.

Usage
-----
    python cloudlibrary_dl.py [--library ID] [--out DIR] [--template TMPL] [--headless]
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

import requests
from playwright.async_api import Page, async_playwright

from chirp_dl import ChirpDownloader, _parse_selection, _safe
from path_template import render_path_template

SESSION_FILE = Path.home() / ".cloudlibrary_session.json"
CONFIG_FILE = Path.home() / ".cloudlibrary_dl.json"  # remembers --library
EBOOK = "https://ebook.yourcloudlibrary.com"
LOANS_URL = (EBOOK + "/library/{lib}/mybooks/current?segment={seg}&pageSize=50"
             "&_data=routes%2Flibrary.%24name.mybooks.current")
LISTEN_URL = "https://audio.yourcloudlibrary.com/listen/{item_id}"


class CloudLibraryDownloader:
    # Generic helpers shared with the Chirp tool (none depend on Chirp state
    # beyond self.output_dir / self.metadata, which this class also keeps).
    _find_browser = ChirpDownloader._find_browser
    _prompt_selection = ChirpDownloader._prompt_selection
    _download_cover = ChirpDownloader._download_cover
    _apply_tags = ChirpDownloader._apply_tags

    def __init__(self, output_dir: str, library: str = "", headless: bool = False,
                 path_template: str = "{title}") -> None:
        self._base_output_dir = Path(output_dir)
        self._base_output_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir = self._base_output_dir
        self.library = library
        self.headless = headless
        self.path_template = path_template or "{title}"
        self.metadata: dict = {}

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    async def run(self) -> None:
        print("\n" + "=" * 60)
        print("  CloudLibrary Audiobook Downloader (Educational Use Only)")
        print("=" * 60 + "\n")

        if not self.library:
            self.library = _load_config().get("library", "")
        if not self.library:
            print("Your library's ID is the part after /library/ in its CloudLibrary web\n"
                  "address, e.g. ebook.yourcloudlibrary.com/library/pueblo/... -> pueblo")
            self.library = input("Library ID: ").strip().strip("/")
            if not self.library:
                return

        async with async_playwright() as pw:
            if not self.headless and sys.platform == "linux" and not os.environ.get("DISPLAY"):
                print("No X server detected; using headless mode (login will be impossible).")
                self.headless = True
            launch: dict = {"headless": self.headless,
                            "args": ["--disable-blink-features=AutomationControlled"]}
            browser_path = self._find_browser()
            if browser_path:
                launch["executable_path"] = browser_path
            browser = await pw.chromium.launch(**launch)
            context = await browser.new_context(
                storage_state=str(SESSION_FILE) if SESSION_FILE.exists() else None)
            page = await context.new_page()
            try:
                loans = await self._get_loans(context)
                if loans is None:
                    if self.headless:
                        print("Not logged in. Run once without --headless to log in.")
                        return
                    await page.goto(f"{EBOOK}/library/{self.library}/featured",
                                    wait_until="domcontentloaded", timeout=60_000)
                    print("\nClick 'Login' in the browser and sign in with your library card.")
                    await asyncio.to_thread(input, ">>> Press Enter here once you're logged in: ")
                    loans = await self._get_loans(context)
                    if loans is None:
                        print("Still not logged in (or wrong library ID). Exiting.")
                        return
                await context.storage_state(path=str(SESSION_FILE))
                _save_config({"library": self.library})

                books = [b for b in loans if b.get("mediaCategory") == "AudioBook"]
                if not books:
                    print("No audiobooks are currently checked out.")
                    return
                for b in books:
                    b["author"] = _contributors(b, narrator=False)

                while True:
                    selection = self._prompt_selection(books)
                    if not selection:
                        break
                    ok = failed = 0
                    for i, book in enumerate(selection, 1):
                        print(f"\n=== {i}/{len(selection)}: {book['title']} ===")
                        try:
                            await self._download_book(page, book)
                            ok += 1
                        except RuntimeError as e:
                            print(f"  {e}")
                            failed += 1
                    if len(selection) > 1:
                        print(f"\nDone: {ok} downloaded, {failed} failed.")
            finally:
                try:
                    await context.storage_state(path=str(SESSION_FILE))
                except Exception:
                    pass
                await browser.close()

    # ------------------------------------------------------------------
    # Loans
    # ------------------------------------------------------------------

    async def _get_loans(self, context) -> Optional[list[dict]]:
        """Current loans, or None when not logged in (the endpoint 500s then)."""
        items: list[dict] = []
        seg = 1
        while True:
            resp = await context.request.post(
                LOANS_URL.format(lib=self.library, seg=seg),
                form={"format": "", "sort": "BorrowedDateDescending"})
            if resp.status != 200:
                return None
            data = await resp.json()
            if "patronItems" not in data:
                return None
            items += data["patronItems"]
            if seg >= int(data.get("totalSegments") or 1):
                return items
            seg += 1

    # ------------------------------------------------------------------
    # Player capture + download
    # ------------------------------------------------------------------

    async def _capture_player(self, page: Page, item_id: str) -> tuple[dict, list[dict]]:
        """Open the player and return (audiobook metadata, playlist entries)."""
        got: dict = {}

        async def on_response(resp):
            url = resp.url
            if "api.findawayworld.com/v4/" not in url or resp.status != 200:
                return
            try:
                if url.endswith("/playlists"):
                    got["playlist"] = (await resp.json())["playlist"]
                elif "/audiobooks/" in url and "/accounts/" in url:
                    got["meta"] = (await resp.json())["audiobook"]
            except Exception:
                pass

        page.on("response", on_response)
        try:
            for attempt in range(1, 4):
                # The player page sometimes 500s transiently; a reload fixes it.
                resp = await page.goto(LISTEN_URL.format(item_id=item_id),
                                       wait_until="domcontentloaded", timeout=60_000)
                for _ in range(30):
                    if "meta" in got and "playlist" in got:
                        return got["meta"], got["playlist"]
                    await page.wait_for_timeout(500)
                print(f"  Player didn't load (HTTP {resp.status if resp else '?'}), "
                      f"attempt {attempt}/3.")
        finally:
            page.remove_listener("response", on_response)
        raise RuntimeError("Could not read the playlist from the CloudLibrary player.")

    async def _download_book(self, page: Page, book: dict) -> None:
        meta, playlist = await self._capture_player(page, book["itemId"])
        title = meta.get("title") or book["title"]
        book_name = _safe(title)
        self.metadata = {
            "title": title,
            "author": ", ".join(meta.get("authors") or []) or book.get("author", ""),
            "narrator": ", ".join(meta.get("narrators") or []) or _contributors(book, narrator=True),
            "cover_url": meta.get("cover_url") or book.get("imageLink", ""),
        }
        self.output_dir = self._base_output_dir / render_path_template(
            self.path_template,
            {**self.metadata, "service": "cloudlibrary", "slug": book["itemId"],
             "year": meta.get("street_date") or book.get("publishedDate", ""),
             "language": meta.get("language", "")})
        self.output_dir.mkdir(parents=True, exist_ok=True)
        print(f"  {len(playlist)} file(s) -> {self.output_dir.resolve()}")

        cover = self._download_cover()
        multi_part = len({p.get("part_number") for p in playlist}) > 1
        cue = ["REM GENRE Audiobook", f'REM DATE {time.strftime("%Y")}',
               f'PERFORMER "{self.metadata["author"]}"', f'TITLE "{title}"']
        for n, entry in enumerate(playlist, 1):
            ch = entry.get("chapter_number", n)
            ch_title = (f"Part {entry.get('part_number')}, Chapter {ch}" if multi_part
                        else f"Chapter {ch}")
            path = self.output_dir / f"{book_name}-Part{n:03d}.mp3"
            if not path.exists():
                print(f"  [{n}/{len(playlist)}] {ch_title}", flush=True)
                _download(entry["url"], path)
                self._apply_tags(path, n, len(playlist), ch_title, cover)
            cue += [f'FILE "{path.name}" MP3', f"  TRACK {n:02d} AUDIO",
                    f'    TITLE "{ch_title}"', "    INDEX 01 00:00:00"]
        (self.output_dir / f"{book_name}.cue").write_text("\n".join(cue), encoding="utf-8")
        print(f"  Done: {book_name}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _download(url: str, path: Path) -> None:
    """Stream to <file>.part and rename, so an interrupted download is never
    mistaken for a finished one on the next run."""
    tmp = path.with_name(path.name + ".part")
    try:
        with requests.get(url, stream=True, timeout=(15, 60)) as r:
            r.raise_for_status()
            expected = int(r.headers.get("Content-Length") or 0)
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(256 * 1024):
                    f.write(chunk)
        if expected and tmp.stat().st_size != expected:
            raise RuntimeError(f"Incomplete download for {path.name}.")
        tmp.replace(path)
    except requests.RequestException as e:
        raise RuntimeError(f"Download failed for {path.name}: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)


def _contributors(book: dict, narrator: bool) -> str:
    """Loan-list names are 'Last, First'; flip them for tags/folders."""
    names = [c["name"] for c in book.get("contributors") or []
             if (c.get("role") == "Narrator") == narrator]
    return ", ".join(" ".join(reversed(n.split(", ", 1))) for n in names)


def _load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Download your CloudLibrary audiobook loans.")
    parser.add_argument("--library", default="",
                        help="Library ID from its CloudLibrary address (…/library/<ID>/); remembered")
    parser.add_argument("--out", default="./cloudlibrary_downloads")
    parser.add_argument("--template", default="{title}", metavar="TMPL",
                        help='Sub-folder layout under --out, e.g. "{author}/{title}"')
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()

    dl = CloudLibraryDownloader(args.out, library=args.library, headless=args.headless,
                                path_template=args.template)
    try:
        asyncio.run(dl.run())
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        try:
            input("\nPress Enter to exit...")
        except EOFError:
            pass
