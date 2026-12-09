import os

import pytest

from app.security.path_validator import PathValidationError, PathValidator


def make(tree):
    return PathValidator([tree[0]])


def code(v, raw, **kw):
    with pytest.raises(PathValidationError) as e:
        v.validate(raw, **kw)
    return e.value.code


def test_accepts_path_inside_allowed(tree):
    allowed, _ = tree
    assert make(tree).validate(str(allowed / "proj"), kind="dir") == (allowed / "proj").resolve()


def test_rejects_outside(tree):
    assert code(make(tree), str(tree[1] / "secret.txt")) == "outside_allowed_directories"


def test_rejects_dotdot_traversal(tree):
    allowed, outside = tree
    sneaky = f"{allowed}{os.sep}proj{os.sep}..{os.sep}..{os.sep}outside{os.sep}secret.txt"
    assert code(make(tree), sneaky) == "outside_allowed_directories"


def test_sibling_prefix_is_not_inside(tree, tmp_path):
    (tmp_path / "allowed_evil").mkdir()
    assert code(make(tree), str(tmp_path / "allowed_evil")) == "outside_allowed_directories"


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_symlink_escape_is_blocked(tree):
    allowed, outside = tree
    os.symlink(outside, allowed / "link")
    assert code(make(tree), str(allowed / "link" / "secret.txt")) == "outside_allowed_directories"


def test_blocked_directory_inside_allowed(tree):
    allowed, _ = tree
    (allowed / ".ssh").mkdir()
    (allowed / ".ssh" / "config").write_text("x")
    assert code(make(tree), str(allowed / ".ssh" / "config")) == "blocked_location"


def test_blocked_secret_filenames(tree):
    allowed, _ = tree
    assert code(make(tree), str(allowed / "proj" / ".env")) == "blocked_location"
    (allowed / "proj" / "server.pem").write_text("x")
    assert code(make(tree), str(allowed / "proj" / "server.pem")) == "blocked_location"


def test_blocks_unc_relative_empty_nul(tree):
    v = make(tree)
    assert code(v, r"\\server\share\x") == "unc_path_blocked"
    assert code(v, "proj/a.py") == "relative_path"
    assert code(v, "   ") == "empty_path"
    assert code(v, "/tmp/a\x00b") == "invalid_path"


def test_not_found_and_kind(tree):
    allowed, _ = tree
    v = make(tree)
    assert code(v, str(allowed / "nope")) == "not_found"
    assert code(v, str(allowed / "proj" / "a.py"), kind="dir") == "not_a_directory"
    assert code(v, str(allowed / "proj"), kind="file") == "not_a_file"


def test_extra_blocked_patterns(tree):
    allowed, _ = tree
    (allowed / "proj" / "private.txt").write_text("x")
    v = PathValidator([allowed], extra_blocked_patterns=["private.*"])
    assert code(v, str(allowed / "proj" / "private.txt")) == "blocked_location"
