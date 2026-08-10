#!/usr/bin/env python3
"""
Minimal test suite for bookmark-sync.py.
Run: python3 -m pytest bookmark_sync_test.py -v
Or:  python3 bookmark_sync_test.py
"""
import importlib.util
import os
import sys
import traceback

# Load bookmark-sync.py as a module (it has a hyphen in the name)
SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bookmark-sync.py")
spec = importlib.util.spec_from_file_location("bookmark_sync", SCRIPT_PATH)
bs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bs)


def test_one_line():
    """_one_line collapses newlines."""
    assert bs._one_line("hello\nworld") == "hello world"
    assert bs._one_line("hello\r\nworld") == "hello  world"  # \r→space, \n→space
    assert bs._one_line("  hello  ") == "hello"
    assert bs._one_line(None) == ""
    assert bs._one_line("") == ""


def test_safe_category():
    """_safe_category strips path-unsafe chars, keeps letters and digits."""
    assert bs._safe_category("AI & Machine Learning") == "AI & Machine Learning"
    assert bs._safe_category("ALL CAPS 123") == "ALL CAPS 123"
    assert bs._safe_category("A/B\\C") == "ABC"
    assert bs._safe_category("..") == "Miscellaneous"  # dots stripped → empty → fallback
    assert bs._safe_category("") == "Miscellaneous"
    assert bs._safe_category(None) == "Miscellaneous"


def test_as_str_list():
    """_as_str_list wraps scalars, rejects bad types."""
    assert bs._as_str_list("python", "keywords") == ["python"]
    assert bs._as_str_list(["a", "b"], "keywords") == ["a", "b"]
    assert bs._as_str_list(None, "keywords") == []
    assert bs._as_str_list("", "keywords") == []
    try:
        bs._as_str_list(42, "keywords")
        assert False, "Should have raised SystemExit"
    except SystemExit:
        pass


def test_keyword_pattern():
    """Word boundaries prevent false matches. NOTE: input must be lowercased
    by the caller (categorize_by_keywords does this)."""
    p = bs._keyword_pattern("ai")
    assert p.search("ai is great")           # lowercase input
    assert p.search("uses ai-powered")
    assert not p.search("email is broken")
    assert not p.search("detail matters")

    # Non-alnum edge: glm- should match glm-4.6
    p2 = bs._keyword_pattern("glm-")
    assert p2.search("glm-4.6")


def test_categorize():
    """Categories are sorted by match count."""
    cats, scores = bs.categorize_by_keywords(
        "Python machine learning tutorial",
        "learn python programming developer"
    )
    assert len(cats) > 0
    # Strongest category should be first
    assert scores[cats[0]] >= scores[cats[-1]]


def test_note_basename():
    """Basenames are consistent and safe."""
    name = bs.note_basename("1234567890", "Hello World")
    assert "Hello World" in name
    assert "7890" in name  # last 6 of ID

    name_empty = bs.note_basename("1234567890", "")
    assert "1234567890" == name_empty  # falls back to full ID

    name_unsafe = bs.note_basename("1234567890", "Bad/Name?*")
    assert "/" not in name_unsafe
    assert "?" not in name_unsafe
    assert "*" not in name_unsafe


def test_yaml_scalar():
    """YAML scalars are safely quoted."""
    assert bs._yaml_scalar("hello") == '"hello"'
    assert bs._yaml_scalar("") == '""'
    assert bs._yaml_scalar('has "quotes"') == '"has \\"quotes\\""'
    assert bs._yaml_scalar(None) == '""'


def test_build_user_index():
    """User index built from includes.users."""
    data = {
        "data": [{"id": "1", "author_id": "100"}],
        "includes": {"users": [
            {"id": "100", "username": "alice"},
            {"id": "200", "username": "bob"},
        ]}
    }
    index = bs._build_user_index(data)
    assert "100" in index
    assert index["100"]["username"] == "alice"
    assert "200" in index

    # Empty/None data
    assert bs._build_user_index(None) == {}
    assert bs._build_user_index({}) == {}
    assert bs._build_user_index({"includes": {}}) == {}


def test_extract_content_with_users():
    """Author resolved from includes.users, not tweet fields."""
    tweet = {
        "id": "123",
        "author_id": "100",
        "text": "Hello world",
    }
    users = {"100": {"id": "100", "username": "alice"}}
    content = bs.extract_content(tweet, users)
    assert content["author"] == "@alice"


def test_extract_content_without_users():
    """Falls back gracefully when no user index."""
    tweet = {"id": "123", "author_id": "100", "text": "Hello"}
    content = bs.extract_content(tweet)
    assert content["author"] == ""


def test_blockquote():
    """Every line gets the > prefix."""
    result = bs._blockquote("line1\nline2", 100)
    assert result == ["> line1", "> line2"]
    assert bs._blockquote("single", 100) == ["> single"]
    assert bs._blockquote("", 100) == [">"]


def test_parse_created():
    """ISO dates parse correctly, bad ones return None."""
    dt = bs._parse_created("2026-01-15T10:30:00.000Z")
    assert dt is not None
    assert dt.year == 2026

    assert bs._parse_created("") is None
    assert bs._parse_created("not a date") is None
    assert bs._parse_created(None) is None


def test_title_keywords():
    """Stopwords filtered, short words excluded."""
    kws = bs._title_keywords("How to learn python the right way")
    assert "python" in kws
    assert "how" not in kws  # stopword
    assert "to" not in kws   # stopword + too short


# ── Runner for running without pytest ──
if __name__ == "__main__":
    tests = [
        ("test_one_line", test_one_line),
        ("test_safe_category", test_safe_category),
        ("test_as_str_list", test_as_str_list),
        ("test_keyword_pattern", test_keyword_pattern),
        ("test_categorize", test_categorize),
        ("test_note_basename", test_note_basename),
        ("test_yaml_scalar", test_yaml_scalar),
        ("test_build_user_index", test_build_user_index),
        ("test_extract_content_with_users", test_extract_content_with_users),
        ("test_extract_content_without_users", test_extract_content_without_users),
        ("test_blockquote", test_blockquote),
        ("test_parse_created", test_parse_created),
        ("test_title_keywords", test_title_keywords),
    ]
    passed = 0
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ✅ {name}")
            passed += 1
        except BaseException as e:
            print(f"  ❌ {name}: {e}")
            traceback.print_exc()
            failed += 1
    print(f"\n{'='*40}")
    print(f"Results: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
