from council.chat.entries import CUT_NOTE, HISTORY_CHARS, TEXT_CHARS, history, shared_piece


def owner(text: str) -> dict:
    return {"role": "owner", "text": text, "at": "x"}


def model(text: str) -> dict:
    return {"role": "model", "text": text, "at": "x"}


def test_the_latest_message_is_the_piece_whatever_its_length():
    draft = "A plan to open a small bakery. " * 20
    assert shared_piece([owner(draft), model("ok"), owner("or a cafe?")]) == ("or a cafe?", True)
    assert shared_piece([owner(draft), owner("or a cafe?"), owner("panel this"), owner("@skeptic why")]) == \
        ("or a cafe?", True)
    assert shared_piece([owner("panel this"), model("hm")]) is None


def test_a_line_typed_after_a_dropped_file_is_about_the_file():
    f = {"role": "owner", "file": "/tmp/plan.md", "text": "plan.md", "at": "x"}
    assert shared_piece([f, owner("thoughts?")]) == ("/tmp/plan.md", False)
    assert shared_piece([f, model("ok"), owner("thoughts?")]) == ("thoughts?", True)
    assert shared_piece([f, owner("https://example.com")]) == ("https://example.com", False)


def test_about_picks_that_message_or_the_latest_before_it():
    entries = [owner("first idea here"), model("ok"), owner("second idea"), owner("panel this")]
    assert shared_piece(entries, about=0) == ("first idea here", True)
    assert shared_piece(entries, about=2) == ("second idea", True)
    assert shared_piece(entries, about=3) == ("second idea", True)


def test_a_long_text_is_cut_to_its_start_with_a_note():
    draft = "word " * 20000
    (msg,) = history([owner(draft)])
    assert msg["role"] == "user"
    assert msg["content"].startswith(draft[:TEXT_CHARS].rstrip()) and msg["content"].endswith(CUT_NOTE)
    assert len(msg["content"]) <= TEXT_CHARS + len(CUT_NOTE) + 2


def test_short_texts_are_untouched():
    assert history([owner("hi"), model("hello")]) == [{"role": "user", "content": "hi"},
                                                      {"role": "assistant", "content": "hello"}]


def test_the_whole_history_stays_under_its_cap_dropping_the_oldest():
    entries = [e for i in range(8) for e in (owner(f"{i} " + "a" * 11000), model(f"{i} " + "b" * 11000))]
    entries.append(owner("latest question"))
    out = history(entries)
    assert sum(len(m["content"]) for m in out) <= HISTORY_CHARS
    assert out[-1] == {"role": "user", "content": "latest question"}
    assert out[0]["role"] == "user"
    assert out[0]["content"].startswith(("6 ", "5 ", "4 ", "7 "))
    assert not any(m["content"].startswith("0 ") for m in out)


def test_a_short_message_with_one_link_shares_the_link():
    assert shared_piece([owner("can you look at https://example.com/post please")]) == \
        ("https://example.com/post", False)
    assert shared_piece([owner("thoughts on https://example.com/a.")]) == ("https://example.com/a", False)


def test_two_links_or_a_long_message_stay_typed_text():
    two = "compare https://a.example and https://b.example"
    assert shared_piece([owner(two)]) == (two, True)
    long = "here is my draft " * 10 + "https://example.com/x"
    assert shared_piece([owner(long)]) == (long, True)


def test_a_typed_path_is_typed_text_even_when_the_file_exists(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("not for the panel")
    for typed in (str(secret), "~/.ssh/id_ed25519", "/etc/hosts"):
        assert shared_piece([owner(typed)]) == (typed, True)
