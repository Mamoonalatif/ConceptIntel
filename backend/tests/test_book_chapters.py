"""Whole-book chapter detection and outline mapping (curriculum/book_chapters.py) - no AI, no database."""
from app.curriculum.book_chapters import BookChapter, find_book_chapters, propose_mapping, ranges_for

FILLER = "Some teaching text about the subject. " * 200   # ~7,600 chars, longer than MIN_CHAPTER_CHARS


def _book():
    toc = "Contents\nChapter 1 Intro to Computers 1\nChapter 2 Intro to C++ 28\nChapter 3 Making Decisions 84\n"
    body = (
        f"CHAPTER 1 Intro to Computers 1\n{FILLER}\n2 Chapter 1 Intro to Computers\n{FILLER}\n"
        f"CHAPTER 2 Intro to C++\n{FILLER}\n30 Chapter 2 Intro to C++\n{FILLER}\n"
        f"CHAPTER 3 Making Decisions\n{FILLER}\nsee Chapter 1 for the basics\n{FILLER}\n"
    )
    return toc + body


def test_finds_real_chapters_and_skips_the_table_of_contents():
    text = _book()
    found = find_book_chapters(text)
    assert [c.number for c in found] == [1, 2, 3]
    assert all(text[c.start_char:].startswith("CHAPTER") for c in found)   # the openers, not the contents lines
    assert found[0].end_char == found[1].start_char and found[2].end_char == len(text)
    assert all(c.end_char - c.start_char > 5000 for c in found)


def test_a_book_without_chapter_headings_gives_nothing():
    assert find_book_chapters("just some prose\n" * 500) == []


def test_mapping_uses_the_model_but_never_trusts_an_invented_chapter():
    book = [BookChapter(2, "Intro to C++", 0), BookChapter(4, "Making Decisions", 10)]
    outline = [{"id": 11, "number": 1, "title": "Basics", "topics": ["variables"]},
               {"id": 12, "number": 2, "title": "Decisions", "topics": ["if"]},
               {"id": 13, "number": 3, "title": "Quantum", "topics": []}]
    llm = lambda s, u: {"mapping": [{"outline_chapter": 1, "book_chapters": [2]},
                                    {"outline_chapter": 2, "book_chapters": [4, 2]},      # one outline chapter, two book chapters
                                    {"outline_chapter": 3, "book_chapters": [99]}]}       # 99 is not in the book
    assert propose_mapping(outline, book, llm) == {11: [2], 12: [2, 4], 13: []}


def test_mapping_survives_a_failing_model():
    def boom(s, u):
        raise RuntimeError("no key")
    book = [BookChapter(1, "A", 0)]
    assert propose_mapping([{"id": 5, "number": 1, "title": "A", "topics": []}], book, boom) == {5: []}


def test_adjacent_book_chapters_merge_into_one_range_and_separate_ones_stay_apart():
    book = [BookChapter(4, "A", 100, 200), BookChapter(5, "B", 200, 300), BookChapter(6, "C", 300, 400),
            BookChapter(9, "D", 700, 800)]
    assert ranges_for(book, [4, 5]) == [(100, 300)]                 # next to each other -> one range
    assert ranges_for(book, [9, 4, 5]) == [(100, 300), (700, 800)]  # a gap -> two ranges, in book order
    assert ranges_for(book, []) == []
