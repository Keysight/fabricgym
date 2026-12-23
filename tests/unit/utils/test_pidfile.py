"""A pid read back from a file is never 0 or negative when it reaches os.kill."""

import pytest

from fabricgym._utils.pidfile import is_signallable, parse_pid

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("text, pid", [("123", 123), (" 42\n", 42)])
def test_a_positive_pid_parses(text, pid):
    assert parse_pid(text) == pid


@pytest.mark.parametrize("text", ["0", "-1", "-4242", "", "abc", "1.5"])
def test_anything_else_is_a_garbled_file(text):
    with pytest.raises(ValueError):
        parse_pid(text)


@pytest.mark.parametrize("pid", [0, -1, None, "12", True, 1.0])
def test_only_a_positive_int_is_signallable(pid):
    assert not is_signallable(pid)
    assert is_signallable(1)
