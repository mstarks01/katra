# 166. The code decides which models read images

- **Status**: accepted
- **Date**: 2026-12-07
- **Effort**: [#2631](https://github.com/mstarks01/katra/issues/2631), with
  [#2629](https://github.com/mstarks01/katra/issues/2629) and
  [#2630](https://github.com/mstarks01/katra/issues/2630)
- **Relates to**: [ADR 0164](0164-a-reading-is-a-row-in-both-uploads.md),
  whose image uploads this turns on;
  [ADR 0162](0162-a-confirmed-image-reading-is-a-typed-field-of-its-source.md),
  whose reading this model writes

## Context

The image upload is a core feature. It works only where the model of
`read_image` reads images. The operator stated that fact with
`reads_images = true` in `config/model_tiers.toml`. The Settings page had no
field for it, and a model that the page saved could not replace the model of
a row that stated it. So an operator who used only the Settings page got no
image upload. The Files page then said only that it keeps text and Mermaid
files.

The pinned LiteLLM map marks image models with `supports_vision`. On
2026-12-07, the map of LiteLLM 1.104.0 held 300 OpenRouter chat models that
call tools, and marked 234 of them. The map lags each new model, so a rule on
the map alone refuses a new image model until the next LiteLLM pin.

## Decision

**The code decides whether a model reads images.** `reads_images` is no
longer a key of `config/model_tiers.toml`, and the loader refuses it.
`katra.model_gate.reads_images` is the one reader. The build, the image pages,
the reading guard and the Settings page ask it.

**The map answers first, then the vendor's list.** A model that the map marks
with `supports_vision` reads images. For another model, the vendor's own list
of models answers, where that list names the input types of each model.
`IMAGE_MODEL_LISTS` holds one reader for each vendor, or `None`. OpenRouter's
public list names the input types of each model, so a model there reads
images where its inputs hold `image`. Both answers test image input alone. The
other vendors have no reader, so the map alone answers for them.

**A read of a list is bounded and fails closed.** The read sends no key. It
waits at most 5 seconds for each network step, stops at the first chunk after
10 seconds, and reads at most 16 MB. The lookup of the host name has no bound
of its own. OpenRouter's list was 920 KB on 2026-12-07. The read does not run
while `KATRA_OFFLINE` is set. A failed read logs its reason and keeps it, and
the model then reads no image. No new read starts for 60 seconds after a
failure. The save refusal names the reason, and the image pages say that the
service cannot confirm image support. A list that a read found stays for the
life of the process.

**The Settings page offers only image models for `read_image`.** The model
row of the tier that `read_image` runs on suggests only the models that
`reads_images` passes. A save that leaves `read_image` on a model that reads
no image is refused, and the refusal names that row.

**The pages say why they take no image.** Where the model reads no image, the
Files page and the analysis form refuse a picked image with the reason, and
name the Settings page.

## Consequences

- A model that the map marks wrongly, or that the vendor lists wrongly, gets
  the wrong answer. The build's offline image-request check still runs on the
  row of `read_image`.
- The Settings page and the start of the web app can read OpenRouter's list
  once. The start then waits for that read: at most 15 seconds after the
  host name resolves. A start whose read fails turns image upload off until
  the next save of the settings or the next start.
- The Settings page reads a vendor's own list only for a vendor that a
  binding selects. For each other vendor, the page suggests the image models
  of the pinned map. The save still asks `reads_images`, so it reads the list
  of the vendor that the save chooses.
- The build runs the image-request check on the row of `read_image`
  whenever its model reads images, and that check needs `max_output_tokens`
  in the row's sampling block. A sampling file that drops that bound fails
  the build where its model reads images.
- A vendor that later publishes the input types of its models gets a reader
  in `IMAGE_MODEL_LISTS`, and needs no other change.
