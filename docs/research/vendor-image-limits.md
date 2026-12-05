# Image formats and size limits of each Vendor, and how LiteLLM sends an image (#2567)

**Question.** For each Vendor row in `katra.vendors`, which image formats does
the model accept, and which size limits apply? How does the pinned LiteLLM send
an image to each Vendor? Where can LiteLLM or ADK drop an image without an
error?

**Probed against.** Repo `5a8938f0`, `litellm==1.104.0`, `google-adk==2.5.0`.
The vendor pages were read on 2026-12-05. The probe made no model call and no
vendor call. `KATRA_OFFLINE=1` was set.

**Scope.** The Vendor rows are `vertex`, `anthropic`, `openai`, `bedrock`,
`gemini` and `openrouter` (`src/katra/vendors.py`). The example models are the
rows in the comment of `config/model_tiers.toml`: Claude on `anthropic`,
`bedrock` and `openrouter`; Gemini 2.5 on `gemini` and `vertex`; `gpt-4o` and
`gpt-5.6-sol` on `openai`. The `vertex` row also serves Claude.

## Summary

| Vendor | Formats | Hard limits per image | Vendor downscale | Silent drop risk in LiteLLM |
| --- | --- | --- | --- | --- |
| `anthropic` (Claude) | JPEG, PNG, GIF, WebP | 10 MB base64, 8000 × 8000 px; a stricter limit above 20 images (the page says 3,000 px is safe) | Yes: long edge 2,576 px and 4,784 tokens (Claude 4.7 and later), else 1,568 px and 1,568 tokens | None in a user message. An unknown MIME type goes to the API unchanged and the API rejects it. |
| `bedrock` (Claude via Converse) | png, jpeg, gif, webp | 3.75 MB, 8000 × 8000 px, 20 images (Converse); Claude page says 5 MB base64 | Yes, by the Claude model (same tiers) | An image in a system message is dropped. LiteLLM raises `ValueError` for a format outside the four. |
| `openai` | PNG, JPEG, WebP, non-animated GIF | 512 MB payload, 1,500 images, 30,000 patches | Yes: `gpt-5.6-sol` high fits 2048 × 2048 and 2,500 patches; `gpt-4o` fits 2048 × 2048, then 768 px short side | None in a user message. LiteLLM strips only the `format` key. |
| `gemini` (Developer API) | PNG, JPEG, WebP, HEIC, HEIF | 20 MB total inline request; 3,600 images | Tiles: 258 tokens per 768 × 768 tile | An image in a system message is dropped. |
| `vertex` (Gemini 2.5) | PNG, JPEG, WebP, HEIC, HEIF | 256 MB inline part (30 MiB on older endpoints); 3,000 images | "Pan and Scan", 258 tokens per image | An image in a system message is dropped. |
| `vertex` (Claude) | as `anthropic` | Claude page: 10 MB base64 in the limit list, 5 MB base64 in the platform note | as `anthropic` | as `anthropic` |
| `openrouter` | PNG, JPEG, WebP, GIF | Not stated; the upstream provider sets it | Not stated; the upstream model applies its own | None in LiteLLM. OpenRouter documents no behaviour for a model with no image input. |

ADK has a drop of its own for every Vendor. A `types.Part` with
`inline_data` but no `mime_type`, or with empty `data`, becomes no content
part at all. ADK raises no error and logs nothing.

## The send path

Katra calls models through ADK's `LiteLlm`. ADK converts each
`types.Part(inline_data=Blob(data, mime_type))` to an OpenAI content part
`{"type": "image_url", "image_url": {"url": "data:<mime>;base64,<data>"}}`. It
adds no `format` key and no `detail` key.
Source: `google/adk/models/lite_llm.py` lines 1247-1343 (`_get_content`).

LiteLLM then translates that part for each Vendor. LiteLLM does no size check
and no resize on a base64 data URL. Its only image size limit,
`MAX_IMAGE_URL_DOWNLOAD_SIZE_MB`, applies when it downloads an `http(s)` URL.
Source: `litellm/litellm_core_utils/prompt_templates/image_handling.py` lines
17-124. LiteLLM does not read `supports_vision` on the chat path of these six
Vendors, so it does not remove an image for a model with no vision flag. The
pinned model map gives `supports_vision: true` for each example model except
`vertex_ai/gemini-2.5-pro`, which has no entry under that key.

### `anthropic`

- LiteLLM uses `anthropic_messages_pt`. Each `image_url` part in a user
  message becomes `{"type": "image", "source": {"type": "base64", "media_type",
  "data"}}`. Source: `litellm_core_utils/prompt_templates/factory.py` lines
  2342-2440 and `create_anthropic_image_param`, lines 824-870.
- `convert_to_anthropic_image_obj` splits the data URL and copies the MIME type
  with no check against a list. Source: same file, lines 789-822. So
  `image/jpg` or `image/bmp` reaches the API, and the API rejects it.
- An image part in a system message becomes a system block with
  `type: "image_url"` and `text: None`. The API rejects that block. It is an
  error, not a drop. Source: `llms/anthropic/chat/transformation.py`,
  `translate_system_message`.

### `vertex` with Claude

- The same `anthropic_messages_pt` path, with `force_base64` set for a
  `vertex_ai` provider. A data URL is base64 already, so nothing changes.
  Source: `factory.py` lines 2382-2386.

### `bedrock`

- LiteLLM uses the Converse path. `BedrockImageProcessor._parse_base64_image`
  takes the subtype after `image/` as the format.
  `_validate_format` raises `ValueError` when that format is not in
  `["png", "jpeg", "gif", "webp"]`. So `image/jpg` fails before the call.
  Source: `factory.py` lines 3438-3481 and
  `llms/bedrock/chat/converse_transformation.py` lines 770-771.
- `_transform_system_message` keeps only the text parts of a system message.
  It drops an image part with no error. Source: `converse_transformation.py`
  line 1473. The offline probe below confirms it.

### `gemini` and `vertex` with Gemini

- `_gemini_convert_messages_with_history` sends a data URL through
  `_process_gemini_media`, which builds `{"inline_data": {"data",
  "mime_type"}}`. The MIME type is not checked for a data URL. Source:
  `llms/vertex_ai/gemini/transformation.py` lines 691-760 and line 578.
- A `detail` key maps to `media_resolution`: `low`, `medium`, `high`,
  `ultra_high`. ADK sends no `detail`, so no `media_resolution` goes out.
  Source: same file, lines 114-125.
- `_transform_system_message` concatenates only the `text` of each system
  content part. It drops an image part with no error. Source: same file,
  line 1408. The offline probe below confirms it.

### `openai` and `openrouter`

- `OpenAIGPTConfig._transform_messages` keeps the `image_url` part. It removes
  only the LiteLLM `format` key. It also moves an image out of a `tool`
  message into a following user message. Source:
  `llms/openai/chat/gpt_transformation.py` lines 266-372.
- `OpenrouterConfig` inherits that transform and changes only
  `cache_control` placement. Source: `llms/openrouter/chat/transformation.py`
  lines 40-165.
- All example models are in `chat` mode in the pinned model map, so LiteLLM
  does not route them to the Responses API.

## Vendor limits

### Claude (`anthropic`, `bedrock`, `openrouter`, `vertex`)

Source: <https://platform.claude.com/docs/en/build-with-claude/vision>.

- Formats: `image/jpeg`, `image/png`, `image/gif`, `image/webp`. Claude uses
  only the first frame of an animation.
- Size per image: 10 MB base64 on the Claude API and on Claude on Google Cloud
  (Google managed). 5 MB base64 on Amazon Bedrock. The front matter of the same
  page gives 5 MB base64 for Google managed. The two statements disagree.
- Dimensions: 8000 × 8000 px. Above 20 images in one request, a stricter limit
  applies; the page says to keep each dimension at 3,000 px or less.
- Images per request: 600, or 100 for a model with a 200k-token context.
- Token cost: `⌈width / 28⌉ × ⌈height / 28⌉` visual tokens.
- Downscale: Claude 4.7 and later models downscale above a 2,576 px long edge
  or 4,784 visual tokens. Other models downscale above 1,568 px or 1,568
  tokens. Claude keeps the aspect ratio. Example: 1920 × 1080 is not resized
  on the high-resolution tier and costs 2,691 tokens.
- An image block can ask for an error in place of a downscale. LiteLLM does
  not set that field.

### Amazon Bedrock Converse (`bedrock`)

Sources:
<https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Message.html>,
<https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ImageBlock.html>.

- Formats: `png | jpeg | gif | webp`.
- Up to 20 images. Each image is no more than 3.75 MB, 8000 px high and
  8000 px wide.
- Images are allowed only when the `role` is `user`.
- 3.75 MB of raw bytes is 5 MB in base64, so this agrees with the Claude page.

### OpenAI (`openai`)

Source: <https://developers.openai.com/api/docs/guides/images-vision>.

- Formats: PNG, JPEG, WebP, non-animated GIF.
- Up to 512 MB of payload and 1,500 images in one request. The page states no
  byte limit for one image. Above 30,000 patches after resize, the API rejects
  the image.
- `gpt-5.6-sol` uses the patch model. With `detail: high`, the image fits
  2048 × 2048 and 2,500 patches. With `auto` (the default) or `original`, the
  API keeps the dimensions unless a side exceeds 65,535 px. Tokens are
  `⌈width/32⌉ × ⌈height/32⌉ × 1.2`.
- `gpt-4o` uses the tile model. With `high` or `auto`, the image fits
  2048 × 2048. Then the short side goes to 768 px if it is larger. Tokens are
  85 plus 170 for each 512 px tile.
- The API can resize an image before the model reads it.

### Gemini Developer API (`gemini`)

Source: <https://aistudio.google.com/docs/image-understanding>
(redirect target of `ai.google.dev/gemini-api/docs/image-understanding`).

- Formats: `image/png`, `image/jpeg`, `image/webp`, `image/heic`,
  `image/heif`. GIF is not in the list.
- Inline data limits the whole request (text, system instructions and inline
  bytes) to 20 MB.
- Up to 3,600 images in one request.
- Tokens: 258 when both dimensions are 384 px or less. A larger image is cut
  into 768 × 768 tiles of 258 tokens each.
- `media_resolution` is documented for Gemini 3 only.

### Vertex AI Gemini 2.5 (`vertex`)

Source: <https://docs.cloud.google.com/vertex-ai/generative-ai/docs/multimodal/image-understanding>.

- Formats: `image/png`, `image/jpeg`, `image/webp`, `image/heic`,
  `image/heif`.
- Up to 3,000 images and PDFs in one prompt.
- Inline part: 256 MB, or 30 MiB on endpoints that are not migrated.
- Tokens: for models before Gemini 3, each image is processed with
  "Pan and Scan" and costs 258 tokens.
- The page gives no resize rule for 2.5 models.

### OpenRouter (`openrouter`)

Source: <https://openrouter.ai/docs/guides/overview/multimodal/image-understanding.md>.

- Formats: `image/png`, `image/jpeg`, `image/webp`, `image/gif`.
- An image is a URL or a base64 data URL.
- The page states no size limit. It says the image count changes with the
  provider and the model.
- The page states no resize, and no behaviour for a model with no image input.
  The upstream limits apply: the Claude limits above for the example models.

## Offline probe

`KATRA_OFFLINE=1`, `LITELLM_LOCAL_MODEL_COST_MAP=True`, repo venv. The probe
called the conversion functions directly and sent nothing.

```text
no mime -> ['text']
empty data -> ['text']
png -> ['text', 'image_url']
gemini system: {'parts': [{'text': 's'}]}
bedrock system: [{'text': 's'}]
```

The first two lines are ADK `_get_content` with a text part and an image part.
The image part with no MIME type and the image part with empty data are both
gone. The last two lines are a system message with a text part and an image
part. LiteLLM keeps only the text for Gemini and for Bedrock.

## What the facts give the size decision

These are facts for the `read_image` size and for the offline gate check of
decision 4. They rule nothing.

- PNG, JPEG and WebP are the only formats that all six Vendors accept.
- The smallest byte limit for one image is Bedrock: 3.75 MB raw. The smallest
  total request limit is the Gemini Developer API: 20 MB with all text.
- The smallest long edge at which a vendor downscales is 1,568 px (Claude
  before 4.7). Claude 4.7 and later allow 2,576 px but also cap the image at
  4,784 visual tokens: a 2048 × 2048 image (5,476 tokens) is downscaled, and
  a 2048 × 1536 image (4,070 tokens) is not.
- `gpt-5.6-sol` with `detail: high` fits 2048 × 2048 and 2,500 patches of
  32 px. ADK sends no `detail`, so the API uses `auto`.
- Gemini 2.5 tiles the image. A larger image costs more tiles; the vendor pages
  state no resize for it.
- An offline gate check can see each silent drop in code: the image must be in
  a user message, and the ADK part must carry a non-empty `data` and a
  `mime_type`. A check can count the `image_url` parts in the request that
  LiteLLM builds.
