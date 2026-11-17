from app.curriculum.segmenter import ChapterRef, chapter_text, segment_text

CH = [
    ChapterRef(10, 1, "Number Systems"),
    ChapterRef(11, 2, "Boolean Algebra"),
    ChapterRef(12, 3, "Logic Gates"),
]
BODY = ("Some explanatory sentence about the subject matter goes here. " * 12) + "\n"


def _by_id(segs):
    return {s.chapter_id: s for s in segs}


def test_single_declared_chapter_is_whole_file():
    text = "no headings at all\n" + BODY
    segs = segment_text(text, [CH[1]])
    assert len(segs) == 1 and segs[0].method == "whole_file"
    assert chapter_text(text, segs[0]) == text


def test_boundaries_found_and_every_char_owned_once():
    text = "Preface\n" + "Chapter 1: Number Systems\n" + BODY * 3 + "Chapter 2: Boolean Algebra\n" + BODY * 3 + "Chapter 3\n" + BODY
    segs = _by_id(segment_text(text, CH))
    assert all(s.method == "heading" for s in segs.values())
    assert "Boolean Algebra" not in chapter_text(text, segs[10]) or text.index("Chapter 2") >= segs[10].end_char
    assert segs[10].end_char == segs[11].start_char
    assert segs[11].end_char == segs[12].start_char
    assert segs[12].end_char == len(text)
    assert "Preface" not in chapter_text(text, segs[10])


def test_table_of_contents_is_ignored():
    toc = "Contents\nChapter 1 Number Systems\nChapter 2 Boolean Algebra\nChapter 3 Logic Gates\n"
    text = toc + "Chapter 1: Number Systems\n" + BODY * 3 + "Chapter 2: Boolean Algebra\n" + BODY * 3 + "Chapter 3: Logic Gates\n" + BODY
    segs = _by_id(segment_text(text, CH))
    assert all(s.method == "heading" for s in segs.values())
    # chapter 1 starts at the real heading, not inside the table of contents
    assert segs[10].start_char == text.index("Chapter 1: Number Systems")


def test_running_headers_do_not_split_a_chapter():
    text = ("Chapter 1: Number Systems\n" + BODY + "Number Systems\n" + BODY + "Chapter 1\n" + BODY
            + "Chapter 2: Boolean Algebra\n" + BODY * 2 + "Chapter 3: Logic Gates\n" + BODY)
    segs = _by_id(segment_text(text, CH))
    assert segs[10].start_char == 0
    assert segs[10].end_char == text.index("Chapter 2: Boolean Algebra")


def test_back_reference_cannot_move_scanner_backwards():
    text = ("Chapter 1: Number Systems\n" + BODY * 2 + "Chapter 2: Boolean Algebra\n" + BODY
            + "Chapter 1\n" + BODY + "Chapter 3: Logic Gates\n" + BODY)
    segs = _by_id(segment_text(text, CH))
    assert segs[11].end_char == text.index("Chapter 3: Logic Gates")
    assert segs[10].end_char == segs[11].start_char


def test_sentence_starting_with_chapter_is_not_a_heading():
    text = ("Chapter 1: Number Systems\n" + BODY + "Chapter 2 introduced the basic operators of the algebra we use.\n" + BODY
            + "Chapter 2: Boolean Algebra\n" + BODY + "Chapter 3: Logic Gates\n" + BODY)
    segs = _by_id(segment_text(text, CH))
    assert segs[11].start_char == text.index("Chapter 2: Boolean Algebra")


def test_missing_chapter_is_unresolved_not_guessed():
    text = "Chapter 1: Number Systems\n" + BODY * 3 + "Chapter 3: Logic Gates\n" + BODY
    segs = _by_id(segment_text(text, CH))
    assert segs[11].method == "unresolved" and segs[11].start_char is None
    assert chapter_text(text, segs[11]) == ""
    assert segs[10].end_char == segs[12].start_char


def test_title_only_headings_and_book_numbering_that_differs():
    text = ("Number Systems\n" + BODY * 2 + "Chapter 7: Boolean Algebra\n" + BODY * 2 + "3. Logic Gates\n" + BODY)
    segs = _by_id(segment_text(text, CH))
    assert all(s.method == "heading" for s in segs.values())


def test_declared_subset_only_returns_those_chapters():
    text = "Chapter 2: Boolean Algebra\n" + BODY * 2 + "Chapter 3: Logic Gates\n" + BODY
    segs = segment_text(text, [CH[2], CH[1]])  # order given does not matter
    assert [s.chapter_id for s in segs] == [11, 12]
