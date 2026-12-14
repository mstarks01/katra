"""The credential shapes the service knows (:mod:`katra.credentials`)."""

from __future__ import annotations

import time

import pytest

from katra.credentials import credential_hit
from katra.owner_files import NOT_PLAIN_TEXT, text_refusal

SETTING = "a password, key, secret or token set to a value"


def test_plain_text_holds_no_credential():
    assert credential_hit("rate_limit:\n  requests: 100\n", name="waf.yaml") is None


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
def test_a_credential_is_found_by_line_and_shape(line, shape):
    text = f"first line\nsecond line\n{line}\nlast line\n"
    assert credential_hit(text, name="waf.yaml") == (3, shape)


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
    assert credential_hit(f"{line}\n", name="waf.yaml") is None


def test_the_first_hit_is_the_one_named():
    text = "ok\npassword = 'a1'\n-----BEGIN EC PRIVATE KEY-----\n"
    assert credential_hit(text, name="waf.yaml") == (2, SETTING)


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
    assert credential_hit(f"{line}\n", name="app.py") == (1, SETTING)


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
    """The file is not a settings file, so only the table reads the line."""
    assert credential_hit(f"{line}\n", name="notes.txt") == (1, SETTING)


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
    assert credential_hit(f"{line}\n", name="notes.txt") is None


def test_a_keyword_argument_with_a_digit_before_a_comma_is_refused():
    """A known limit of the table: ``pw1`` is a variable, and the line reads
    as ``password=pw1,`` in a settings list does."""
    line = "connect(password=pw1, host=h)\n"
    assert credential_hit(line, name="notes.txt") == (1, SETTING)


def test_a_statement_with_a_digit_before_a_semicolon_is_refused():
    """The same limit at the end of a statement: ``token1`` is a variable."""
    assert credential_hit("self.token = token1;\n", name="notes.txt") == (1, SETTING)


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        ".env.production",
        "conf/.env.local",
        "prod.env",
        "app.ini",
        "a.properties",
        "setup.cfg",
        "nginx.conf",
        "APP.ENV",
    ],
)
@pytest.mark.parametrize(
    "line",
    ["password = swordfish", "API_KEY=abc", "export TOKEN=abc", "  secret: plain"],
)
def test_a_settings_file_refuses_a_credential_name_with_any_value(name, line):
    assert credential_hit(f"# settings\n{line}\n", name=name) == (2, SETTING)


@pytest.mark.parametrize(
    "line",
    [
        "DB_PASSWORD=${DB_PASSWORD}",
        "PASSWORD=",
        'secret: "********"',
        "password: ****",
        "# password = swordfish",
        "password_file=/etc/app/password",
        "TOKEN=<your token>",
    ],
)
def test_a_settings_file_passes_a_reference_mask_or_empty_value(line):
    assert credential_hit(f"{line}\n", name="app.env") is None


@pytest.mark.parametrize("name", ["app.py", "values.yaml", "main.tf", "app.envy"])
def test_another_file_passes_a_plain_word_value(name):
    """Outside a settings file, ``password = swordfish`` can set a variable, so
    a plain word value with no digit or symbol passes."""
    assert credential_hit("password = swordfish\n", name=name) is None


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
    assert credential_hit(f"{line}\n", name="waf.yaml") == (1, shape)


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
        refusal = text_refusal(f"a{char}b", max_bytes=99, too_large="")
        assert refusal == NOT_PLAIN_TEXT


@pytest.mark.parametrize("end", LINE_ENDS)
def test_a_credential_line_counts_each_line_end_a_text_may_hold(end):
    """Each line end that ``text_refusal`` lets through starts a line, as it
    does in an editor."""
    text = end.join(["first line", "second line", "DB_PASSWORD=s3cr3t!", ""])
    assert credential_hit(text, name="waf.yaml") == (
        3,
        "a password, key, secret or token set to a value",
    )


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
    lines hold an unquoted value, a run of spaces and no end of the value."""
    started = time.perf_counter()
    credential_hit(line, name="app.env")
    assert time.perf_counter() - started < 1
