from cloudlibrary_dl import _contributors


def test_contributors_splits_and_flips_names():
    book = {"contributors": [{"name": "Ghosh, Indrani", "role": "Other"},
                             {"name": "G, Digital Voice Maxwell", "role": "Narrator"}]}
    assert _contributors(book, narrator=False) == "Indrani Ghosh"
    assert _contributors(book, narrator=True) == "Digital Voice Maxwell G"
    assert _contributors({}, narrator=True) == ""
