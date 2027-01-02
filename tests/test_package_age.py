"""The seven-day wait for a package release (docs/agents/package-updates.md)."""

from __future__ import annotations

import json
import re
import tomllib
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError

import package_age
import pytest

from evals.harness.paths import REPO_ROOT
from evals.harness.submit import run_command

#: The identity that git needs for a commit.
WHO = ("-c", "user.name=t", "-c", "user.email=t@t")

#: The hash of each release in the lock files below.
DIGEST = "sha256:aa"

#: The source of a release of crates.io, and the address of an npm package.
CRATES = "registry+https://github.com/rust-lang/crates.io-index"
NPM = "https://registry.npmjs.org/some-name/-/some-name-2.0.tgz"


def _uv_lock(version: str, digest: str = DIGEST) -> str:
    return (
        '[[package]]\nname = "katra"\nsource = { editable = "." }\n'
        f'[[package]]\nname = "some-name"\nversion = "{version}"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        f'wheels = [{{ url = "u", hash = "{digest}" }}]\n'
    )


def _npm_lock(version: str, digest: str = DIGEST) -> str:
    entry = {"version": version, "resolved": NPM, "integrity": digest}
    return json.dumps(
        {"packages": {"": {}, "node_modules/a/node_modules/some-name": entry}}
    )


def _cargo_lock(version: str, digest: str = DIGEST) -> str:
    return (
        '[[package]]\nname = "katra-image-decoder"\nversion = "0.1.0"\n'
        f'[[package]]\nname = "some-name"\nversion = "{version}"\n'
        f'source = "{CRATES}"\nchecksum = "{digest}"\n'
    )


#: For each lock file: its text, and the address and the answer of its registry
#: for the release 2.0 with its time.
CASES = {
    "uv.lock": (
        _uv_lock,
        "https://pypi.org/pypi/some-name/2.0/json",
        lambda at: {
            "urls": [
                {
                    "digests": {"sha256": DIGEST.removeprefix("sha256:")},
                    "upload_time_iso_8601": at,
                }
            ]
        },
    ),
    "package-lock.json": (
        _npm_lock,
        "https://registry.npmjs.org/some-name",
        lambda at: {
            "versions": {"2.0": {"dist": {"integrity": DIGEST}}},
            "time": {"2.0": at},
        },
    ),
    "Cargo.lock": (
        _cargo_lock,
        "https://index.crates.io/so/me/some-name",
        lambda at: {"vers": "2.0", "cksum": DIGEST, "pubtime": at},
    ),
}

CASES["npm-shrinkwrap.json"] = CASES["package-lock.json"]

each_lock_file = pytest.mark.parametrize("name", CASES)


def _commit(repo: Path, **texts: str) -> None:
    for name, text in texts.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    run_command(["git", "add", "--all"], repo)
    run_command(["git", *WHO, "commit", "--allow-empty", "-m", "c"], repo)


@pytest.fixture
def check(tmp_path, monkeypatch):
    """Run the check on a pull request that locks release 2.0 in place of 1.0."""
    run_command(["git", "init", "-b", "main", str(tmp_path)], tmp_path)
    monkeypatch.chdir(tmp_path)

    def run(
        name: str, age: timedelta, *, digest: str = DIGEST, settings: str = ""
    ) -> int:
        lock, address, answer = CASES[name]
        published = (datetime.now(UTC) - age).isoformat().replace("+00:00", "Z")

        def fetch(url: str) -> str:
            if url != address:
                raise HTTPError(url, 404, "Not Found", Message(), None)
            return json.dumps(answer(published))

        monkeypatch.setattr(package_age, "fetch", fetch)
        _commit(tmp_path, **{f"part/{name}": lock("1.0")})
        beside = package_age.ECOSYSTEMS[name].settings
        _commit(
            tmp_path,
            **{f"part/{name}": lock("2.0", digest), f"part/{beside}": settings},
        )
        return package_age.main(["HEAD^1"])

    return run


@each_lock_file
@pytest.mark.parametrize(
    ("age", "code"),
    [(timedelta(days=6, hours=23), 1), (timedelta(days=7, minutes=1), 0)],
    ids=["young", "old enough"],
)
def test_a_release_needs_seven_days(check, capsys, name, age, code):
    assert check(name, age) == code
    refusal = f"part/{name}: some-name 2.0: less than 7 days old"
    assert (refusal in capsys.readouterr().out) is bool(code)


@each_lock_file
@pytest.mark.parametrize("digest", ["sha256:bb", ""], ids=["another hash", "no hash"])
def test_a_hash_that_the_registry_does_not_list_is_refused(check, capsys, name, digest):
    """The refusal stands with an exception too, which lifts the wait only."""
    settings = "# Exception (2027-01-02): some-name 2.0: fixes CVE-2027-0001\n"
    assert check(name, timedelta(days=30), digest=digest, settings=settings) == 1
    assert "lists no release with the locked hash" in capsys.readouterr().out


@each_lock_file
@pytest.mark.parametrize(
    ("line", "code"),
    [
        ("# Exception (2027-01-02): some-name 2.0: fixes CVE-2027-0001", 0),
        ("# Exception (2027-01-02): some-name 2.1: fixes CVE-2027-0001", 1),
        ("# Exception (2027-01-02): other-name 2.0: fixes CVE-2027-0001", 1),
        ("# Exception (2027-01-02): some-name 2.0:", 1),
        ("# Exception: some-name 2.0: fixes CVE-2027-0001", 1),
    ],
    ids=["exact", "another version", "another package", "no reason", "no date"],
)
def test_an_exception_lifts_the_wait_of_one_version_only(check, name, line, code):
    """An exception gives a date, the package, its version and a reason."""
    assert (
        check(name, timedelta(days=1), settings=f"{line}\n# The next line.\n") == code
    )


@each_lock_file
def test_a_release_that_the_base_locks_is_not_read_again(
    tmp_path, monkeypatch, check, name
):
    """A change that keeps each release asks no registry, because a young
    release on the base passed with its own pull request."""
    check(name, timedelta(days=30))
    lock, _, _ = CASES[name]
    _commit(tmp_path, **{f"part/{name}": lock("2.0") + "\n"})
    monkeypatch.setattr(package_age, "fetch", None)
    assert package_age.main(["HEAD^1"]) == 0


@pytest.mark.parametrize(
    ("name", "old", "new", "refusal"),
    [
        ("package-lock.json", NPM, "git+https://h/x.git#aa", "the source 'git+https"),
        ("package-lock.json", NPM, "https://github.com/a/b.git", "the source 'https"),
        ("package-lock.json", '"version"', '"link": true, "version"', "key 'link'"),
        ("package-lock.json", '{"packages"', '{"dependencies": {}, "packages"', "key"),
        ("uv.lock", 'simple" }', 'simple", editable = "." }', "the source"),
        ("uv.lock", 'registry = "https://pypi.org/simple"', 'git = "h"', "the source"),
        ("uv.lock", "[[package]]", "[[distribution]]", "the key 'distribution'"),
        ("uv.lock", "{ url", '{ zstd = { hash = "h" }, url', "the key 'zstd'"),
        ("uv.lock", "wheels =", "files =", "the key 'files'"),
        ("Cargo.lock", '[[package]]\nname = "s', '[root]\nname = "s', "key 'root'"),
        ("Cargo.lock", "checksum =", 'replace = "h"\nchecksum =', "key 'replace'"),
        ("Cargo.lock", CRATES, "git+https://h/x#aa", "the source 'git+https"),
    ],
)
def test_a_form_that_the_check_does_not_read_is_refused(
    monkeypatch, name, old, new, refusal
):
    """uv, npm or Cargo can install an entry of such a form, so the check
    refuses the lock file, also where the base holds the same release."""
    lock, _, _ = CASES[name]
    base = lock("2.0")
    head = base.replace(old, new)
    assert head != base
    (found,) = _faults(monkeypatch, name, base=base, head=head)
    assert refusal in found


@pytest.mark.parametrize(
    ("line", "code"),
    [
        ("min-release-age=7", 0),
        ("min-release-age-exclude[]=@scope/some-name", 0),
        ("registry=git+https://h/", 1),
        ("replace-registry-host=always", 1),
        ("# a comment\rregistry=https://github.com/", 1),
        ("min-release-age-exclude[]=${HOME}", 1),
    ],
)
def test_npmrc_holds_the_wait_and_its_exceptions_only(
    tmp_path, monkeypatch, capsys, line, code
):
    """npm writes its ``registry`` into each address of the lock file, and it
    compares no hash for a Git address. The lock file need not change."""
    monkeypatch.chdir(tmp_path)
    run_command(["git", "init", "-b", "main", str(tmp_path)], tmp_path)
    _commit(tmp_path, **{"package-lock.json": _npm_lock("2.0")})
    _commit(tmp_path, **{".npmrc": f"# The wait.\n\n{line}\n"})
    assert package_age.main(["HEAD^1"]) == code
    assert ("cannot hold the line" in capsys.readouterr().out) is bool(code)


@pytest.mark.parametrize("kind", ["link", "conversion", "link of the settings"])
def test_a_checkout_that_differs_from_the_stored_text_is_refused(
    tmp_path, monkeypatch, capsys, kind
):
    """A tool reads the checkout. Git stores the target of a link as its text,
    and ``.gitattributes`` can convert a file. A conversion is refused where the
    pull request changes ``.gitattributes`` only."""
    monkeypatch.chdir(tmp_path)
    run_command(["git", "init", "-b", "main", str(tmp_path)], tmp_path)
    lock = tmp_path / "uv.lock"
    if kind == "link of the settings":
        (tmp_path / "#x").write_text("registry=git+https://h/\n", encoding="utf-8")
        (tmp_path / ".npmrc").symlink_to("#x")
        _commit(tmp_path, **{"package-lock.json": _npm_lock("2.0")})
    elif kind == "link":
        lock.symlink_to("package = []")
        (tmp_path / "package = []").write_text(_uv_lock("2.0"), encoding="utf-8")
        _commit(tmp_path)
    else:
        _commit(tmp_path, **{"uv.lock": "package = [] # \u201c\n"})
        rule = "uv.lock working-tree-encoding=ASCII//TRANSLIT\n"
        (tmp_path / ".gitattributes").write_text(rule, encoding="utf-8")
        run_command(["git", "add", ".gitattributes"], tmp_path)
        run_command(["git", *WHO, "commit", "-m", "c"], tmp_path)
        lock.unlink()
        run_command(["git", "checkout", "uv.lock"], tmp_path)
    assert package_age.main(["HEAD"]) == 1
    assert "is not the text that git stores" in capsys.readouterr().out


def _lock_files() -> list[Path]:
    """Each lock file that git tracks."""
    tracked = run_command(["git", "ls-files", "-z"], REPO_ROOT).split("\0")
    locks = [path for path in map(Path, tracked) if path.name in package_age.ECOSYSTEMS]
    assert locks, "git tracks no lock file"
    return locks


def test_each_tracked_lock_file_has_a_form_that_the_check_reads():
    for path in _lock_files():
        text = (REPO_ROOT / path).read_text(encoding="utf-8")
        assert list(package_age.ECOSYSTEMS[path.name].locked(text)), path


def _registry_status(monkeypatch, code: int) -> None:
    """Let PyPI answer each question with the HTTP status ``code``."""

    def answer(name: str, version: str):
        raise HTTPError("u", code, "", Message(), None)

    lock = package_age.ECOSYSTEMS["uv.lock"]._replace(dates=answer)
    monkeypatch.setitem(package_age.ECOSYSTEMS, "uv.lock", lock)


def test_a_release_that_the_registry_does_not_hold_is_refused(
    check, monkeypatch, capsys
):
    _registry_status(monkeypatch, 404)
    assert check("uv.lock", timedelta(days=30)) == 1
    assert "lists no release with the locked hash" in capsys.readouterr().out


def test_a_registry_that_does_not_answer_fails_the_check(check, monkeypatch):
    _registry_status(monkeypatch, 503)
    with pytest.raises(HTTPError):
        check("uv.lock", timedelta(days=30))


def _faults(monkeypatch, name: str, *, base: str | None, head: str) -> list[str]:
    """What the check says of the lock file ``name`` with these two texts."""
    texts = {"base": base, "HEAD": head}
    monkeypatch.setattr(
        package_age,
        "text_at",
        lambda commit, path: texts[commit] if path == name else None,
    )
    monkeypatch.setattr(Path, "read_text", lambda path, encoding: head)
    return package_age.faults(PurePosixPath(name), "base")


def _hashes(*, wheel: str, sdist: str) -> str:
    """A ``uv.lock`` whose one release has a wheel and a source archive."""
    return _uv_lock("2.0").replace(f'{{ url = "u", hash = "{DIGEST}" }}', wheel) + (
        f"sdist = {sdist}\n"
    )


@pytest.mark.parametrize(
    ("wheel", "sdist", "refusal"),
    [
        ('{ hash = "sha256:old" }', '{ hash = "sha256:old2" }', ""),
        ('{ hash = "sha256:old" }', '{ hash = "sha256:young" }', "less than 7 days"),
        ('{ hash = "sha256:young" }', '{ hash = "sha256:old" }', "less than 7 days"),
        ('{ hash = "sha256:old" }', '{ hash = "sha256:x" }', "lists no release"),
        ('{ url = "u" }', '{ hash = "sha256:old" }', "lists no release"),
    ],
    ids=["old", "young archive", "young wheel", "unknown archive", "wheel, no hash"],
)
def test_each_file_of_a_python_release_is_read(monkeypatch, wheel, sdist, refusal):
    now = datetime.now(UTC)
    old, young = now - timedelta(days=30), now - timedelta(days=1)
    dates = {"sha256:old": old, "sha256:old2": old, "sha256:young": young}
    lock = package_age.ECOSYSTEMS["uv.lock"]._replace(dates=lambda *_: dates)
    monkeypatch.setitem(package_age.ECOSYSTEMS, "uv.lock", lock)
    head = _hashes(wheel=wheel, sdist=sdist)
    found = _faults(monkeypatch, "uv.lock", base=None, head=head)
    assert len(found) == bool(refusal)
    assert refusal in "".join(found)


def test_an_npm_alias_is_read_by_its_own_name():
    """The path of an alias names the alias, and ``name`` names the package."""
    entry = {"name": "@scope/real", "version": "2.0", "integrity": DIGEST}
    entry["resolved"] = NPM
    text = json.dumps({"packages": {"node_modules/alias": entry}})
    locked = package_age.ECOSYSTEMS["package-lock.json"].locked(text)
    assert list(locked) == [("@scope/real", "2.0", DIGEST)]


@pytest.mark.parametrize(
    ("crate", "path"),
    [("a", "1/a"), ("cc", "2/cc"), ("Syn", "3/s/syn"), ("serde", "se/rd/serde")],
)
def test_the_index_folder_comes_from_the_length_of_the_crate_name(
    monkeypatch, crate, path
):
    asked: list[str] = []
    monkeypatch.setattr(package_age, "fetch", lambda url: asked.append(url) or "")
    package_age.ECOSYSTEMS["Cargo.lock"].dates(crate, "1.0")
    assert asked == [f"https://index.crates.io/{path}"]


def _stated_wait(settings: Path) -> str:
    """The wait that the tool reads from ``settings``."""
    text = (REPO_ROOT / settings).read_text(encoding="utf-8")
    if settings.name == ".npmrc":
        (days,) = re.findall(r"^min-release-age=(\d+)$", text, re.MULTILINE)
        return f"{days} days"
    table = tomllib.loads(text)
    if settings.name == "pyproject.toml":
        return table["tool"]["uv"]["exclude-newer"]
    assert not {"resolver", "registries"} & table.keys(), "each can lift the wait"
    return table["registry"]["global-min-publish-age"]


def test_each_settings_file_gives_the_wait_of_the_check():
    """Each lock file that git tracks has a settings file, and the wait that its
    tool reads there is ``package_age.WAIT``."""
    for path in _lock_files():
        settings = path.parent / package_age.ECOSYSTEMS[path.name].settings
        assert _stated_wait(settings) == f"{package_age.WAIT.days} days", settings


def test_uv_builds_katra_only():
    """``no-binary-package`` is the list of exceptions to ``no-build``. uv reads
    its own settings file in place of these settings, so the tree holds none."""
    assert not (REPO_ROOT / "uv.toml").exists()
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    settings = tomllib.loads(text)["tool"]["uv"]
    assert (settings["no-build"], settings["no-binary-package"]) == (True, ["katra"])
