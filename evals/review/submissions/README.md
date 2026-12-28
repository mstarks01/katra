# Review submissions

Each JSON file in this directory is one contributed human review. It is the canonical contribution artifact for the review UI and the standalone review page.

A submission contains the reviewer's independent list, marks on recorded findings, missed issues, notes, and SHA-256 digests of the case material they reviewed. Contribution CI binds `submitted_by` to the GitHub account that opened the pull request and validates the recorded case IDs, finding keys, and digests before merge.

The key of a mark is the fingerprint of the recorded finding that the mark answers. The key uses the version that `VERSION_FOR` in `evals/harness/fingerprint.py` gives for the framework of the finding: version 6 for STRIDE and version 7 for ASVS. A mark answers only the finding whose current key is equal to the mark key. Validation refuses a mark whose key names no recorded finding of the case.

A later edit to a corpus case does not rewrite an old review. The digest mismatch means that the review no longer clears the changed case; a new review records the new bytes. A correction arrives as a new JSON file.

A new fingerprint version of a framework is the one change that rewrites a merged review (`evals/VOTING.md`, "When the match rule changes"). The maintainer rewrites each mark to its new key, in a commit of its own. The name of a file holds the digest of its bytes (`submission_name` in `evals/harness/envelope.py`), so a rewritten file takes a new name. A signed note keeps its text, so a note can name a file by an earlier name.

New review pull requests should add **one JSON file and nothing else**. The review UI's **Show files** action displays the exact path and contents before contribution.
