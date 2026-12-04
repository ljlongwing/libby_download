#!/usr/bin/env python3
"""List owned audiobooks from an Audiobooks.com account."""

import argparse
import asyncio
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional

from playwright.async_api import Page, async_playwright


BASE_URL = "https://www.audiobooks.com"
LOGIN_URL = f"{BASE_URL}/login"
LIBRARY_URL = f"{BASE_URL}/#my-books"
SESSION_FILE = Path.home() / ".audiobooksdotcom_session.json"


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
                self._book = {"book_id": "", "title": "", "author": ""}

        if self._book is None:
            return

        if tag == "a" and attributes.get("data-bookid"):
            self._book["book_id"] = attributes["data-bookid"] or ""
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


class AudiobooksdotcomLibrary:
    def __init__(self, headless: bool = False) -> None:
        self.headless = headless

    async def run(self) -> None:
        print("\n" + "=" * 60)
        print("  Audiobooks.com Owned Library")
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
                    print(
                        f"\nTitle: {book['title']}\n"
                        f"Author: {book['author'] or 'Unknown'}\n"
                        f"Book ID: {book['book_id']}"
                    )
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

    @staticmethod
    def _find_browser() -> Optional[str]:
        candidates = [
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/google-chrome-stable"),
            Path("/usr/bin/chromium"),
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe",
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
        return next((str(path) for path in candidates if path.exists()), None)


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
    parser.add_argument("--headless", action="store_true")
    arguments = parser.parse_args()

    try:
        asyncio.run(AudiobooksdotcomLibrary(headless=arguments.headless).run())
    except RuntimeError as exc:
        print(f"Library listing stopped: {exc}")
    finally:
        try:
            input("\nPress Enter to exit...")
        except EOFError:
            pass
