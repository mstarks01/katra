"""The credential shapes the service knows (:mod:`katra.credentials`)."""

from __future__ import annotations

import time
from functools import partial
from timeit import timeit

import pytest

from katra.credentials import credential_hit
from katra.owner_files import NOT_PLAIN_TEXT, text_refusal

SETTING = "a password, key, secret or token set to a value"


def test_plain_text_holds_no_credential():
    assert credential_hit("rate_limit:\n  requests: 100\n") is None


@pytest.mark.parametrize(
    ("line", "shape"),
    [
        ("-----BEGIN RSA PRIVATE KEY-----", "a private key block"),
        ("-----BEGIN OPENSSH PRIVATE KEY-----", "a private key block"),
        ("aws_access_key_id = AKIAIOSFODNN7EXAMPLE", "a cloud access key ID"),
        ("key: ASIAIOSFODNN7EXAMPLE", "a cloud access key ID"),
        ("api_key: sk-ant-api03-abcdefghijklmnopqrstuv", "a vendor token"),
        ("OPENAI=sk-proj-abcdefghijklmnopqrstuvwx", "a vendor token"),
        ("auth ghp_" + "a" * 36, "a vendor token"),
        ("bot xoxb-1234567890-abcdefghij", "a vendor token"),
        ('password = "hunter2"', "a password, key, secret or token set to a value"),
        (
            "client_secret: 'changeme'",
            "a password, key, secret or token set to a value",
        ),
        ("DB_PASSWORD=s3cr3t!", "a password, key, secret or token set to a value"),
        ("  token: abc123def", "a password, key, secret or token set to a value"),
        ('"apiToken": "abc"', "a password, key, secret or token set to a value"),
    ],
)
def test_a_credential_is_found_by_its_shape(line, shape):
    text = f"first line\nsecond line\n{line}\nlast line\n"
    assert credential_hit(text) == shape


@pytest.mark.parametrize(
    "line",
    [
        "password: str",
        "    password: Optional[str] = None",
        'token = os.environ["TOKEN"]',
        "password: ${DB_PASSWORD}",
        'secret = "{}".format(value)',
        "if password == other:",
        "Tokens rotate every 90 days.",
        "The password policy: twelve characters at least.",
        "token: os.environ",
        'password = ""',
        'log.info("password: " + pw)',
        "print('token=', tok)",
        'raise ValueError("bad token: " + str(t))',
        "x = 'secret=' + s",
        'header = "Bearer token: " + t',
        'log.info("password: " + pw + " set")',
        'logger.debug("token=" + tok + ", user=" + user)',
        "raise ValueError('bad token: ' + t + ' for ' + u)",
        'msg = "token: " + t + "."',
        'password: "********"',
        'x = "token="+tok+"x"',
        'print("token:", tok, "x")',
    ],
)
def test_a_line_that_sets_no_literal_value_passes(line):
    assert credential_hit(f"{line}\n") is None


def test_the_first_hit_is_the_one_named():
    text = "ok\npassword = 'a1'\n-----BEGIN EC PRIVATE KEY-----\n"
    assert credential_hit(text) == SETTING


@pytest.mark.parametrize(
    "line",
    [
        "api_key = abc123",
        "apikey: 'k'",
        'aws_access_key = "abc"',
        "private_key: abc123",
        "DB_CREDENTIAL=s3cr3t!",
    ],
)
def test_a_key_or_credential_name_set_to_a_value_is_refused(line):
    assert credential_hit(f"{line}\n") == SETTING


@pytest.mark.parametrize(
    "line",
    [
        "api_key = abc123 # prod",
        "api_key = abc123;",
        "api_key = abc123,",
        "api_key = abc123 ;",
        "api_key = abc123\t# prod",
        "token: abc123 # prod",
        "token: abc123;",
    ],
)
def test_an_unquoted_value_ends_at_a_comment_a_semicolon_or_a_comma(line):
    assert credential_hit(f"{line}\n") == SETTING


@pytest.mark.parametrize(
    "line",
    [
        "Password: 12 characters minimum",
        "Token: 15 minute lifetime",
        "token: n/a for this system",
        "def f(token: bytes32, n: int):",
        "password = pw1 + salt",
        "Password: 12, then a symbol",
        "    token: u32,",
    ],
)
def test_an_unquoted_value_does_not_end_at_a_space_or_at_a_comma_after_a_colon(line):
    """A space after the value starts prose or an expression. A comma after a
    value that follows a colon ends a type or a clause of a sentence."""
    assert credential_hit(f"{line}\n") is None


def test_a_keyword_argument_with_a_digit_before_a_comma_is_refused():
    """A known limit of the table: ``pw1`` is a variable, and the line reads
    as ``password=pw1,`` in a settings list does."""
    line = "connect(password=pw1, host=h)\n"
    assert credential_hit(line) == SETTING


def test_a_statement_with_a_digit_before_a_semicolon_is_refused():
    """The same limit at the end of a statement: ``token1`` is a variable."""
    assert credential_hit("self.token = token1;\n") == SETTING


def test_a_plain_word_value_passes():
    """``password = swordfish`` can set a variable, so a plain word value with
    no digit or symbol passes."""
    assert credential_hit("password = swordfish\n") is None


@pytest.mark.parametrize(
    ("line", "shape"),
    [
        ("-----BEGIN PGP PRIVATE KEY BLOCK-----", "a private key block"),
        (
            'password = "' + "x" * 400 + '"',
            "a password, key, secret or token set to a value",
        ),
        ("token: eyJ" + "a" * 400, "a password, key, secret or token set to a value"),
        ("secret: '" + "b" * 300, "a password, key, secret or token set to a value"),
        (
            'secret: "+q3Zr8vT0aLk9mW2xY7bN1cD4eF6gH8j="',
            "a password, key, secret or token set to a value",
        ),
        ("password: '*Xk9#mQ2!vL'", "a password, key, secret or token set to a value"),
        ('password: ")Xk9#mQ2!vL"', "a password, key, secret or token set to a value"),
        ('password: ",Xk9#mQ2!vL"', "a password, key, secret or token set to a value"),
    ],
)
def test_a_long_or_unclosed_credential_is_found(line, shape):
    assert credential_hit(f"{line}\n") == shape


#: The line ends that :func:`~katra.owner_files.text_refusal`
#: lets through.
LINE_ENDS = ["\n", "\r\n", "\r", "\u2028", "\u2029"]


def test_each_other_splitlines_break_is_refused():
    """``str.splitlines`` also breaks on six characters that are not in
    :data:`LINE_ENDS`. ``text_refusal`` refuses each of them, so the line ends
    that ``text_lines`` meets are the five the tests use."""
    breaks = [
        chr(point)
        for point in range(0x2100)
        if len(f"a{chr(point)}b".splitlines()) == 2
    ]
    others = [char for char in breaks if char not in LINE_ENDS]
    assert others == ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85"]
    for char in others:
        refusal = text_refusal(f"a{char}b", max_bytes=99)
        assert refusal == NOT_PLAIN_TEXT


@pytest.mark.parametrize("end", LINE_ENDS)
def test_a_credential_scan_splits_at_each_line_end_a_text_may_hold(end):
    """Each line end that ``text_refusal`` lets through starts a line, as it
    does in an editor. An unquoted value ends only at the end of its line, so
    the value is found only where the scan splits the lines."""
    text = end.join(["password = pw1", "more words", ""])
    assert credential_hit(text) == SETTING


@pytest.mark.parametrize(
    "line",
    [
        "token=" * 17_000,
        ("token=" * 42 + " ") * 400,
        'token="+' + " " * 100_000,
        "password: ')" + " " * 100_000,
        "token=a1" + " " * 100_000 + "x",
        ("token=a1" + " " * 250 + "x") * 400,
    ],
)
def test_a_hostile_line_is_read_in_linear_time(line):
    """Each line holds a hostile run after an assignment. An unquoted value
    with no 256-character bound reads each value to the end of the first line,
    and a joined-string check with two unbounded space quantifiers tries each
    split of one run of spaces between them. Each takes seconds. The last two
    lines hold an unquoted value, a run of spaces and no end of the value.

    The work is inside one regular expression search, where no code can count
    it, so the test measures the CPU time of this thread. ``timeit`` stops the
    garbage collector for the measure, so no collection counts."""
    scan = partial(credential_hit, line)
    assert timeit(scan, timer=time.thread_time, number=1) < 1
