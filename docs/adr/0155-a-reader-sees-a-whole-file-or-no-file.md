# 155. A reader sees a whole file or no file

- **Status**: accepted
- **Date**: 2026-12-02
- **Relates to**: [ADR 0065](0065-a-job-record-splits-into-rows-and-two-objects.md),
  [ADR 0092](0092-the-settings-directory-and-its-strict-env-file.md),
  [ADR 0150](0150-a-client-secret-is-encrypted-under-a-key-that-the-database-does-not-hold.md),
  and the review of [#2464](https://github.com/mstarks01/katra/issues/2464), finding F7

## Context

The service made `secret.key` and each object of the filesystem object store
in two steps. It created the file under its name with `O_EXCL`, and then it
wrote the bytes. Between the two steps the name held an empty or short file:

- A save that read `secret.key` in that gap found a key of the wrong length
  and refused.
- A process that stopped in that gap left a short `secret.key`. Each later
  save refused, and the start refused, until an operator deleted the file.
- The object store called no `fsync`. The job store writes an object before
  the row that names it, so a power loss after the commit of the row could
  leave a row that names an empty object.

## Decision

**A reader sees a whole file or no file.** `katra.file_writes` is the one
module that writes a named file. Each write puts the bytes in a partial file
in the directory of the target, with mode `0600`, and calls `fsync` on it.
Then one step gives the bytes the target name, and `fsync` runs on the
directory. Each folder that a write needs gets `fsync` on its parent, also
where another writer made it. The
partial file is in the same directory, because a link or a rename is one step
only inside one filesystem.

- **`create_file`** gives the name by `os.link`. A link never replaces an
  entry, so the first writer of a name wins, and a second writer gets
  `FileExistsError`. `secret.key` and each object use it. A failed `fsync` on
  the directory keeps the whole file, because a reader can already hold it.
- **`replace_file`** gives the name by `os.replace`. It keeps the mode of the
  regular file that it replaces, and the partial file has that mode. The
  output files of the command-line tools use it.

**A partial file has one name form**, which `is_partial` reads. A process that
stops between the write and the last step leaves a partial file, never a
part of the target. The orphan sweep deletes an old partial file under the
object root.

**A lint holds the rule.** `tests/test_file_write_lints.py` finds each call in
`src` and `webapp` that writes, renames, links or copies a file. Each one
outside `katra.file_writes` must have a reason in the lint's table. Two
functions have one: the unnamed TLS key file of `katra.network`, and the empty
SQLite file that `katra.sql_store` makes before SQLite fills it.

## Consequences

- A filesystem without hard links cannot hold `secret.key` or the
  filesystem object store. ext4, XFS, btrfs, tmpfs and NFS have hard links.
  FAT, exFAT and some SMB mounts have none, and there the save of a secret
  and each object put fail with an `OSError`.
- Each object put costs two `fsync` calls, and one more for each folder of
  its key.
- A partial file in the settings directory stays after a stop. It has mode
  `0600` in a directory with mode `0700`.
- The `evals` tools and the scripts under `.github` are outside the rule. They
  write run artifacts that a new run makes again.
