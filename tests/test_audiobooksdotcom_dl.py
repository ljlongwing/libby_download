import asyncio

from audiobooksdotcom_dl import (
    LIBRARY_URL,
    AudiobooksdotcomLibrary,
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
        }
    ]


def test_parse_owned_books_returns_empty_for_no_owned_cards():
    assert _parse_owned_books('<div id="my-books"><div>No books yet</div></div>') == []


def test_load_library_navigates_to_my_books_and_waits_for_section():
    page = _FakePage(
        '<div id="my-books"><div class="book"><a data-bookid="9">'
        '<h6 class="book__info__title" title="Owned Title"></h6>'
        '</a></div></div>'
    )

    books = asyncio.run(AudiobooksdotcomLibrary()._load_library(page))

    assert page.visited_url == LIBRARY_URL
    assert page.waited_for == "#my-books"
    assert books[0]["book_id"] == "9"
    assert books[0]["title"] == "Owned Title"


def test_prompt_selection_accepts_numbers_and_ranges(monkeypatch):
    books = [{"title": f"Book {index}", "author": ""} for index in range(1, 5)]
    responses = iter(["invalid", "1,3-4"])
    monkeypatch.setattr("builtins.input", lambda _: next(responses))

    selection = AudiobooksdotcomLibrary()._prompt_selection(books)

    assert selection == [books[0], books[2], books[3]]


def test_prompt_selection_accepts_all(monkeypatch):
    books = [{"title": "Book 1", "author": ""}]
    monkeypatch.setattr("builtins.input", lambda _: "a")

    assert AudiobooksdotcomLibrary()._prompt_selection(books) == books


def test_prompt_selection_quits(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "q")

    assert AudiobooksdotcomLibrary()._prompt_selection(
        [{"title": "Book 1", "author": ""}]
    ) is None
