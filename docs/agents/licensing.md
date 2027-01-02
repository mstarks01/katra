# Licensing

What you may copy into this repo, and what you must record when you do.

## The split

Apache-2.0 covers the code. It does not cover everything in the tree.

`frameworks/asvs/catalog.json` and the 17 files at
`frameworks/asvs/lanes/*/skill.md` reproduce the 345 requirement sentences of
OWASP ASVS 5.0.0. OWASP publishes ASVS under CC BY-SA 4.0. Those 18 files carry
CC BY-SA 4.0 and its ShareAlike condition.

`NOTICE` is the authoritative list. `THIRD_PARTY` in
`tests/test_license_lints.py` is the same fact in a form the lints read.

## The rule that reaches you

**Never copy a sentence out of a governed file into a file that is not
governed.** Write the point in your own words instead.

This is the failure that costs something, and it is easy to make. A requirement
sentence reads like ordinary prompt text. Pasting one into a new lane, a test
fixture, an exemplar, a docstring or a doc puts ShareAlike text inside an
Apache-2.0 file, and the distribution stops matching what `NOTICE` says it is.

`test_no_upstream_sentence_appears_in_an_ungoverned_file` catches this. It
fingerprints every fifteen-word run of the upstream sentences and looks for those
words anywhere in the tree. An upstream sentence of fewer than fifteen words has
one fingerprint, the run of all its words. Reformatting does not hide a passage
from the lint: case, punctuation and markup are all stripped before the
comparison. The lint cannot catch a copy of only a part of a sentence where the
part has fewer than fifteen words. The rule applies to that part all the same.

**Citing a standard is always fine.** STRIDE's lanes point at OWASP identifiers
such as `A01` and `ASI08` and carry no obligation, because a short identifier is
not the expression it points at. The question the lint asks is whether a reader
receives the upstream author's words, never whether the upstream project is
mentioned.

## The links to other standards

`docs/standards-links.toml` holds identifiers of three standards. It stays under
Apache-2.0 by the rule for a citation above: it copies no definition and no
other text of a standard. Each licence below applies to a copy of the work.

| Standard | Licence of the work |
|---|---|
| W3C Data Privacy Vocabulary | [W3C Software and Document License](https://github.com/w3c-cg/dpv/blob/165151ba74c94b2049ae4c3aad000ac622dd3a8e/LICENSE.md). A copy of a part keeps the notice and states each change. |
| CycloneDX | [Apache-2.0](https://github.com/CycloneDX/specification/blob/480d561acd3ef8848f8f2b90a3a25be56c45a450/LICENSE) |
| MITRE D3FEND | [MITRE terms of use](https://d3fend.mitre.org/tou/). A copy keeps the copyright line and the licence. |

Do not add a definition from a standard to the file. `tests/test_standards_links.py`
refuses a link identifier that holds a space.

## When you add a framework package

A package that quotes a published standard inherits that standard's licence.

1. Give the SPDX identifier in `license` of `frameworks/<name>/framework.toml`.
   The package does not load without it. Where another project wrote the texts of
   the units, `unit_text_credit` names it, and a page shows that line.
2. If it is not `Apache-2.0`, add a `THIRD_PARTY` entry naming the upstream
   licence, the files it governs, and a reader for the upstream text.
3. Write the matching `NOTICE` section. The lints fail until it names the work,
   its licence, and every governed path.

State the reason as a property of the framework, never as its name — see
[framework-parity.md](framework-parity.md).

## When you add a corpus case

A case converted from somebody else's model records its source **and its
licence** in the `provenance` field of its `case.json`. A case that names an
upstream URL and no licence fails
`test_every_corpus_case_from_an_external_source_names_its_license`.

Attribution-only licences (CC BY 4.0, MIT, Apache-2.0) permit the conversion to
carry the repo licence, so the case stays Apache-2.0 and `NOTICE` credits the
source. A ShareAlike source does not permit that, and the converted case would
have to carry the upstream licence instead.

## When you add a dependency

`test_no_locked_dependency_is_copyleft` reads `uv.lock` and refuses AGPL, GPL,
LGPL, SSPL, EUPL, OSL, CPAL and CDDL. MPL-2.0 passes, because its copyleft is
per-file and an unmodified file travels inside a larger work under other terms.

A development tool is run rather than shipped, so its licence puts no condition
on the wheel. The check cannot see which dependency group a distribution arrived
in, so declare that case in `DECLARED_COPYLEFT` with the reason.

`test_no_locked_npm_package_is_copyleft` applies the same tokens and the same
`DECLARED_COPYLEFT` table to `diagram_reader/package-lock.json`. The container
image ships the reader as one bundle that holds the code of the production
packages (ADR 0160), and the lint holds the development packages to the same
rule. The lint reads each licence from the installed `package.json` under
`diagram_reader/node_modules/`, because the lockfile does not state a licence
for each package. npm installs no optional package of another platform, so for
such a package the lint reads the licence from its lockfile entry. A package
with no licence that the lint can read fails it. Read the licence text that
the package ships, and record its SPDX identifier in `NPM_LICENSE_FROM_TEXT`.
Where `node_modules` is absent, the lint fails and names the install step.

`test_no_locked_crate_is_copyleft_and_each_states_a_license` applies the same
tokens and the same `DECLARED_COPYLEFT` table to `image_decoder/Cargo.lock` and
`rule_engine/Cargo.lock`. The container image ships the image decoder and the
rule engine as static binaries that hold the code of their crates. The lint reads
each licence from the `Cargo.toml` of the fetched crate under
`$CARGO_HOME/registry/src/`, because the lock file states no licence. Where a
crate is not fetched, the lint fails and names the fetch step. The `rust` stage
of the `Dockerfile` puts the licence files of each crate in
`/app/rust_licences/` of the image, and the copyright file of the Rust standard
library, which also covers the musl libc that each static binary holds.

## When you vendor a file

A vendored file is an upstream file that the repo holds unchanged, such as
`src/katra/emoji-data.txt` and the axe-core script in `tests/axe/`. Give it a
`THIRD_PARTY` entry and a `NOTICE` section, and keep the upstream licence
file beside it. A test holds the file to its SHA-256, so a change to it fails.
MPL-2.0 is acceptable here for the reason above: it applies to each file, and
the file stays unchanged.

## What the lints do not decide

Whether the code licence stays Apache-2.0. That is open by decision and gets
revisited at 1.0. There is no contributor licence agreement, so relicensing
depends on the copyright staying single-holder.
