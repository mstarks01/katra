# 176. The service does not sign a report

- **Status**: accepted
- **Date**: 2026-12-22
- **Supersedes**: [ADR 0022](0022-attestations-are-detached-and-say-only-origin.md),
  whose signature format, verifier and keyring are removed
- **Amends**: [ADR 0065](0065-a-job-record-splits-into-rows-and-two-objects.md),
  whose context gave the signature as a reason

## Context

ADR 0022 defined a detached signature over a report, and a command that
verified it. The function that signs had no caller in the service: no job, no
route and no export used it, and no setting named a private key. The service
gave no user a signature, so the verifier had nothing from the service to
verify. The code, its guide and its tests still had a cost for each reader and
each change.

## Decision

**The service signs no report, and the repository holds no verifier.**

- The digests in a report stay. They are unkeyed. A person who holds the file
  can change it and compute the digests again, so they show no origin.
- While the service holds the job, a person checks a file against its report.
  An administrator can open the analysis of each account (ADR 0149). The engine
  stores no report, so its caller must keep a trusted copy.
- Certification stays. It is a result on the job record about the execution
  identities of a run, and it never read a signature.
- The report schema and its version do not change, because a signature was
  never a field of the report.

## Considered options

- **Keep the code for a later use.** Rejected: a verifier with no signer tells a
  reader that a check exists, and no report can pass it.
- **Sign each export now.** Rejected: no known reader relies on a report file
  without access to the service.

## When to build it again

Build a signature when one of these is true:

- A machine makes a decision from a report file that a user holds.
- A person who has no access to the service relies on a report file.

The service must then sign each export itself, and a decision must say where it
keeps the private key. ADR 0022 records the format that was designed and the
reasons for it.
