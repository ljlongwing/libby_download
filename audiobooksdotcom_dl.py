#!/usr/bin/env python3
"""List owned audiobooks from an Audiobooks.com account."""

import argparse
import asyncio
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from string import Formatter
from typing import Optional
from urllib.parse import urljoin, urlparse

import requests
from mutagen.id3 import APIC, TALB, TIT2, TPE1, TPE2, TRCK, ID3
from mutagen.mp4 import MP4, MP4Cover
from mutagen.mp3 import MP3
from playwright.async_api import Page, TimeoutError as PlaywrightTimeoutError, async_playwright


BASE_URL = "https://www.audiobooks.com"
LOGIN_URL = f"{BASE_URL}/login"
LIBRARY_URL = f"{BASE_URL}/#my-books"
SESSION_FILE = Path.home() / ".audiobooksdotcom_session.json"
OUTPUT_TEMPLATE_TAGS = ("title", "author", "service", "book_id")


def _output_template_tags(template: str) -> set[str]:
    tags: set[str] = set()
    try:
        parts = list(Formatter().parse(template))
    except ValueError as exc:
        raise ValueError(f"Invalid --out expression: {exc}") from exc

    for _, field_name, format_spec, conversion in parts:
        if field_name is None:
            continue
        if field_name not in OUTPUT_TEMPLATE_TAGS:
            valid_tags = ", ".join(f"{{{tag}}}" for tag in OUTPUT_TEMPLATE_TAGS)
            raise ValueError(
                f"Unknown --out expression tag {{{field_name}}}. "
                f"Valid expression tags: {valid_tags}."
            )
        if format_spec or conversion:
            raise ValueError(
                "Use simple --out expression tags without conversions or format specs."
            )
        tags.add(field_name)
    return tags


def _validate_output_template_arg(template: str) -> str:
    try:
        _output_template_tags(template)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return template


class _OwnedBooksParser(HTMLParser):
    """Extract book cards only from Audiobooks.com's #my-books section."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.books: list[dict[str, str]] = []
        self._in_library = False
        self._library_div_depth = 0
        self._book_div_depth: Optional[int] = None
        self._book: Optional[dict[str, str]] = None
        self._capture: Optional[tuple[str, str, list[str]]] = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())

        if not self._in_library:
            if tag == "div" and attributes.get("id") == "my-books":
                self._in_library = True
                self._library_div_depth = 1
            return

        if tag == "div":
            self._library_div_depth += 1
            if self._book is None and "book" in classes:
                self._book_div_depth = self._library_div_depth
                self._book = {
                    "book_id": "",
                    "title": "",
                    "author": "",
                    "cover_url": "",
                    "stream_url": "",
                    "service": "Audiobooksdotcom",
                }

        if self._book is None:
            return

        if tag == "a" and attributes.get("data-bookid"):
            self._book["book_id"] = attributes["data-bookid"] or ""
        if "book__cover" in classes:
            cover_match = re.search(
                r"""url\(\s*['"]?([^'")]+)['"]?\s*\)""",
                attributes.get("style") or "",
                re.IGNORECASE,
            )
            if cover_match:
                self._book["cover_url"] = urljoin(BASE_URL, cover_match.group(1).strip())
        if "book__info__title" in classes:
            self._capture = ("title", tag, [])
            self._book["title"] = attributes.get("title") or ""
        elif "book__info__author" in classes:
            self._capture = ("author", tag, [])

    def handle_data(self, data: str) -> None:
        if self._capture is not None:
            self._capture[2].append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._capture is not None and self._capture[1] == tag:
            field, _, chunks = self._capture
            if self._book is not None:
                text = " ".join(" ".join(chunks).split())
                if text and (field != "title" or not self._book["title"]):
                    self._book[field] = text
            self._capture = None

        if not self._in_library or tag != "div":
            return

        if self._book is not None and self._library_div_depth == self._book_div_depth:
            book = self._book
            if re.fullmatch(r"\d+", book["book_id"]) and book["title"]:
                self.books.append(book)
            self._book = None
            self._book_div_depth = None

        self._library_div_depth -= 1
        if self._library_div_depth == 0:
            self._in_library = False


def _parse_owned_books(html: str) -> list[dict[str, str]]:
    parser = _OwnedBooksParser()
    parser.feed(html)
    return sorted(parser.books, key=lambda book: book["title"].casefold())


class AudiobooksdotcomDownloader:
    def __init__(
        self,
        output_dir: str = "./audiobooksdotcom_downloads",
        headless: bool = False,
    ) -> None:
        self.output_template = output_dir
        self._output_template_tags = _output_template_tags(output_dir)
        self.output_dir = Path(output_dir)
        if not self._output_template_tags:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        self.headless = headless

    def _book_output_dir(self, book: dict[str, str]) -> Path:
        if self._output_template_tags:
            values = {
                tag: _safe(book.get(tag, "")) or "Unknown"
                for tag in OUTPUT_TEMPLATE_TAGS
            }
            for tag, value in values.items():
                if value in {".", ".."}:
                    values[tag] = "Unknown"
            book_dir = Path(self.output_template.format_map(values))
        else:
            book_dir = self.output_dir / _safe(book.get("title", ""))
        book_dir.mkdir(parents=True, exist_ok=True)
        return book_dir

    async def run(self) -> None:
        print("\n" + "=" * 60)
        print("  Audiobooks.com Audiobook Downloader (Educational Use Only)")
        print("=" * 60 + "\n")

        async with async_playwright() as playwright:
            browser_path = self._find_browser()
            if not self.headless and sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
                print("No X server detected; using headless mode.")
                self.headless = True

            launch_options: dict = {"headless": self.headless}
            if browser_path:
                launch_options["executable_path"] = browser_path
            browser = await playwright.chromium.launch(**launch_options)
            context_options: dict = {}
            if SESSION_FILE.exists():
                context_options["storage_state"] = str(SESSION_FILE)
            context = await browser.new_context(**context_options)
            page = await context.new_page()

            try:
                books: list[dict[str, str]] = []
                if SESSION_FILE.exists():
                    try:
                        books = await self._load_library(page)
                    except RuntimeError:
                        print("The saved session could not load My Library; sign in again.")
                if not books and not self.headless:
                    await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60_000)
                    print(
                        "\nLog in to your Audiobooks.com account in the browser. "
                        "When you are signed in, return here."
                    )
                    await asyncio.to_thread(input, ">>> Press Enter to load your library: ")
                    books = await self._load_library(page)

                if not books:
                    print(
                        "No owned books were found under My Library. "
                        "If you own titles, verify that the saved session is still valid."
                    )
                    return

                selection = self._prompt_selection(books)
                for book in selection or []:
                    self._download_cover(book)
                    await self._open_book(page, book)
            finally:
                try:
                    await context.storage_state(path=str(SESSION_FILE))
                except Exception:
                    print("Warning: the Audiobooks.com session could not be saved.")
                await browser.close()

    async def _load_library(self, page: Page) -> list[dict[str, str]]:
        try:
            await page.goto(LIBRARY_URL, wait_until="domcontentloaded", timeout=60_000)
            await page.wait_for_selector("#my-books", timeout=15_000)
            return _parse_owned_books(await page.content())
        except Exception as exc:
            raise RuntimeError("Could not load the Audiobooks.com library page.") from exc

    def _prompt_selection(
        self, books: list[dict[str, str]]
    ) -> Optional[list[dict[str, str]]]:
        """Return selected book entries, or None when the user quits."""
        print(f"\nFound {len(books)} owned audiobook(s):\n")
        for index, book in enumerate(books, 1):
            author = f"  –  {book['author']}" if book["author"] else ""
            print(f"  {index:3}. {book['title']}{author}")
        print()

        while True:
            raw = input(
                f"Select [1-{len(books)}] (e.g. 2 or 1,3,5-8), "
                "'a' for all, or q to quit: "
            ).strip()
            if raw.lower() == "q":
                return None
            if raw.lower() == "a":
                return list(books)

            indices = _parse_selection(raw, len(books))
            if indices:
                return [books[index] for index in indices]
            print(
                f"  Enter number(s) between 1 and {len(books)} (e.g. 2 or 1,3,5-8), "
                "'a' for all, or q to quit."
            )

    def _find_browser(self) -> Optional[str]:
        candidates = [
            # Linux
            #Path("/usr/bin/brave-browser"),
            #Path("/usr/bin/brave"),
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/google-chrome-stable"),
            #Path("/usr/bin/chromium-browser"),
            Path("/usr/bin/chromium"),
            # Windows
            #Path(r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"),
            #Path.home() / r"AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe",
            #Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            # macOS
            #Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
            #Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
        return next((str(p) for p in candidates if p.exists()), None)

    def _download_cover(self, book: dict[str, str]) -> Optional[Path]:
        cover_url = book.get("cover_url")
        if not cover_url:
            print(f"  Warning: no cover URL found for {book.get('title') or 'Unknown'}.")
            return None

        book_dir = self._book_output_dir(book)
        cover_path = book_dir / "coverArt.jpg"
        if cover_path.exists():
            return cover_path

        try:
            response = requests.get(cover_url, timeout=30)
            response.raise_for_status()
            cover_path.write_bytes(response.content)
            print(f"  Downloaded cover: {cover_path}")
            return cover_path
        except requests.RequestException as exc:
            print(f"  Warning: cover download failed for {book.get('title') or 'Unknown'}: {exc}")
            return None

    def _download_book(self, book: dict[str, str]) -> Optional[Path]:
        stream_url = book.get("stream_url", "")
        if not stream_url:
            print(f"  Warning: no stream URL found for {book.get('title') or 'Unknown'}.")
            return None
        ext = PurePosixPath(urlparse(stream_url).path).suffix
        print(f"stream ext {ext}", flush=True)

        book_dir = self._book_output_dir(book)
        book_path = book_dir / f"{_safe(book.get('title', ''))}{ext}"
        print(f"book_path {book_path}", flush=True)

        if book_path.exists():
            return book_path
        
        try:
            # 10s to establish connection; 30s max stall between data packets
            with requests.get(stream_url, stream=True, timeout=(10, 30)) as response:
                response.raise_for_status()
                total_bytes = int(response.headers.get("Content-Length", 0))
                downloaded = 0

                with open(book_path, "wb") as f:
                    for chunk in response.iter_content(chunk_size=1024 * 256):  # 256 KB
                        if not chunk:
                            continue
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total_bytes:
                            pct = downloaded * 100 / total_bytes
                            print(
                                f"\r  Downloading: {downloaded / 1_048_576:.1f} / "
                                f"{total_bytes / 1_048_576:.1f} MB ({pct:.1f}%)",
                                end="",
                                flush=True,
                            )
                        else:
                            print(
                                f"\r  Downloading: {downloaded / 1_048_576:.1f} MB",
                                end="",
                                flush=True,
                            )
            print()  # newline after progress line finishes
            print(f"  Downloaded audiofile: {book_path}")
            return book_path
        except requests.RequestException as exc:
            print(f"\n  Warning: audiofile download failed for {book.get('title') or 'Unknown'}: {exc}")
            if book_path.exists():
                book_path.unlink()  # remove incomplete file on failure
            return None

    async def _discover_stream_url(
        self, page: Page, book: dict[str, str]
    ) -> Optional[str]:
        book_id = book.get("book_id", "")
        if not re.fullmatch(r"\d+", book_id):
            print(f"  Warning: cannot open player for {book.get('title') or 'Unknown'}; invalid book ID.")
            return None

        book_card = page.locator(
            "div.book", has=page.locator(f'a[data-bookid="{book_id}"]')
        ).first
        play_btn = book_card.locator("a.book__play-book-btn").first

        try:
            await book_card.wait_for(state="visible", timeout=10_000)
            await play_btn.wait_for(state="attached", timeout=10_000)

            async with page.expect_popup(timeout=15_000) as popup_info:
                await play_btn.dispatch_event("click")

            popup = await popup_info.value
            await popup.wait_for_load_state("domcontentloaded", timeout=15_000)
            print(f"  Opened audiobook player for {book.get('title') or 'Unknown'}.")

            audio_el = popup.locator('audio#jp_audio_0[src*="stream.audiobooks.com"]')
            await audio_el.wait_for(state="attached", timeout=15_000)
            stream_url = await audio_el.get_attribute("src")
            print("Stream URL:", stream_url or "", flush=True)
            return stream_url
        except PlaywrightTimeoutError as exc:
            print(
                f"  Warning: could not open the player for "
                f"{book.get('title') or 'Unknown'}: {exc}"
            )
            return None

    async def _open_book(self, page: Page, book: dict[str, str]) -> bool:
        stream_url = await self._discover_stream_url(page, book)
        if not stream_url:
            return False
        book["stream_url"] = stream_url
        self._download_book(book)
        return True

    async def _click_if_exists(self, page: Page, selector: str) -> bool:
        try:
            # Check main page
            loc = page.locator(selector).first
            if await loc.count() > 0 and await loc.is_visible():
                await loc.click(timeout=5_000)
                return True
            
            # Check frames
            for frame in page.frames:
                if frame == page.main_frame:
                    continue
                try:
                    loc = frame.locator(selector).first
                    if await loc.count() > 0 and await loc.is_visible():
                        await loc.click(timeout=5_000)
                        return True
                except Exception:
                    continue
        except Exception:
            pass
        return False


    # ------------------------------------------------------------------
    # Tagging
    # ------------------------------------------------------------------

    def _apply_tags(
        self, path: Path, track: int, total: int, chapter_title: str, cover: Optional[Path]
    ) -> None:
        try:
            title = self.metadata.get("title", "Unknown Title")
            author = self.metadata.get("author", "Unknown Author")
            narrator = self.metadata.get("narrator", "")

            if path.suffix.lower() == ".m4a":
                audio = MP4(str(path))
                audio["\xa9nam"] = [chapter_title or f"{title} - Part {track}"]
                audio["\xa9alb"] = [title]
                audio["\xa9ART"] = [author]
                audio["trkn"] = [(track, total)]
                if narrator:
                    audio["\xa9wrt"] = [narrator]
                if cover:
                    audio["covr"] = [MP4Cover(cover.read_bytes(), imageformat=MP4Cover.FORMAT_JPEG)]
                audio.save()
            else:
                audio = MP3(str(path), ID3=ID3)
                if audio.tags is None: audio.add_tags()
                tags = audio.tags
                tags.add(TIT2(encoding=3, text=chapter_title or f"{title} - Part {track}"))
                tags.add(TALB(encoding=3, text=title))
                tags.add(TPE1(encoding=3, text=author))
                tags.add(TRCK(encoding=3, text=f"{track}/{total}"))
                if narrator:
                    tags.add(TPE2(encoding=3, text=narrator))
                if cover:
                    tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover.read_bytes()))
                audio.save()
        except Exception as e:
            print(f"    Warning: Tagging failed: {e}")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _safe(s: str) -> str:
    if not s: return "Unknown"
    return re.sub(r'[\\/*?:"<>|]', "", s).strip()[:80]

def _parse_selection(raw: str, count: int) -> Optional[list[int]]:
    """Parse numbers and ranges into a deduplicated list of 0-based indices."""
    indices: list[int] = []
    seen: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        match = re.fullmatch(r"(\d+)-(\d+)", part)
        if match:
            start, end = map(int, match.groups())
            if start > end:
                start, end = end, start
            numbers = range(start, end + 1)
        elif part.isdigit():
            numbers = (int(part),)
        else:
            return None
        for number in numbers:
            index = number - 1
            if not 0 <= index < count:
                return None
            if index not in seen:
                seen.add(index)
                indices.append(index)
    return indices or None


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--out",
        default="./audiobooksdotcom_downloads",
        type=_validate_output_template_arg,
    )
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()

    downloader = AudiobooksdotcomDownloader(args.out, headless=args.headless)
    try:
        asyncio.run(downloader.run())
    except RuntimeError:
        import traceback
        traceback.print_exc()
    finally:
        # Keep the window open (e.g. when double-clicking the standalone
        # .exe) so warnings/errors in the output above stay visible.
        try:
            input("\nPress Enter to exit...")
        except EOFError:
            pass
