# Package updates

How to change a locked package: the seven-day wait, its exceptions, and wheels only.

katra locks the packages of three languages. Each lock file has one settings file:

| Lock file | Settings file | Setting of the wait |
|---|---|---|
| `uv.lock` | `pyproject.toml` | `exclude-newer` |
| `diagram_reader/package-lock.json` | `diagram_reader/.npmrc` | `min-release-age` |
| `image_decoder/Cargo.lock` | `image_decoder/.cargo/config.toml` | `global-min-publish-age` |
| `rule_engine/Cargo.lock` | `rule_engine/.cargo/config.toml` | `global-min-publish-age` |

## The seven-day wait

**Lock a release only when it is at least seven days old.** Most malicious
releases are found and removed in their first days. The wait keeps them out of
the lock file.

Each setting acts when its tool selects a version. No tool refuses a young
release that the lock file already holds, and an environment variable can turn
each setting off. So `.github/workflows/package-age.yml` reads the lock files of
each pull request. It asks the public registry for the date of
each new release, and refuses a young one. It also refuses a release whose
locked hash the registry does not list.

The check refuses a lock file with a source or a key that it does not know,
because a tool can install an entry that the check does not read. It also refuses
a lock file whose text in the checkout is not the text that git stores. It
refuses each setting in `.npmrc` except the wait and its exceptions, because a
`registry` line can turn off the hashes.

A new version of uv, npm or Cargo can write a new key. Read what the key means,
and then add it to `.github/scripts/package_age.py`.

The lock files do not expire. `uv.lock` records the length of the wait and no
date, so `uv sync --locked` gives the same answer on each day.

## Update one package

1. Look for the package in `pyproject.toml`, `diagram_reader/package.json`,
   `image_decoder/Cargo.toml` or `rule_engine/Cargo.toml`. If the file pins an
   exact version, change the version there. The commands below stay inside that
   requirement.
2. Lock the new version:

   ```sh
   uv lock --upgrade-package <name>
   (cd diagram_reader && npx npm@11.21.3 update <name> --package-lock-only --ignore-scripts)
   (cd image_decoder && cargo update <name>)
   (cd rule_engine && cargo update <name>)
   ```

Use that npm release, and not the npm of Node 22. npm reads `min-release-age`
from 11.10 and `min-release-age-exclude` from 11.17. npm 10 ignores both and
prints no warning.

## An exception

**Only a security fix can skip the wait.** Two things are necessary, in the
settings file of the lock file:

1. One comment line, which the check reads. It gives the date of today, the
   package, its exact version and the reason:

   ```
   # Exception (2027-01-31): name 1.2.3: fixes CVE-2027-0001
   ```

2. What the tool needs to lock the release:

   - **uv:** `exclude-newer-package = { name = "2027-01-31T00:00:00Z" }`, with a
     time just after the release. Then do the two steps above.
   - **npm:** `min-release-age-exclude[]=name`. Then do the two steps above.
   - **Cargo:** no line, because Cargo has no setting for one package. Do step
     1 above, and then run
     `CARGO_RESOLVER_INCOMPATIBLE_PUBLISH_AGE=allow cargo update name --precise 1.2.3`.
     The variable also lets in a young release of each package that `name`
     requires. The check refuses each one that has no exception of its own.

Delete the lines of an exception when the release is seven days old, and lock
again.

## Update uv

`uv.lock` holds the version of uv, in the `dev` group. CI reads the version there:
each `setup-uv` step of the workflows has `version-file: uv.lock`. So the package
age check and the dependency audit read uv as they read each other package.

1. Read the release notes of uv for a change that breaks a setting or a command
   of katra.
2. Install the new version on your own machine. An older uv can read `uv.lock`,
   but when it changes the file, it removes each key that it does not know.
3. Change the version of `uv==` in `pyproject.toml`, and run `uv lock`.
4. Change the version and the digest of the `ghcr.io/astral-sh/uv` line in the
   `Dockerfile`. This command checks that Astral built the image, and prints the
   digest:

   ```sh
   gh attestation verify oci://ghcr.io/astral-sh/uv:<version> --owner astral-sh \
     --format json --jq '.[0].verificationResult.statement.subject[0].digest.sha256'
   ```

   `tests/test_container_image.py` fails where the two versions differ.

## Wheels only

`no-build` in `pyproject.toml` lets uv install a package only from a wheel, the
ready-built form of a Python package. A package with no wheel runs its own code
at the install, and uv refuses it. `no-binary-package` names katra as the one
exception, because the editable install of katra is a build.

When uv reports that a package "has no binary distribution", select a release
that has a wheel for each platform: Linux on x86_64 and arm64, and macOS on
ARM. If no release has one, add the package to `no-binary-package` and give the
reason in a comment. uv then always builds that package from its source.

npm and Cargo are different. Each npm install of katra uses `--ignore-scripts`,
so no npm package runs code at the install. Cargo always builds from source, and
a crate can run a build script.

## What these rules do not cover

- **A change to the check or to an install command.** A pull request runs its own
  copy of the check. Read each change to `package_age.py`, `five_class_read.py`,
  a workflow, a manifest or the `Dockerfile`.
- **Dependabot.** Its `cooldown` setting does not apply to a security update. The
  check reads the lock file of its pull request as it reads each other one. A
  young fix needs an exception on that branch.
- **The build backend of katra.** `uv.lock` does not hold `hatchling` or the
  packages that it requires, so the check does not read them. `exclude-newer`
  and `no-build` apply to them.
- **An install with pip.** pip does not read `[tool.uv]`.
- **What is not in a lock file:** the base images, the GitHub Actions, the apt
  packages, the browser of Playwright, and Node and Rust themselves.
- **The uv program that CI downloads.** `setup-uv` takes the version from
  `uv.lock`, and not the hash. It compares the download with its own list of
  hashes, and compares nothing for a version that the list does not hold. The
  `Dockerfile` pins the image of uv by its digest.

## Sources

- uv: [dependency cooldowns](https://docs.astral.sh/uv/concepts/resolution/#dependency-cooldowns),
  [`no-build`](https://docs.astral.sh/uv/reference/settings/#no-build)
- npm: [`min-release-age`](https://docs.npmjs.com/cli/v11/using-npm/config#min-release-age)
- Cargo: [`registry.global-min-publish-age`](https://doc.rust-lang.org/cargo/reference/config.html#registryglobal-min-publish-age),
  which Cargo reads from 1.100
- Dependabot: [`cooldown`](https://docs.github.com/en/code-security/dependabot/working-with-dependabot/dependabot-options-reference#cooldown-)
