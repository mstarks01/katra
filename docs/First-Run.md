# First run

This guide gets a real analysis running locally. Katra has no offline demo
mode: the local app calls the models you configure.

## 1. Install

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), Node 22.13 or newer
and Rust from [rustup](https://rustup.rs).

```sh
git clone https://github.com/mstarks01/katra.git
cd katra
uv sync
```

The app reads Mermaid diagrams with Mermaid's own parsers, which need
Node 22.13 or newer. The parsers run in a sandbox that runs only on x86_64
Linux; on another host, the app refuses each job with a diagram Source. At its
first start, the app installs the parsers' locked packages and builds the
reader from them, so that start needs a network connection. Where the
install fails, the app logs a warning that names the command to run.

The app reads diagram images with a small Rust program in `image_decoder/`.
At each start where Rust is installed, the app builds it with
`cargo rustc --release --locked`. Cargo builds only what changed, so this is
quick where the program is up to date. The first build installs the Rust
release that `image_decoder/rust-toolchain.toml` pins, so it needs rustup and a
network connection, and it can take some minutes. A distribution's `cargo`
package does not read that file, so its build fails; the app uses rustup's
cargo first where both are installed. The build also needs a C linker, `cc`.
Where the build fails and no program is built, the app starts with image upload
off. Where a program is built and a new build fails, the app runs the program it
has and logs why.

The app runs the rules of each framework with a second Rust program, the rule
engine in `rule_engine/` (ADR 0187). The app builds it in the same way at each
start, and it needs the same rustup and `cc`. Each analysis needs the rule
engine. Where it is not built, the app starts, and a page names the fault in
place of the analysis form. For the `/v1` service and the eval harness, build it
with `uv run python -m katra.build_rule_engine`.

At its start, the app checks what the diagram reader and the two Rust programs
need: rustup's cargo, `cc`, Node 22.13 or newer with npm, and a kernel that
accepts the limits of the sandbox. Each program has its own limits, so a
Landlock fault stops the diagram reader and leaves image upload on. Where one
or more is missing, the log gives one warning that names each missing item with
the command that fixes it. Where the
output of a first build or install shows a network fault, the warning names
that too. The Files page and the analysis form name each missing item of image
upload with the same text.

### WSL and Ubuntu

On Windows, run the app in WSL 2. WSL 1 has no kernel that accepts the
sandbox's seccomp filter. To change a distribution to WSL 2, run this command in
Windows:

```sh
wsl --set-version <distro> 2
```

In the Ubuntu distribution, install these items before the first start:

1. A C compiler and linker, which Rust uses to build its programs:
   `sudo apt install build-essential`.
2. Rust from [rustup](https://rustup.rs), not the `cargo` package of Ubuntu.
3. Node 22.13 or newer, from [nvm](https://github.com/nvm-sh/nvm)
   (`nvm install 22`) or from
   [NodeSource](https://github.com/nodesource/distributions). The `nodejs`
   package of an older Ubuntu release is older than Node 22.

The first start needs a network connection, because it downloads the Rust
release, the crates and the reader's packages.

Docker Desktop with the WSL 2 backend runs the [container](#run-the-app-in-a-container)
with nothing to set up: the image holds Node, the diagram reader and the two
Rust programs, so `docker compose up --build` needs no other install.

## 2. Select models and provide credentials

The service has two model tiers: `base` and `strong`. A first run selects both:

| Tier | Used for |
| --- | --- |
| `base` | Extracting the system model and repairing it once if validation fails. |
| `strong` | Framework analyzers, framework review, and one review retry if needed. |

The shipped [`config/model_tiers.toml`](../config/model_tiers.toml) deliberately
selects neither tier. Choose a vendor and model for both. A node can later get
a model of its own through an override, but a first run needs none. The
following pairs are the reference pairs declared in
`katra.conformance.REFERENCE_MODELS`:

<!-- every-vendor -->

| Vendor | `base` | `strong` | Credentials read by the code |
| --- | --- | --- | --- |
| Anthropic | `claude-sonnet-5` | `claude-opus-5-5` | `KATRA_ANTHROPIC_API_KEY_FILE` |
| Bedrock | `global.anthropic.claude-sonnet-4-6` | `global.anthropic.claude-opus-5-5` | `KATRA_BEDROCK_API_KEY_FILE`, `KATRA_BEDROCK_REGION` |
| Gemini | `gemini-3.5-flash-lite` | `gemini-3.8-flash` | `KATRA_GEMINI_API_KEY_FILE` |
| OpenAI | `gpt-4o-2024-08-06` | `gpt-5.6-sol` | `KATRA_OPENAI_API_KEY_FILE` |
| OpenRouter | `anthropic/claude-sonnet-5` | `anthropic/claude-opus-5.5` | `KATRA_OPENROUTER_API_KEY_FILE` |
| Vertex AI | `gemini-3.5-flash-lite` | `gemini-3.8-flash` | `KATRA_VERTEX_PROJECT`, `KATRA_VERTEX_LOCATION` |

<!-- /every-vendor -->

“Reference pair” means the repository's offline capability check knows these
model names. It does not mean CI has successfully called them or that they are
recommended for your cost and quality needs.

No run measured the extraction quality of `gemini-3.5-flash-lite` on the
Gemini or Vertex AI row. The repository holds one extraction run of it, through
OpenRouter, on one case. Google's model pages give `gemini-3.5-flash-lite`
minimal thinking by default and `gemini-3.8-flash` `medium` thinking by default
(see [Vertex AI](#vertex-ai)). So `gemini-3.8-flash` is the safer `base` model.
If you keep `gemini-3.5-flash-lite`, you can set the thinking level of the
`base` tier to `low` or `medium` on the Settings page.

### Use the Settings page

The Settings page of the local app sets the models and the keys in one save.
Start the app as [step 3](#3-start-the-local-app) states, and open
<http://localhost:8000/settings>. Until each tier has a vendor and a model,
each work page sends an administrator to **Models and vendors** on the
Settings page. A note at the top of that section gives the steps. A member
gets a page that says Katra is not ready and asks the member to ask an
administrator.

1. In **Models and vendors**, choose a vendor and type a model for each tier.
   The `base` model reads the diagram images, so its list holds only the
   models that read images, and the save refuses another model there.
2. In the card of each vendor below the tiers, type the key of the vendor.
   The page shows a card for each vendor that you choose.
3. Click **Check and save**.
4. Click **Test connection** in the card of each vendor, to check the saved
   key with the vendor. The test also asks the vendor for each model that a
   tier or an override selects, and names a model that the vendor does not
   serve.

The save that gives each tier its model starts the engine. The message of the
save says that Katra is ready, and links to the form of a new analysis.

The app checks the settings before it saves them. It saves each setting in the
job store, and each key as a ciphertext under the secret key. The first saved
key makes the secret key, `secret.key` in `~/.config/katra/`, with mode
`0600`: back the file up. The page never shows a key again. It says "Key
saved". The next analysis uses the new settings, with no restart. A save that
leaves no tier on a vendor deletes the key of that vendor. The confirmation of
the save names the key, and the save runs only after you confirm the
deletion. A vendor that needs an optional extra, such as Bedrock,
needs it before the save: see the section of the vendor below.
[Configuration](Configuration.md#the-secret-key) gives the rules of the secret
key.

### Set the models and the keys by hand

The rest of this section sets the same values without the page. Add one pair to
`config/model_tiers.toml`. For example:

```toml
[tiers.base]
vendor = "openai"
model = "gpt-4o-2024-08-06"

[tiers.strong]
vendor = "openai"
model = "gpt-5.6-sol"
```

Then export the credentials for the vendor or vendors you selected.

Each API key lives in a file, and a `_FILE` variable holds the file's path. An
environment variable passes to each child process, but a file can have mode
`0400`. The service refuses a key in `KATRA_{VENDOR}_API_KEY`, and a tier on
that vendor does not build. The service also refuses a key file that other
users can read ([File permissions](Configuration.md#file-permissions)). Write
the key to a file that only you can read:

```sh
(umask 077 && mkdir -p ~/.config/katra &&
  printf '%s' 'sk-ant-...' >~/.config/katra/anthropic_api_key)
```

### Anthropic

```sh
export KATRA_ANTHROPIC_API_KEY_FILE=~/.config/katra/anthropic_api_key
```

### Bedrock

Bedrock needs its client library, which is an optional extra:

```sh
uv sync --extra bedrock
```

Then choose a credential mode. Bedrock is the one vendor that offers two, so
`config/model_tiers.toml` has to say which one you use:

```toml
[credentials]
bedrock = "api_key"    # or "iam"
```

Under `api_key`, export the key file and the region:

```sh
export KATRA_BEDROCK_API_KEY_FILE=~/.config/katra/bedrock_api_key
export KATRA_BEDROCK_REGION=us-east-1
```

An AWS short-term Bedrock key lasts twelve hours and nothing here refreshes it,
so rotate the variable before it expires.

Under `iam`, export the region alone:

```sh
export KATRA_BEDROCK_REGION=us-east-1
```

Katra then passes no credential, and boto3's own chain resolves the
identity — an attached role, `AWS_PROFILE`, or SSO.

Both reference models carry a `global.` prefix. That names a cross-Region
inference profile, which is how AWS serves recent Claude generations: the plain
`anthropic.claude-sonnet-4-6` has an on-demand endpoint in eu-west-2 alone. A `global.` profile
routes to commercial Regions only. Pick `us.`, `eu.`, `au.` or `jp.` instead
when data residency binds you to one geography, and in GovCloud pick a profile
the model publishes there.

Under `iam`, the identity needs `bedrock:InvokeModel` on the inference profile
**and** on the underlying foundation model in every Region the profile routes
to. AWS states the second half outright: "When you specify an inference profile
in the `Resource` field in the first statement, you must also specify the
foundation model in each Region associated with it."

To check the identity and the region, press "Test connection" on the Amazon
Bedrock card of the Settings page. The test lists the foundation models of the
region and runs no model, so the identity also needs
`bedrock:ListFoundationModels`. For each selected model, the test reads the
inference profile (`bedrock:GetInferenceProfile`) of a scoped ID such as
`us.anthropic.…`, or the foundation model (`bedrock:GetFoundationModel`) of
another ID. Its words name the remedy of each failure.

### Gemini

```sh
export KATRA_GEMINI_API_KEY_FILE=~/.config/katra/gemini_api_key
```

This is the Gemini Developer API, with a key from Google AI Studio. It serves
the same models as Vertex AI. Select `gemini` when you hold a key and no Google
Cloud project. Select `vertex` when the platform supplies the identity.

### OpenAI

```sh
export KATRA_OPENAI_API_KEY_FILE=~/.config/katra/openai_api_key
```

### OpenRouter

```sh
export KATRA_OPENROUTER_API_KEY_FILE=~/.config/katra/openrouter_api_key
```

OpenRouter is an aggregator: one endpoint in front of many providers' models.
Its model identifier carries the provider, so a model name has a slash in it —
`anthropic/claude-opus-4.7`. Write the whole slug as the model, and the code
builds the route `openrouter/anthropic/claude-opus-4.7`.

OpenRouter may serve one slug from more than one upstream provider. Two runs of
one configuration can therefore reach different backends. Measured on
2026-09-11: `anthropic/claude-opus-4.7` is fronted by 8 endpoints across 5
providers, and one Llama slug by 12 endpoints whose numeric formats differ.
Nothing stops you running an analysis that way. A **Baseline** is named after
the route and the one upstream the record says served it, because a Baseline's
value is that its runs are comparable. A sweep whose nodes were served from two
upstreams, or whose record names none, is refused. Pin the upstream before a
sweep you mean to publish, in the `[upstreams]` table of the tiers file or
through `KATRA_MODEL_UPSTREAMS_OPENROUTER`:

```toml
[upstreams]
openrouter = ["openai"]
```

Pin `openai/flex` for the same weights at half the price and slower responses.
The pin is part of a Baseline's identity, beside the upstream the record says
served the tier: both endpoints report the same organisation, so the served
name alone would publish two configurations as one.
A request pinned there reads the flex row in `config/resilience.toml`: a
thirty-minute request timeout and a thirty-minute job deadline, in place of the
five and fifteen every other request and job reads.

OpenRouter states what it charged for each call, and what that figure covers
depends on how your account reaches the upstream provider. So declare the
arrangement in `config/model_tiers.toml`:

```toml
[charges]
openrouter = "direct"    # or "own_upstream_key"
```

Use `direct` when you pay OpenRouter for the call — a key issued by OpenRouter,
spending OpenRouter credit. Each node's record then carries the charge beside
its token counts. Use `own_upstream_key` when OpenRouter routes the call under a
provider key of your own: it then charges a routing fee and the provider charges
you for the tokens, so the figure it reports is a fraction of the cost and
nothing records it. `KATRA_MODEL_CHARGES_OPENROUTER` sets the same value from
the environment.

If you declare the wrong one, the first call says so and the run stops: every
OpenRouter response states which arrangement served it, and a figure recorded
under the wrong one is either a twentieth of a cost or a cost thrown away.

An OpenRouter response repeats the slug you asked for rather than naming the
build that answered, so your report's served model tells you nothing the
requested model did not. It does name the **organisation** that answered —
`DeepInfra`, `Claude Platform on AWS` — and each node run records that under
`served_upstream`. It is evidence and not identity: no fingerprint binds it,
because the vocabulary is OpenRouter's and a rename there would move every
blessed hash for nothing. A sweep's tier summary reports every upstream that
answered, which is how you see a spread that the served model hides.

Every other vendor here either names the build or carries no build to name, and
none names an upstream: a direct route's upstream is the vendor itself. See
[Configuration](Configuration.md#models-and-vendors) for what that costs a
blessed fingerprint.

### Vertex AI

```sh
gcloud auth application-default login
gcloud services enable aiplatform.googleapis.com --project your-gcp-project

export KATRA_VERTEX_PROJECT=your-gcp-project
export KATRA_VERTEX_LOCATION=global
```

Set `global`. Google's model pages for `gemini-3.8-flash` and
`gemini-3.5-flash-lite` list three locations for pay-as-you-go use: `global`,
and the `us` and `eu` multi-region endpoints. They list no single region, so a
region such as `us-central1` builds a valid host and then fails on the model
of each request. Google's locations page states that the `us` and `eu`
endpoints keep ML processing in that jurisdiction, and that no endpoint
guarantees data residency. The location field of the Settings page suggests
the three locations (`katra.vendors.VERTEX_LOCATIONS`). The field takes any
other location that the shape check passes, but a single region fails on the
model. Check the model page of each model you select before you set a
different location:

- <https://docs.cloud.google.com/vertex-ai/generative-ai/docs/learn/locations>
- <https://docs.cloud.google.com/vertex-ai/generative-ai/docs/models/gemini/3-8-flash>
- <https://docs.cloud.google.com/vertex-ai/generative-ai/docs/models/gemini/3-5-flash-lite>

The Vertex identity needs `roles/aiplatform.user`. Katra passes no
credential to Vertex: it passes the project and the location, and Google's own
Application Default Credentials chain resolves the identity. The `gcloud`
command above writes the file that chain finds on a workstation. On a server,
use a service account; see
[Vertex AI with a service account](Configuration.md#vertex-ai-with-a-service-account).

To check the login, the project and the location, press "Test connection" on the
Vertex AI card of the Settings page. The test lists the models of the project
and runs no model. For each selected Gemini model, it counts the tokens of one
word at the saved location, so a model that Vertex AI does not serve there gets
its own result. The count needs `aiplatform.endpoints.predict`, which
`roles/aiplatform.user` holds. A Claude model on Vertex AI gets no model
check, because Google's Claude token count names no model in its URL. Its
words name the remedy of each failure.

The tiers may use different vendors. In that case, set credentials for each
vendor that a tier or an override selects. You may also select models through
the matching `KATRA_MODEL_BASE_{VENDOR,MODEL}` and
`KATRA_MODEL_STRONG_{VENDOR,MODEL}` environment variables, and a credential
mode through `KATRA_MODEL_CREDENTIALS_{VENDOR}` and a charge arrangement
through `KATRA_MODEL_CHARGES_{VENDOR}`. See
[Configuration](Configuration.md#model-overrides-deploy-time-no-image-rebuild)
for the exact override rules.

### Check the selection

This command uses the pinned LiteLLM model map locally. It makes no network
request and needs no credentials:

```sh
uv run python -m katra.conformance
```

It reports whether the known provider mapping accepts the exposed sampling
settings, supports native schema-constrained output, and has enough output
capacity. `unknown` means the pinned map has no answer for that model; it does
not mean supported or unsupported.

After setting credentials, run the end-to-end smoke check:

```sh
uv run python -m katra.smoke
```

This is the first command in the guide that proves the selected providers
actually answer. It runs the included small system through the real graph and
therefore incurs model charges.

## 3. Start the local app

```sh
uv run python webapp/main.py
```

Open <http://localhost:8000>.

A start with no administrator serves only the setup page. The app writes a
link of the form `http://localhost:8000/setup#code=…` to its log, or uses the
code that `KATRA_SETUP_CODE` holds. The code works for 24 hours; see
[The Setup Code](Configuration.md#the-setup-code). Open the link, give your name and make a
passkey. Then add a second passkey on another device, or skip it. After that
you log in with a passkey, and each page has a "Log out" control. Open the app
at `localhost`, not at `127.0.0.1`: a passkey belongs to the host `localhost`.

The app is a local demonstration, not a production service. By default it
binds to `127.0.0.1:8000`, and its Public Origin is `http://localhost:8000`.
Set the final origin before the setup, because a passkey belongs to the host
of the origin; see [Network settings](Configuration.md#network-settings). It allows
one active run for each account, and keeps at most 20 recent runs for each
account. With no store setting, it keeps them in
SQLite in `~/.local/share/katra`, so a restart keeps them. You run no
command to set this up. [The web app guide](Web-App.md#where-the-runs-are-kept)
states the defaults and how to keep nothing on disk.
When the app must remove a run, it removes the oldest run that does not wait
for your answers.

Until each tier has a model, the app sends you to the
[Settings page](#use-the-settings-page). If a setting does not load, the app
shows a diagnostic page instead of the analysis form. The page says what
failed and links to the place on the Settings page that repairs it.

### Run the app in a container

The [`Dockerfile`](../Dockerfile) builds an image of the app, with Python, the
web app's locked dependencies, Node and the diagram reader as one bundle.
No registry holds the image, so build it from the clone. The
[`compose.yaml`](../compose.yaml) of the clone builds the image `katra-web`
and starts it:

```sh
docker compose up --build
```

These two commands do the same without Compose:

```sh
docker build -t katra-web .
docker run -p 127.0.0.1:8000:8000 \
  -v katra-data:/home/katra/.local/share/katra \
  -v katra-config:/home/katra/.config/katra \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp --memory 2g --memory-swap 2g --pids-limit 1024 \
  katra-web
```

Open <http://localhost:8000>. Each way publishes the port on the
loopback address of the host only, so only your computer reaches the setup
page. Do not publish the port on each address of the host
(`-p 8000:8000`): a program on the network can then send `Host: localhost`
and reach the setup page over plain `http` (ADR 0141). The app cannot see how
the host publishes the port, so each start of the image logs a warning:
publish the port on `127.0.0.1` only, or set an `https` origin.

The image listens on `0.0.0.0` in the container and keeps the default Public
Origin, `http://localhost:8000`. It runs as the user `katra`, with the user ID
10001, and not as root. The setup is the setup of the local app above: the
container log holds the link of the form
`http://localhost:8000/setup#code=…`. Each log line is a JSON object. Find
the line with this command:

```sh
docker compose logs katra 2>&1 | grep 'setup#code='
```

For a container that `docker run` started, use this command:

```sh
docker logs <container> 2>&1 | grep 'setup#code='
```

The `message` field of that line holds the link.

The two volumes keep the state of the app when you replace the container.
`compose.yaml` and the `docker run` command use the same two volumes:

- `/home/katra/.local/share/katra` holds the SQLite job store, with the runs,
  the accounts and the saved settings;
- `/home/katra/.config/katra` is the settings directory, which holds the
  generated `secret.key`.

Without the second volume, a new container loses `secret.key`, and each saved
vendor key waits for a reset on the Settings page. In place of that volume,
you can give your own key in a file. Make a file of 32 random bytes that the
user ID 10001 owns, with mode `0400`, and mount it:

```sh
head -c 32 /dev/urandom > katra.key
sudo chown 10001:10001 katra.key && sudo chmod 0400 katra.key
docker run -p 127.0.0.1:8000:8000 \
  -v katra-data:/home/katra/.local/share/katra \
  -v "$PWD/katra.key:/run/secrets/katra.key:ro" \
  -e KATRA_SECRET_KEY_FILE=/run/secrets/katra.key \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp --memory 2g --memory-swap 2g --pids-limit 1024 \
  katra-web
```

The container runs with these run-time settings. `compose.yaml` and each
`docker run` command above give the same settings:

| Setting | `docker run` flag | Why |
| --- | --- | --- |
| A read-only root file system | `--read-only` | The app writes only to the two volumes and to `/tmp`, so a fault in the app cannot change the code of the image. |
| No Linux capability | `--cap-drop ALL` | The app needs no capability: it listens on port 8000, above 1024. |
| No gain of privileges | `--security-opt no-new-privileges:true` | A setuid binary does not give a process more privileges. |
| A tmpfs for temporary files | `--tmpfs /tmp` | Python's temporary files and the temporary files of SQLite go to `/tmp`, in memory. |
| A memory limit of 2 GiB, with no swap | `--memory 2g --memory-swap 2g` | When the container goes above the limit, the kernel stops a process in it. So the container cannot take the memory of the host. |
| A limit of 1024 tasks | `--pids-limit 1024` | A process cannot start more processes and threads than this. |

The app writes to these places at run time, and to no other place:

- the data directory, `/home/katra/.local/share/katra`: the SQLite job store,
  its `-wal` and `-shm` files, and the `objects` folder of the `filesystem`
  object store;
- the settings directory, `/home/katra/.config/katra`: `secret.key`;
- `/tmp`: the temporary files of Python and of SQLite, and the job store of
  the `memory` store.

The diagram reader writes no file, and the image sets
`PYTHONDONTWRITEBYTECODE=1`, so Python writes no bytecode cache. If
`XDG_DATA_HOME`, `XDG_CONFIG_HOME`, `KATRA_SETTINGS_DIR`, `KATRA_DATABASE_URL`
or `KATRA_OBJECT_ROOT` puts a file of the app at a different path, mount a
volume at that path.

The diagram reader runs in a sandbox (ADR 0165). Node's permission model lets
it read only `/app/diagram_reader/dist`, and a seccomp filter refuses each
socket, each new process, each call that acts on the app and each call that
writes, makes, changes or deletes a file or a folder. The app is not
dumpable, so no process of its user reads its environment. The sandbox needs
the `seccomp` system call, which the default seccomp profile of Docker and
`RuntimeDefault` of Kubernetes allow. The Kubernetes pod below sets
`RuntimeDefault`. Do not give the container a seccomp profile that refuses the
call: the app then refuses each job with a diagram Source.

The rule engine runs under a stricter filter, which refuses each open of a file.
It is a static program with no environment (ADR 0187).

Where the kernel of the host has Landlock, the reader also runs under a
Landlock rule set. Then the kernel lets the reader read only its bundle, Node
and the system files of `/usr`, `/lib`, `/lib64`, `/etc/ld.so.cache` and
`/etc/ssl`. The kernel also refuses each other read from native code that the
permission model does not see. Where the kernel has no Landlock, the reader
runs under the two other limits. The start log and the Diagram reader section
of the Settings page name the limits in force. The default seccomp profile of
Docker and `RuntimeDefault` allow the Landlock calls.

The image job of CI checks that the peak memory and the peak task count of
the app and of its run-time checks stay at or below half of each limit. At
the memory limit, the kernel stops one process of the container. If it stops
a Node process, that diagram read fails. If it stops the app, the container
stops with exit code 137. If this occurs, give the container more memory.

On Kubernetes, give the container the equal settings. Use a persistent volume
for each of the two state directories, and an `emptyDir` in memory for `/tmp`.
Mount each persistent volume on the directory above the state directory. The
kubelet gives the root of a volume with `fsGroup` the group write permission,
and the app refuses a settings directory or an object root that the group can
write. On the directory above, the app makes each state directory itself, with
mode `0700`. `fsGroupChangePolicy: OnRootMismatch` stops the kubelet from a
change to the modes of the files in the volume at each start:

```yaml
spec:
  securityContext:
    runAsNonRoot: true
    runAsUser: 10001
    runAsGroup: 10001
    fsGroup: 10001
    fsGroupChangePolicy: OnRootMismatch
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: katra
      image: katra-web
      securityContext:
        readOnlyRootFilesystem: true
        allowPrivilegeEscalation: false
        capabilities:
          drop: ["ALL"]
      resources:
        limits:
          memory: 2Gi
      volumeMounts:
        - name: katra-data
          mountPath: /home/katra/.local/share
        - name: katra-config
          mountPath: /home/katra/.config
        - name: tmp
          mountPath: /tmp
  volumes:
    - name: katra-data
      persistentVolumeClaim:
        claimName: katra-data
    - name: katra-config
      persistentVolumeClaim:
        claimName: katra-config
    - name: tmp
      emptyDir:
        medium: Memory
```

Kubernetes has no task limit for one container. The kubelet setting
`podPidsLimit` sets the limit for each pod: set it to 1024.

This command measures the memory and the CPU time of concurrent analyses in
one process. It sets `KATRA_OFFLINE` and calls no provider:

```sh
uv run python -m evals.bench.load --jobs 3 --delay 1
```

Each job analyses the text of a corpus case. Each model call waits 1 s, then
replays recorded model output of real size. The measurement covers STRIDE
only. It runs no diagram, so no Node process. It also runs no pages of the web
app, no SQL store and no retries. On 2026-12-23, on a host with 8 CPUs, the
command gave these figures:

| Jobs | Memory after build | Peak memory | CPU time | Each report |
|---|---|---|---|---|
| 1 | 270 MiB | 271 MiB | 0.10 s | 15 findings, 82 KiB |
| 3 | 271 MiB | 276 MiB | 0.25 s | 14 to 15 findings, 72 to 82 KiB |

The memory after build is the memory of the process after the imports and
the build of the graph, before the first job. So each job added 1 to 2 MiB
and about 0.1 s of CPU time. The figures are for the process of the command.
That process also loads the test stand-ins, so its memory is not the memory
of the app process in the container. These figures are a measurement on one
host, not a limit that the app keeps.

Back the key file up. [The secret key](Configuration.md#the-secret-key) gives
its rules. Give each other start setting with `-e` or `--env-file`, for
example a [network setting](Configuration.md#network-settings) or a job store
on PostgreSQL. With Compose, give it under `environment` or `env_file` of
the service, in an override file of Compose beside `compose.yaml`.

The default image holds the `web` dependency group and no extra. It works
with the Anthropic, OpenAI, Gemini, Vertex AI and OpenRouter vendors, a job
store in SQLite, a job store in PostgreSQL with a password, and the
`filesystem` object store. For each feature in this table, give its extra to the
build in `KATRA_EXTRAS`. Separate the extras by spaces:

| Feature | Extra |
| --- | --- |
| The Bedrock vendor | `bedrock` |
| The S3 object store | `aws` |
| The GCS object store | `gcs` |
| The RDS IAM token of a PostgreSQL job store | `aws` |
| The Cloud SQL IAM token of a PostgreSQL job store | `gcp`, which `gcs` includes |

```sh
docker compose build --build-arg KATRA_EXTRAS="bedrock gcs"
```

Without Compose, use this command:

```sh
docker build --build-arg KATRA_EXTRAS="bedrock gcs" -t katra-web .
```

The build stops on a name that is not an extra. When the Settings page or the
log says `install katra[<extra>]`, build the image again with that extra.
Then start a new container from the new image, with the same volumes, so that
it keeps the runs, the accounts and the settings.

The build deletes some package files that the app does not load, such as
litellm's Rust library, the web UI files of litellm's proxy server and of
ADK, and the botocore models of the AWS services that katra does not call.
`[tool.katra.image-cuts]` in
[`pyproject.toml`](../pyproject.toml) lists each path with its reason
([ADR 0161](adr/0161-the-image-deletes-the-package-files-that-the-app-does-not-load.md)).
The RECORD file of each such package still lists the deleted files, so a tool
that checks a package against its RECORD file, and some image scanners, can
report them as missing.

The lockfile excludes six packages that litellm, tokenizers, openai and
google-adk require, directly or through another package, and that katra does
not use. `exclude-dependencies` in `pyproject.toml` lists them. So `pip check`
reports `huggingface-hub`, `tqdm`, `graphviz` and `watchdog` as not installed,
and the `web`, `api_server` and `conformance` commands of `adk` do not run.

`docker stop` sends `SIGTERM`, and the app stops. A job that runs at that time
does not continue: the next start fails it with a message, and keeps each
queued job.

## 4. Run the included example

1. Enter an analysis name and click **Load example**. This loads
   [`examples/orders.md`](../examples/orders.md).
2. Select at least one framework.
3. For ASVS, select level 1, 2, or 3.
4. Click **Prepare analysis**.

The form asks for an analysis name before it submits. The selected frameworks
affect both the answer and the cost. STRIDE runs one lane analyzer for each
category. ASVS runs one for each chapter. Each framework also runs its own reviewer, and a malformed review may cause
one additional review call. Extraction is shared
when both frameworks are selected.

Start with these parts of the result:

- **Summary and findings:** each framework's block starts with the count of
  confirmed findings by severity, the count of conditional findings and the
  count of dismissed findings. Each finding is one row; click it to open it.
- **Shared actions:** where confirmed findings rest on one missing control, a
  line names the one action that addresses them all. A conditional finding
  lists the facts it needs; click one to go to its question.
- **System model:** under **About the analysis**, use the diagram and the
  table to verify that the external entities, processes, data stores, data
  flows and trust boundaries match the source. Every later result depends on this extraction.
- **Grounds:** open **Evidence and justification** on a finding, and check
  whether each finding rests on relevant source text or a real fact derived
  from the model. A ground that quotes one of your answers,
  or rests on an attribute you answered, says "your answer; the service did
  not check it": it is your statement, not evidence from the description.
- **Verdict:** `confirmed`, `needs-info`, or `rejected`. For ASVS, `confirmed`
  means a requirement applies and the input does not show it satisfied; it is
  not a failed compliance test. A `needs-info` finding is conditional: it is
  neither confirmed nor cleared. It lists each fact it waits on and why
  that fact is still open: nobody knew, you answered only part of it, you
  skipped it before the analysis, you answered it and the analysis still did
  not find it settled, or nobody was asked. An "I don't know" never reads as a
  missing control.
- **Marks:** look for repaired quotes, dropped claims, unresolved evidence, or
  unresolved references. These show where one proposal was degraded or removed
  without discarding the entire analysis.
- **Provenance:** under **About the analysis**, open **Pipeline** to see which model route was requested, which model identifier
  the provider returned, and which execution fingerprint each call produced.
  These values support auditing; they do not establish that a finding is right.

To analyze a recorded conversation, click the **+** button in the
bottom-left corner of the description field and choose the transcript as a plain UTF-8 text file. The page
refuses a file that is larger
than one analysis can carry, is not UTF-8, or holds control characters. The
service reads the transcript as a conversation, beside the description where
you type one. **Remove** takes the transcript off the form.

To add a diagram, click the same **+** button and choose a Mermaid file that
ends in `.mmd` or `.mermaid`, such as a `flowchart`. The service reads it as a
diagram of the system: a node can be a component and an arrow a data flow. A
subgraph is a trust zone only where its label says so. A node's shape states
its type only where a comment in the diagram states the shape convention, as
the line `%% Shapes: ...` in a diagram from **Download as Mermaid** does. The
page holds one transcript and one diagram, and **Remove** takes each one off
the form.

The service reads a `flowchart`, `graph` or `architecture-beta` diagram with
Mermaid's own parsers. Extraction then models every node as an element and
every edge as a flow, and the model decides what each one is. An element
takes its node's label as its name, or the part of the label before a colon
or a bracket, such as `Orders DB` for `Orders DB (PostgreSQL)`. A diagram that
Mermaid cannot read, such as one with a syntax error, is read as text.

Then replace the example with your own description. State security controls
that are actually known. When the input does not state an attribute, extraction
uses `unknown`; code turns a claim resting on such an attribute into
`needs-info` rather than treating the control as missing.

A protection that you state on each analysis, such as a WAF at the edge or
SSO on an API, can be a **Control** instead. Open **Controls** in the
sidebar, click **Create a Control**, and say what it protects, the protections it states,
and the framework units it covers. The form
names your ticked Controls under "Controls", and each one starts ticked.
**Choose Controls** opens the list. A
Control that states no fact and covers none of the frameworks you choose, at
the framework version the service carries, changes nothing, so the list shows
it unticked and says why. At
the questions, the page shows what each Control matched in your description,
and you confirm the match there. With the questions off, the service applies
each Control's default match and continues at once. When it cannot apply them,
the page shows the refusal at the questions. That pause asks no question: untick
or resolve a Control there, then choose **Start the analysis**.
The report lists each Control with the facts it wrote and what became of each
row. See [The Controls page](Web-App.md#the-controls-page).

### Answer the questions the analysis asks

The app can ask you questions before the analysis, and after the report.

- **Before the analysis.** Leave **Ask me questions to make the report
  better.** ticked, as the form starts. The app reads your description, builds the system model and checks it. Then
  it stops, before the threat analysis starts, and says so. It asks each open
  fact once, with a row for each element of your system it applies to: a value
  the description leaves unknown, a trust boundary the app had to guess, or a fixed
  question such as "Who can reach its interface, and from where?". A question
  that asks whether something holds takes yes, no or "I don't know". A
  question with several parts, such as "What limits bound the requests…?", is
  a table: one column for each part, one row for each element of your system, and
  a first row that sets a whole column at once. Each cell takes yes, no, not
  applicable or "I don't know". The most
  likely needed questions come first and are open; the rest are one click
  away. Open the question-mark help beside a prompt to see why it is asked. Where your
  install builds an assertion catalog (the default), it also
  asks which element each group of people or accounts is, such as "shopper
  accounts", so that facts about the group reach the model. Rows you leave
  blank stay open.

  The page lists the recommended questions at once, the most useful first.
  The help beside each prompt explains what its answers may change. Where one question asks about several
  elements of your system, the page asks it once and lists the elements under
  it, each unticked. Tick each element that the answer covers, and the answer
  is saved for each element you tick. An element you leave unticked keeps its
  own answer, or none, and you can answer it on its own. Untick an element to
  take back the shared answer from it. A line beside the answer names the
  elements it covers, and **Undo** puts back the answer and the elements as
  they were before your last change to it. A matching question does not prove
  that one control covers every element, so the page ticks none for you.
  **Cover every element** ticks each element that has no answer of its own,
  and leaves an element with its own answer unticked. When you choose an
  answer and tick no element, the line tells you to tick the elements it
  covers. The service keeps which elements the answer covers. After a reload,
  a covered element shows under **Your answers**, marked "(shared answer)";
  change it there to give that element its own answer. The help
  also quotes the words of your description that the element was read
  from. A line at the top says how many questions the list holds, how many
  choices they take, and how many more questions wait on an answer in the
  list, because your answers can add questions as well as remove them. The
  page says when they do. The first groups of the list open, up to three
  choices; the other groups stay closed and show how many questions each
  holds. A group you close stays closed. Each answer is saved as you give
  it: a chosen option at once, typed text a moment after you stop. The line
  near the question guidance says **Not saved** when a save fails, and **Save
  now** sends again what a lost connection left unsaved. If you leave the page
  before an answer is saved, the browser asks you to confirm. The app runs
  no model, and shows the list again with your answers in. A new question
  that ranks above the one you are typing in shows when you leave that
  answer, so the answer does not move while you type. An answered
  question stays where it was, compact, and **Change** opens it again. A
  question you leave blank stays in the list. **Skip for now** beside a
  question sets it aside, and **Skip the questions left blank** sets aside
  every blank one. **Answer “no” to every question about the application
  left blank** answers "no" to each question under **About the application**
  that has no answer, as that question's own answer, and each one stays in
  its place for you to change. A "no" removes from the analysis the checks
  that need that part of the application, so leave a question blank, or
  choose "I don't know", where you are not sure. A skip also sets aside a question with parts that you
  answered only in part, and keeps the parts you gave. The questions set
  aside move to **Skipped for now**, where **Answer it** opens one again. A
  skipped question is not an answer, and the analysis treats its fact as
  open. Where another tab saved a different answer to a question you
  changed, the page shows both and asks which to keep; nothing is written
  over in silence. A "no" to a capability whose part you answered "yes" is
  refused, because the part cannot be present without it. The page then
  offers to answer the part "no" too, in one save. A "yes" to a part under a
  "no" is offered the other way.
  **Your answers** lists every answer you saved, and **Change** opens
  one again. If an answer was a guess, change it to "I don't know": the fact
  is open again, and the questions that rested on it come back. To take an
  answer back, choose "(leave unanswered)": the analysis then reads no answer
  there. An answer that an earlier analysis read stays, and the page says so:
  "I don't know" replaces it. A question with parts comes back while a part has no answer, with
  the parts you answered filled in. Click **Start the analysis** at any time.
  A save never starts the analysis. When no question is left, the page says
  so, and you can still change an answer. Only **Start the analysis** starts
  it. The analysis then starts from what was already read, so nothing is read
  again, and it reads your answers.
- **After the report: one optional follow-up.** Only an analysis with **Ask me
  questions to make the report better.** ticked offers it. A report of an
  analysis with the box unticked has no **Questions** tab. The report is
  complete without the follow-up. Where the report asks something, a line
  under the findings offers **Add information**, and the **Questions** tab
  shows how many questions it asks. The questions use the same list as the
  questions before the analysis: a group for each kind of question, an index
  of the groups on the left, typed answers, and one shared answer for the
  elements you tick where a question asks about several elements. Each question says
  what became of it before the analysis: new from this analysis, left blank,
  skipped, answered in part, or answered "I don't know". **Used by** names the
  findings that use it; click an ID to open that finding. The help under **?**
  says what the answer informs and that a finding can need other facts too.
  Where your install builds an assertion catalog, the list also asks which
  element of your system each user, team or account is, under **Match each
  user, team or account to an element of your system**. Where an element of
  your system has the same name, the question lists that element first, marked "(same name)", and
  shows an arrow button; nothing is chosen until you click it. **Answers this
  report read** lists your earlier answers; **Change** gives a new one. A
  known answer cannot change back to "I don't know" there, and a known part of
  a question with parts cannot either.

  For a control such as authentication or encryption, first choose "There is
  none", "I don't know" or "A mechanism". For a mechanism, the text box
  suggests common ones as you type. Choose "I don't know" where nobody knows:
  the fact stays open. Under the list, a line counts the findings whose
  questions your answers cover. **Save draft** keeps your answers and runs
  nothing; a reload shows them again. **Update report** starts the report's one
  follow-up: the analysis runs once more with your answers, and the app shows
  its progress and then its report. That report is final and asks no more
  questions. The earlier report stays available. On a final report, the
  **Questions** tab shows the answers it read. If one was wrong or a guess,
  click **Change**, give the new answer or choose "I don't know", and click
  **Save corrections**. The report marks each finding that rests on a
  corrected answer. The analysis does not run again, and the verdicts do not
  change. This works on every install, with or without an assertion catalog.

**Check what the app read.** Above the questions, **What your description
says** is open and lists each element of your system with the facts read
about it and the words they came from. A value marked "inferred" is one your
description did not state. Where a fact is wrong or an element is missing,
write what is true under **Is an element of your system missing, or described
wrongly?**, after the questions, and the app reads your description again
with it.

Where your description names a protocol that is secure by its own definition, such as SFTP's encryption or WireGuard's peer authentication, the app records that property and does not ask about it. An answer settles its fact, even where your description said otherwise. A run
that waits for your answers is kept in the app's job store, like every other
run, and the app never removes it to make room. A run that you answered or
amended waits no more when the run that continues it pauses or has a report,
because the app takes no more answers for it. When every run the app holds
waits for answers, the app refuses a new run until you answer or continue
one. With the `memory` store, a restart of the app loses it.

**Reuse the answers of an earlier analysis.** With questions on, choose an
earlier analysis under **Reuse answers from**, then click **Prepare
analysis**. The new analysis takes each earlier answer that one of its own
questions still asks. A line above the list counts the earlier answers it
kept, those it did not keep, and those that wait for you to choose an element.
The new analysis does not take the facts that the Controls of the earlier
analysis stated. Tick those Controls again, or answer the questions.
**Your answers** marks each kept one "(from the earlier analysis)"; change it
there to make it this analysis's own answer. An answer about an element of your
system carries where the new description gives that element the same name. Where the new system model
does not have the element, the page lists its answers under the element's earlier
ID. If the element now has another name, choose it from the list beside them and
click **Keep these answers**. The answers then belong to that element, and so do
the answers about its connections. **Undo** takes the choice back. The app
never matches an element by a similar name. The page lists each other answer it
does not keep, because this system model states the fact or does not ask it.
The list under **Reuse answers from** shows each analysis that the app holds.
With the `memory` store, a restart clears it.

## Next steps

- Use the [Integration guide](Integration-Guide.md) to embed the in-process
  `Engine`, write effective sources, and handle completed, rejected, and failed
  outcomes.
- Use the [HTTP API](HTTP-API.md) when you need bearer authentication,
  asynchronous jobs, and a front end separated from the engine process.
- Use the [Report schema](Report-Schema.md) when building a report consumer.
- Use [Configuration](Configuration.md) for model constraints, sampling,
  resilience, certification policy, and input limits.
