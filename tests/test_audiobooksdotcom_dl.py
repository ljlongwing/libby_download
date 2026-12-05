import asyncio

import pytest

from audiobooksdotcom_dl import (
    LIBRARY_URL,
    AudiobooksdotcomDownloader,
    _parse_owned_books,
)


class _FakePage:
    def __init__(self, html):
        self.html = html
        self.visited_url = None
        self.waited_for = None

    async def goto(self, url, **kwargs):
        self.visited_url = url

    async def wait_for_selector(self, selector, **kwargs):
        self.waited_for = selector

    async def content(self):
        return self.html


def test_parse_owned_books_ignores_books_outside_my_books():
    html = """
    <div class="book">
      <a data-bookid="1"><h6 class="book__info__title">Suggested</h6></a>
    </div>
    <div id="my-books">
      <div class="row">
        <div class="book">
          <a data-bookid="321124" href="/audiobook/murder-for-christmas/321124">
            <h6 class="book__info__title" title="Murder for Christmas">Murder for Christmas</h6>
            <small class="book__info__author">Francis Duncan</small>
          </a>
        </div>
      </div>
    </div>
    <div class="book">
      <a data-bookid="2"><h6 class="book__info__title">Another suggestion</h6></a>
    </div>
    """

    books = _parse_owned_books(html)

    assert books == [
        {
            "book_id": "321124",
            "title": "Murder for Christmas",
            "author": "Francis Duncan",
            "cover_url": "",
            "stream_url": "",
            "service": "Audiobooksdotcom",
        }
    ]


def test_parse_owned_books_extracts_cover_url():
    html = """
    <div id="my-books">
      <div class="book">
        <div class="book__cover" style="background: #b27d71 url(//covers.audiobooks.com/images/covers/full/9781963191424.jpg) no-repeat top center / contain;"></div>
        <a data-bookid="321124">
          <h6 class="book__info__title" title="Murder for Christmas"></h6>
        </a>
      </div>
    </div>
    """

    books = _parse_owned_books(html)

    assert books[0]["cover_url"] == (
        "https://covers.audiobooks.com/images/covers/full/9781963191424.jpg"
    )


def test_download_cover_saves_to_book_subdirectory(tmp_path, monkeypatch):
    class _Response:
        content = b"cover bytes"

        def raise_for_status(self):
            pass

    requested = []
    monkeypatch.setattr(
        "audiobooksdotcom_dl.requests.get",
        lambda url, timeout: (requested.append((url, timeout)) or _Response()),
    )
    downloader = AudiobooksdotcomDownloader(str(tmp_path))

    cover_path = downloader._download_cover(
        {
            "title": "Murder for Christmas",
            "cover_url": "https://covers.audiobooks.com/cover.jpg",
        }
    )

    assert cover_path == tmp_path / "Murder for Christmas" / "coverArt.jpg"
    assert cover_path.read_bytes() == b"cover bytes"
    assert requested == [("https://covers.audiobooks.com/cover.jpg", 30)]


def test_download_cover_uses_output_template(tmp_path, monkeypatch):
    class _Response:
        content = b"cover bytes"

        def raise_for_status(self):
            pass

    monkeypatch.setattr("audiobooksdotcom_dl.requests.get", lambda *args, **kwargs: _Response())
    output_template = str(tmp_path / "{service}" / "{author}" / "{title}_{book_id}")
    downloader = AudiobooksdotcomDownloader(output_template)

    cover_path = downloader._download_cover(
        {
            "title": "Murder for Christmas",
            "author": "Francis Duncan",
            "service": "Audiobooksdotcom",
            "book_id": "321124",
            "cover_url": "https://covers.audiobooks.com/cover.jpg",
        }
    )

    assert cover_path == (
        tmp_path
        / "Audiobooksdotcom"
        / "Francis Duncan"
        / "Murder for Christmas_321124"
        / "coverArt.jpg"
    )


def test_output_template_rejects_unknown_tag_with_valid_tags_list(tmp_path):
    with pytest.raises(ValueError, match=r"Valid expression tags: \{title\}, \{author\}, \{service\}, \{book_id\}"):
        AudiobooksdotcomDownloader(str(tmp_path / "{publisher}"))


def test_open_book_dispatches_click_and_opens_player_popup(monkeypatch):
    class _Locator:
        def __init__(self):
            self.hovered = False
            self.clicked = False
            self.locators = []

        @property
        def first(self):
            return self

        def locator(self, selector):
            self.locators.append(selector)
            return _Locator()

        async def wait_for(self, **kwargs):
            pass

        async def hover(self, **kwargs):
            self.hovered = True

        async def click(self, **kwargs):
            self.clicked = True

        async def dispatch_event(self, event, **kwargs):
            self.clicked = True

        async def get_attribute(self, name):
            return "https://stream.audiobooks.com/test.mp3"

    class _Popup:
        async def wait_for_load_state(self, *args, **kwargs):
            pass

        def locator(self, selector):
            return _Locator()

    class _PopupInfo:
        @property
        async def value(self):
            return _Popup()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    class _Page:
        def __init__(self):
            self.locator_calls = []
            self.card = _Locator()
            self.play_button = _Locator()

        def locator(self, selector, **kwargs):
            self.locator_calls.append((selector, kwargs))
            if selector == "div.book":
                return self.card
            return _Locator()

        def expect_popup(self, **kwargs):
            return _PopupInfo()

    page = _Page()
    page.card.locator = lambda selector: page.play_button

    downloader = AudiobooksdotcomDownloader()
    monkeypatch.setattr(downloader, "_download_book", lambda book: None)

    opened = asyncio.run(
        downloader._open_book(
            page, {"book_id": "321124", "title": "Murder for Christmas"}
        )
    )

    assert opened is True
    assert page.locator_calls[0][0] == 'a[data-bookid="321124"]'
    assert page.locator_calls[1][0] == "div.book"
    assert page.locator_calls[1][1]["has"] is not None
    assert page.play_button.clicked is True


def test_open_book_skips_invalid_book_id(capsys):
    class _Page:
        def locator(self, *args, **kwargs):
            raise AssertionError("invalid IDs should not be used in a selector")

    opened = asyncio.run(
        AudiobooksdotcomDownloader()._open_book(_Page(), {"book_id": "bad"})
    )

    assert opened is False
    assert "invalid book ID" in capsys.readouterr().out


def test_parse_owned_books_returns_empty_for_no_owned_cards():
    assert _parse_owned_books('<div id="my-books"><div>No books yet</div></div>') == []


def test_load_library_navigates_to_my_books_and_waits_for_section():
    page = _FakePage(
        '<div id="my-books"><div class="book"><a data-bookid="9">'
        '<h6 class="book__info__title" title="Owned Title"></h6>'
        '</a></div></div>'
    )

    books = asyncio.run(AudiobooksdotcomDownloader()._load_library(page))

    assert page.visited_url == LIBRARY_URL
    assert page.waited_for == "#my-books"
    assert books[0]["book_id"] == "9"
    assert books[0]["title"] == "Owned Title"


def test_prompt_selection_accepts_numbers_and_ranges(monkeypatch):
    books = [{"title": f"Book {index}", "author": ""} for index in range(1, 5)]
    responses = iter(["invalid", "1,3-4"])
    monkeypatch.setattr("builtins.input", lambda _: next(responses))

    selection = AudiobooksdotcomDownloader()._prompt_selection(books)

    assert selection == [books[0], books[2], books[3]]


def test_prompt_selection_accepts_all(monkeypatch):
    books = [{"title": "Book 1", "author": ""}]
    monkeypatch.setattr("builtins.input", lambda _: "a")

    assert AudiobooksdotcomDownloader()._prompt_selection(books) == books


def test_prompt_selection_quits(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "q")

    assert AudiobooksdotcomDownloader()._prompt_selection(
        [{"title": "Book 1", "author": ""}]
    ) is None
