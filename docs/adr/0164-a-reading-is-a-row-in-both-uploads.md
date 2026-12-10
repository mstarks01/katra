# 164. A reading is a row in both uploads

- **Status**: accepted
- **Date**: 2026-12-05
- **Effort**: the image-upload map [#2573](https://github.com/mstarks01/katra/issues/2573),
  tickets [#2571](https://github.com/mstarks01/katra/issues/2571),
  [#2579](https://github.com/mstarks01/katra/issues/2579) and
  [#2586](https://github.com/mstarks01/katra/issues/2586)
- **Relates to**: [ADR 0119](0119-a-source-names-the-owner-file-it-copies.md),
  whose job copies a Source and keeps the report version;
  [ADR 0142](0142-the-install-limit-queues-a-job-and-the-account-limit-refuses-it.md),
  whose Account limits bound the spend;
  [ADR 0162](0162-a-confirmed-image-reading-is-a-typed-field-of-its-source.md),
  whose service is the one writer of a reading's field

## Context

A person can upload a diagram image in two places. The Files upload stores the
image as an Owner File and gives the reading a review page. The direct upload
on the analysis form keeps the image for the analysis, and puts nothing into
the Files section. "Prepare analysis" on a form with an image opens a review
step, which shows the same review component for each image. The person
confirms each reading before the analysis starts. The step shows for each
analysis with an image, because the person's confirm is the only check on
the model's reading.

ADR 0162 makes the service the one writer of a reading's field, and the
service refuses a field that a caller submits. A Files reading has a store row
that the service can read. A direct upload has no Owner File, so nothing holds
its reading between the model call and the submission.

A report also must tell its reader that a diagram text came from a model's
reading of an image, and not from a person's hand.

## Decision

**An upload stores the image, and the analyst's action starts the reading.**
An upload decodes the image in the sandbox at once, so a bad image fails at
upload, and makes no model call. An account whose token window does not take
a reading decodes nothing. A Files upload keeps the decoded PNG as its Owner
File. A direct upload keeps the decoded PNG as an object under a new reading
ID, with a `direct_images` row, until its reading writes a row or one day
passes. The model reads a stored image only on a start: the review page of a
file starts its first reading when it opens, and the review step of the
analysis form starts the reading of each image of the form. One rule decides each start, from the state of the image:
`unread`, `reading`, `failed` or `read`. A first start reads only from
`unread`. "Read again" reads from `failed` too, and "Read again" on a file
also reads from `read`. No start reads from `reading`, so a second start or a
reload of a page makes no second model call. The store keeps the failure of
the last reading of each image, with its message and its cause, so after a
restart a failed image still reads again only on "Read again". A removed or
abandoned image costs no model call.

**"Read again" reads a failed image only where a retry can succeed.** A table
keyed by the closed set of failure causes (`RETRY_CAN_SUCCEED` in
`katra.readings`) gives each cause one answer. A retry can succeed after a
busy decoder, a decode of the stored PNG that fails at read time (a
timeout, a crash or the memory limit, because the PNG decoded once at
upload), a failed call or an empty answer of the model service, an
answer that breaks the schema or a rule of a reading, a store fault, a fault
of the service, image reading that is off, and a spent token window. After a
spent window the start reads again, and the reservation refuses again before
any model call until the window resets. A retry cannot succeed where the
model found no data flow diagram, the model refused the image, the reading
passed the output limit of the model, the image is bad at upload, or the
file is gone. The start rule reads the table for an image with no reading,
so the server refuses each start of a reading of such an image. A file that
holds a reading reads again on "Read again" whatever the cause of its last
failure, because the model already found a DFD in the image. The store keeps
that failure until a later reading writes a row, and the Files review page
shows its reason beside the reading. The answer of the image's state carries
the start rule's answer as `retry`, and each page shows "Read again" only
where `retry` is not false.

**A reading is a row in both uploads.** The model call writes a reading row
for the Account. A Files reading's row names its Owner File, and a direct
upload's row names none. The edits and the confirmation write to the row. The
form submits the reading ID, and the server builds the Source from the row.
`/analyze` and `/v1` both refuse a submitted field.

**A direct upload's row holds the image name.** The row of a Files reading
takes its label from its Owner File. The row of a direct upload has no Owner
File, so it holds the name of the uploaded image in `name`, and the Source
takes that name as its label. A row holds `owner_file_id` or `name`, never
both and never neither. The store refuses a name that a Source refuses as a
label.

**A job keeps no image bytes.** The reading's field holds the SHA-256 of the
decoded PNG, the model that read it, and the Account and the time of the
confirmation. A person who wants to keep the image uses the Files upload.

**The report names the image, not the Account.** `SourceRef` gets one
optional field, `image`, with the PNG's SHA-256 and the model. The report page
shows "Read from an image" and the digest beside the label. A shared report
does not name an Account, for the reason that ADR 0119 keeps `owner_file_id`
out of `SourceRef`. The field defaults to `None`, so `SCHEMA_VERSION` stays
`"4.3"`, as in ADR 0119.

**A direct upload's row expires at a fixed age.** The server deletes the row
24 hours after it creates it, whether a job used it or not. A submission that
names an expired row gets the refusal for a missing Owner File. When the
person removes the row from the form, the server deletes the row at once.
From the remove on, no route of the form answers the reading. If the model call
still runs, the call can still write its row, and the server deletes that row
at the end of the call, before the next reading of the account starts. Where
that delete fails, the row stays until the sweep
of its lifetime.

**A reading spends from the Account's token window.** Before the model call,
a reading reserves an estimate in the same atomic step as a job's admission:
the tokens of the sent PNG, the instruction and the output bound. A table keyed
by Vendor gives the token count of an image. The adapter can ask again once
when an answer fails its schema, and the second call sends the image and the
first answer again. So the estimate is the sum of each call that the adapter
can make: the first call, and each re-ask that `MAX_REASKS` allows. Each
re-ask adds the image, the text, the earlier answers, the error text and one
more output bound. The measured usage replaces the
estimate at the end. Each model call keeps its own usage row, so a second
reading of a direct upload after a failure reserves again. Several readings
can start at once, so a check before the
call and an addition after it would let them all pass the window together. No
count limit of rows applies.

**A Files image has one confirmed reading and at most one draft.** "Read
again" makes a new model call on the same Owner File and writes a draft row
beside the confirmed row. A confirm of the draft deletes the old row, and a
discard deletes the draft. A second "read again" replaces the draft. Until the
confirm, a submission that names the old reading ID still works. After it, the
submission gets the refusal for a missing Owner File.

**A Files reading lasts as long as its image.** A draft, and a first reading
that nobody confirmed, stay until the owner confirms them, discards them, or
deletes the image. The delete of an Owner File removes its reading rows in the
same transaction, so a later submission of one of those IDs gets the refusal
for a missing Owner File.

## Considered options

- **The upload reads the image at once.** Rejected: a removed image, or a
  form that the analyst leaves, then spends a model call, and the analyst
  did not ask for the reading.

- **The job keeps the PNG as a fourth object.** Rejected: the analysis reads
  only the confirmed text and field, so the image is evidence for no claim. The
  object would add a binary type to the job store, a byte limit for images,
  and a choice about images in a shared report.
- **A direct upload also saves an Owner File.** Rejected: the person did not
  ask to keep the file, and the Files section would fill with images.
- **The report does not change.** Rejected: a shared report would then hide
  that a model wrote the diagram text, and that fact changes how much a reader
  trusts each element.
- **The browser holds the reading, and a signed token carries the digest and
  the model.** Rejected: the server would then trust the client for the typed
  DFD and need a signing key, against ADR 0162.
- **The submission deletes the row.** Rejected: a submission that fails after
  the copy would lose the confirmed reading, and the person would pay for a
  second model call.
- **A count limit of unexpired rows.** Rejected: the rows expire within a day
  and are small, so the limit would guard almost nothing.
- **"Read again" replaces the row at once.** Rejected: a poor new reading,
  or a review that stops halfway, would lose the confirmed reading and its
  edits.
- **Every reading of a file stays as a history.** Rejected: no use needs it,
  and it would need a cleanup rule.
- **A draft expires after 24 hours.** Rejected: the Files page shows the
  draft, and the owner can finish a review on a later day without a second
  model call.
- **A reading row outlives its deleted image.** Rejected: no page would show
  the row, and nobody could delete it.

## Consequences

- A direct upload writes state before the submission, so a sweep deletes the
  expired rows.
- A direct upload's stored image is an object until its reading writes a
  row, so a restart keeps it. A reading that runs at a restart ends with its
  process, and the image reads as `unread` again.
- An analyst who uploads a file to Files and never opens its review gets no
  reading of it, and the analysis cannot use it.
- For up to 24 hours a used row and its job hold the same reading. One reading
  ID can start more than one job.
- After the job runs, nobody can see the image that the person confirmed
  against. The digest proves which image it was.
- An Account can use most of its token window on readings, and then has less
  for the analysis.
- A deployment that sets only `max_jobs_per_window` has no bound on readings.
- A forgotten draft stays on its file until the owner acts on it.
- A person who has the review page open loses unconfirmed edits when the image
  is deleted in another tab.
