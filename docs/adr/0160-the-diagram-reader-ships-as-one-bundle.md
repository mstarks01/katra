# 160. The diagram reader ships as one bundle

- **Status**: accepted
- **Date**: 2026-12-05
- **Effort**: [#2533](https://github.com/mstarks01/katra/issues/2533)
- **Relates to**: [ADR 0121](0121-mermaid-s-own-parsers-read-a-diagram-s-structure.md),
  whose reader this builds;
  [ADR 0122](0122-the-first-run-app-installs-the-diagram-reader.md), whose
  install step also builds the bundle;
  [ADR 0141](0141-the-public-origin-decides-the-network-posture.md), whose image
  ships the bundle

## Context

The container image held 218 MB of npm packages for the diagram reader. A
trace of each file that `read.mjs` loads over 24 diagrams found 1,774 files,
2.6 MB. Most of the packages are Mermaid's drawing code, which a parse does
not run. One of them, `elkjs`, is EPL-2.0. Mermaid loads elkjs only to lay out
a drawing, through a dynamic import, so a parse does not reach it.

An esbuild bundle of `read.mjs` gave the same output, byte for byte, on each
of the 24 diagrams. jsdom resolves `xhr-sync-worker.js` by its path when it
loads, and it does not run that file for a parse, so the file must sit
beside the bundle.

## Decision

**Node runs one bundle.** `npm run build` runs `diagram_reader/build.mjs`.
It writes `diagram_reader/dist/`:

- `read.mjs`, with each package that `read.mjs` imports in one file;
- `read.mjs.LEGAL.txt`, the licence comments that esbuild takes out of the
  code;
- `NOTICES.txt`, the name, the version and each licence file of each
  bundled package;
- `xhr-sync-worker.js`.

`katra.diagrams` runs `dist/read.mjs` with the same time limit, memory limit
and environment as before. Where the bundle is missing, the reading raises
`DiagramReaderMissing`, and the message names the install and the build.
Where a file beside the bundle is missing, `read.mjs` exits with code 3, and
the reading raises the same fault.
Git does not hold `dist/`: `package.json` and `package-lock.json` stay the
source, and each build reads them.

**A stub replaces elkjs.** An esbuild alias maps the elkjs path that Mermaid
imports to `elk-stub.mjs`, whose `ELK` class throws when anything constructs
it. The build fails where a file of the elkjs package reaches the bundle, so
a Mermaid release that imports elkjs by another path cannot bring it back
unseen.

**One build for the image, CI and a checkout.** esbuild is an exact
development dependency in the lock file. The `node` stage of the
`Dockerfile`, the offline suite in CI, the first-run app (ADR 0122) and the
`/v1` deploy step each run `npm ci --ignore-scripts`, then `npm run build`.
The diagram tests in CI run against the bundle that the build wrote.

**The image ships `dist/` and no `node_modules`.** The `node` stage also
writes `dist/sbom.cdx.json`, a CycloneDX SBOM of the locked production
packages, with `npm sbom --omit dev`. An image scanner reads each bundled
package and its version from it. The image job reads one flowchart with the
bundled reader, checks that the image holds no `node_modules` for the
reader and that the bundle holds no `org.eclipse.elk` text, and checks that
the SBOM lists mermaid, dompurify and jsdom at their locked versions. The
build reads the input files of the bundle, and the image job reads the
bundle itself, so a fault in one check does not hide elkjs code.

## Consequences

- Measured on 2026-12-05 with esbuild 0.28.2, one reading takes about
  0.60 s, against 0.89 s with `node_modules`. Peak memory is about 174 MB,
  against 150 MB. The memory limit of 256 MB stays.
- `dist/` holds 7.2 MB with the SBOM. A local install of the same lock file
  holds 215 MB of `node_modules`.
- The SBOM lists the whole locked production tree, elkjs too, although the
  bundle holds no elkjs code. A scanner can report an elkjs fault that does
  not apply to the image.
- A developer who changes `read.mjs` or the lock file runs `npm run build`
  again before the tests. CI always builds from the tree.
- `package.json` overrides `parse5` to 8.1.1, because jsdom 26 asks for
  `parse5` 7, which CVE-2026-133245 affects. A jsdom that asks for `parse5`
  8.1.1 or newer needs no override. jsdom 30 and 31 need Node 22.22.2, above
  the Node floor of the reader. jsdom 29 accepts the floor, but its code reads
  `__dirname`, which the bundle does not define.
- A wheel holds the reader's source and lock file, and no bundle. The
  install step and the build run in the wheel's directory, as ADR 0122
  states.
- The npm licence lint still reads each locked package. For an optional
  package of another platform, which npm does not install, it reads the
  licence from the lock file.

## Considered options

- **Ship `node_modules`.** Rejected: 218 MB, and a scanner sees EPL-2.0 code
  that a parse never runs.
- **Commit the bundle.** Rejected for the reason ADR 0122 gives: a large
  generated file in git, and a check on each upgrade that the bundle matches
  the lock file.
- **Bundle elkjs too.** Rejected: 1.5 MB of EPL-2.0 code that a parse never
  runs.
