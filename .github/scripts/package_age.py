"""Refuse a package release that a pull request locks in its first seven days.

    package_age.py <first parent of the merge commit>

The check reads each lock file of :data:`ECOSYSTEMS` in the checkout of the
merge commit. It asks the public registry for the date of each
release that the base does not lock, and finds the release by its locked hash.
So it also refuses a package that the registry does not hold. The date comes
from the registry and not from the lock file, which a pull request can write.

A tool can install an entry that this check does not see, where the two read a
lock file in different ways. So the check refuses a lock file with a source or
a key that the lock files of katra do not use. A new version of a
tool can add a key: read what it means, and add it to the set here.

An exception is one comment line in the settings file of the lock file:

    # Exception (2027-01-31): name 1.2.3: the reason

docs/agents/package-updates.md gives the rule. The check fails where a
registry does not answer.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from five_class_read import paths_at, text_at

#: The age that a release needs. The settings file of each lock file gives the
#: same number to the tool that writes the lock file.
WAIT = timedelta(days=7)

#: A comment line that excepts one version of one package, with its date.
EXCEPTION = re.compile(
    r"^# Exception \(\d{4}-\d{2}-\d{2}\): (\S+) (\S+): \S", re.MULTILINE
)

#: The date of each file or release that a registry lists, by its hash.
Dates = dict[str, datetime]


class Locked(NamedTuple):
    """One file of a release that a lock file holds. An entry with no hash
    has an empty one, which no registry lists."""

    name: str
    version: str
    digest: str


class Ecosystem(NamedTuple):
    #: The settings file, from the folder of the lock file.
    settings: str
    #: The form of each line of the settings file.
    setting_line: str
    locked: Callable[[str], Iterator[Locked]]
    dates: Callable[[str, str], Dates]


def fetch(url: str) -> str:
    request = Request(url, headers={"User-Agent": "package-age-check"})
    with urlopen(request, timeout=30) as answer:
        return answer.read().decode()


def _only(table: dict[str, Any], known: str) -> dict[str, Any]:
    """``table``, which holds no key outside the words of ``known``."""
    if unknown := table.keys() - set(known.split()):
        raise ValueError(f"the check does not know the key {min(unknown)!r}")
    return table


def _source(source: object, *known: object) -> None:
    if source not in known:
        raise ValueError(f"the check does not accept the source {source!r}")


def _python_locked(text: str) -> Iterator[Locked]:
    lock = _only(
        tomllib.loads(text),
        "version revision requires-python resolution-markers options manifest package",
    )
    for package in lock["package"]:
        _only(
            package,
            "name version source sdist wheels metadata resolution-markers"
            " dependencies optional-dependencies dev-dependencies default-groups",
        )
        katra = {"editable": "."}
        _source(package["source"], katra, {"registry": "https://pypi.org/simple"})
        if package["source"] == katra:
            continue
        files = [*package.get("wheels", []), package.get("sdist")]
        for file in filter(None, files):
            _only(file, "url hash size upload-time")
        for digest in {file.get("hash", "") for file in files if file} or {""}:
            yield Locked(package["name"], package.get("version", ""), digest)


def _python_dates(name: str, version: str) -> Dates:
    release = f"{quote(name, safe='')}/{quote(version, safe='')}"
    answer = json.loads(fetch(f"https://pypi.org/pypi/{release}/json"))
    return {
        f"sha256:{file['digests']['sha256']}": datetime.fromisoformat(
            file["upload_time_iso_8601"]
        )
        for file in answer["urls"]
    }


def _npm_locked(text: str) -> Iterator[Locked]:
    lock = _only(json.loads(text), "name version lockfileVersion requires packages")
    for path, entry in lock["packages"].items():
        if path:
            # npm compares no hash for a package from Git or for a `link`.
            _only(
                entry,
                "name version resolved integrity dependencies optionalDependencies"
                " peerDependencies peerDependenciesMeta optional dev devOptional peer"
                " bin cpu os libc engines license funding deprecated hasInstallScript"
                " workspaces",
            )
            resolved = entry.get("resolved", "")
            if not resolved.startswith("https://registry.npmjs.org/"):
                raise ValueError(f"the check does not accept the source {resolved!r}")
            name = entry.get("name") or path.rpartition("node_modules/")[2]
            yield Locked(name, entry.get("version", ""), entry.get("integrity", ""))


def _npm_dates(name: str, version: str) -> Dates:
    answer = json.loads(fetch(f"https://registry.npmjs.org/{quote(name, safe='')}"))
    release = answer["versions"].get(version)
    if release is None:
        return {}
    published = datetime.fromisoformat(answer["time"][version])
    return {release["dist"]["integrity"]: published}


def _cargo_locked(text: str) -> Iterator[Locked]:
    for package in _only(tomllib.loads(text), "version package")["package"]:
        _only(package, "name version source checksum dependencies")
        if "source" in package:
            _source(
                package["source"],
                "registry+https://github.com/rust-lang/crates.io-index",
            )
            yield Locked(
                package["name"], package["version"], package.get("checksum", "")
            )


def _cargo_dates(name: str, version: str) -> Dates:
    key = name.lower()
    folders = {1: "1", 2: "2", 3: f"3/{key[0]}"}
    folder = folders.get(len(key), f"{key[:2]}/{key[2:4]}")
    lines = fetch(f"https://index.crates.io/{quote(f'{folder}/{key}')}").splitlines()
    return {
        release["cksum"]: datetime.fromisoformat(release["pubtime"])
        for release in map(json.loads, lines)
        if release["vers"] == version
    }


#: A `registry` line can turn each address of the lock file into a Git address,
#: and npm compares no hash for a package from Git. So the check refuses each
#: line of another form.
_NPMRC = r"|#.*|min-release-age=\d+|min-release-age-exclude\[\]=[\w@/.-]+"

_NPM = Ecosystem(".npmrc", _NPMRC, _npm_locked, _npm_dates)

#: Each kind of lock file, by its name. npm prefers a shrinkwrap file to a
#: ``package-lock.json`` in the same folder.
#: The keys are plain text, because the code looks up the name of each path of
#: the tree, which can be any name.
ECOSYSTEMS: dict[str, Ecosystem] = {
    "uv.lock": Ecosystem("pyproject.toml", ".*", _python_locked, _python_dates),
    "package-lock.json": _NPM,
    "npm-shrinkwrap.json": _NPM,
    "Cargo.lock": Ecosystem(".cargo/config.toml", ".*", _cargo_locked, _cargo_dates),
}


def _fault(
    ecosystem: Ecosystem,
    name: str,
    version: str,
    digests: set[str],
    *,
    excepted: bool,
) -> str:
    """Why the lock file cannot hold the release yet, or an empty string. An
    exception lifts the wait only: the registry must still list each hash."""
    try:
        dates = ecosystem.dates(name, version)
    except HTTPError as error:
        if error.code != 404:
            raise
        dates = {}
    if not digests <= dates.keys():
        return "the public registry lists no release with the locked hash"
    ready = max(dates[digest] for digest in digests) + WAIT
    if ready > datetime.now(UTC) and not excepted:
        return (
            f"less than {WAIT.days} days old, and ready at {ready:%Y-%m-%d %H:%M} UTC"
        )
    return ""


def _checkout(path: PurePosixPath) -> str:
    """The text of ``path``, which a tool reads from the checkout and a reviewer
    reads from git. The two differ for a link, and where ``.gitattributes``
    converts the file. A file that git does not hold is empty."""
    stored = text_at("HEAD", str(path))
    if stored is None:
        return ""
    if Path(path).read_text(encoding="utf-8") != stored:
        raise ValueError(f"the checkout of {path} is not the text that git stores")
    return stored


def faults(path: PurePosixPath, base: str) -> list[str]:
    """Each release that the lock file ``path`` of the checkout holds and ``base``
    does not, and that the rule refuses."""
    ecosystem = ECOSYSTEMS[path.name]
    old = text_at(base, str(path))
    try:
        new = set(ecosystem.locked(_checkout(path)))
        settings = _checkout(path.parent / ecosystem.settings)
        for line in settings.splitlines():
            if not re.fullmatch(ecosystem.setting_line, line):
                raise ValueError(f"{ecosystem.settings} cannot hold the line {line!r}")
    except ValueError as error:
        return [f"{path}: {error}"]
    new -= set(ecosystem.locked(old) if old else ())
    exceptions = set(EXCEPTION.findall(settings))
    releases: dict[tuple[str, str], set[str]] = {}
    for name, version, digest in new:
        releases.setdefault((name, version), set()).add(digest)
    print(f"{path}: {len(releases)} new releases")
    found = []
    for (name, version), digests in sorted(releases.items()):
        fault = _fault(
            ecosystem, name, version, digests, excepted=(name, version) in exceptions
        )
        if fault:
            found.append(f"{path}: {name} {version}: {fault}")
    return found


def main(argv: list[str]) -> int:
    (base,) = argv
    found = [
        fault
        for path in map(PurePosixPath, paths_at("HEAD"))
        if path.name in ECOSYSTEMS
        for fault in faults(path, base)
    ]
    for fault in found:
        print(fault)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
