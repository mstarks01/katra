# The web app

A local workspace for the analysis engine, which each account uses with its
own login. Start with one system description, select the installed
frameworks, answer grouped questions, and
review the associated reports. See [First-Run](First-Run.md) for model setup.

```sh
uv run python webapp/main.py
```

Then <http://localhost:8000>.

A start with no administrator serves only the setup page. The app writes a
link of the form `http://localhost:8000/setup#code=…` to its log, or uses the
code that `KATRA_SETUP_CODE` holds. The code works for 24 hours; see
[The Setup Code](Configuration.md#the-setup-code). Open the link, give your name and make a
passkey. Then add a second passkey on another device, or skip it. The setup
then asks which source logs other people in: passkeys, with an Invitation for
each person, or an OIDC provider, which the
[Sign-in page](#the-sign-in-page) adds. After that you log
in with a passkey, and each page has a "Log out" control. Open the app at
`localhost`, not at `127.0.0.1`: a passkey belongs to the host `localhost`.

It **embeds the service in process**: its jobs live in a service job store, and
the module that admits, stores and starts a job for the [`/v1` API](HTTP-API.md)
does the same for this app. With no store setting, the store is SQLite in the
app's data directory; see [Where the runs are kept](#where-the-runs-are-kept). It does not call `/v1` over HTTP,
so it needs no bearer token and no OIDC provider. It runs real models against
whatever you type, and every analysis costs whatever your vendor charges.

## Running it from a clone only

The app lives in a top-level `webapp/` directory and **never ships in the wheel**.
There is no `pip install` that gets you this app, no console script, and no
`[web]` extra — deliberately. `webapp/main.py` is a standalone driver script
outside `src/katra`, the same as `examples/`, so no packaging
mechanism names it; that's independent of what the wheel bundles for the
*engine* itself (skills, prompts, config all ship with it — see
[Configuration](Configuration.md#config-paths-override-where-files-are-read-from)).
Run the workspace from the repository checkout; the engine remains separately
installable without frontend dependencies.

Its server, `uvicorn`, is in a `web` dependency group that `uv sync` installs by
default. Dependency groups never enter the built distribution, so if you embed
the engine you inherit none of this — your dependency surface stays `fastapi`,
`google-adk`, `litellm`, `pydantic` and `pyjwt[crypto]`.

## Logs

The app writes each log line to stderr as one JSON object, with the fields
that [the HTTP API guide](HTTP-API.md#logs) lists. It also writes each Python
warning as a log line.

## Browser tests

`tests/test_browser.py` serves the app and drives its pages in headless
Chromium. It needs the `browser` dependency group, which `uv sync` does not
install by default, and a Chromium build:

```bash
uv sync --group browser
uv run playwright install --with-deps chromium
uv run --group browser pytest tests/test_browser.py
```

Without them the browser tests skip. CI sets `REQUIRE_BROWSER=1`, so there a
missing browser fails the suite instead.

Each test of a browser module that reaches the path `/settings` carries the
`settings_page` marker, and a lint keeps the marker on exactly those tests. The
browser modules are `tests/test_browser.py` and each test module that imports
from it. Before you
push a change to the Settings page, run the marked tests:

```bash
REQUIRE_BROWSER=1 uv run --group browser pytest tests -m settings_page
```

`--with-deps` installs Chromium's system libraries and needs root. On a server
where you have none, download the libraries it reports missing and point
Chromium at them:

```bash
ldd ~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell | grep "not found"
apt-get download <each package>        # no root needed
dpkg -x <package>.deb ~/.local/lib/chromium-deps
LD_LIBRARY_PATH=~/.local/lib/chromium-deps/usr/lib/x86_64-linux-gnu uv run --group browser pytest tests/test_browser.py
```

## What you select

The form shows the name and the description on the left. A settings column on
the right holds the frameworks, the "Ask me questions" box, the Controls,
"Reuse answers from" and **Prepare analysis**. On a narrow screen, the column
goes under the description. The "?" beside "What are you building?" shows
what to describe.

**The frameworks to run**, in the "Frameworks" menu: one checkbox per framework
this install carries, with the options of each framework on its row. The menu
button names the ticked frameworks with their options, such as "STRIDE, ASVS
level 1". Escape, or a click outside the menu, closes it. The
carried set comes from [`config/frameworks.toml`](../config/frameworks.toml).
Every box starts unticked, so tick each framework you want **Prepare analysis**
to run.
The app refuses a submission with no box ticked. Each framework you tick costs
its own nodes, so tick only what you need.

A framework that needs a job option gets a control beside its checkbox. ASVS
needs a level, because ASVS 5.0 tells your organization to choose one and no
description implies it. So the ASVS row carries a level select, and STRIDE, which
needs no options, carries none.

One submission gives you one report. Each framework you selected writes its own
block in it, and every block reads the same extracted model. So STRIDE threats
and ASVS requirement rulings arrive together, against one system, from one run.

The server decides what runs, not the page. A submission naming a framework this
install does not carry is refused, a framework named twice is refused, and the
block order is the config file's order rather than the page's. The rule is the
one the HTTP route and the engine read, so the three entry points agree. A submission that
leaves out an option its framework needs is refused before any model runs, with a
message naming the field.

The app reads each field of a submission by the rule `POST /v1/jobs` reads it
with, and refuses a body that `POST /v1/jobs` refuses. The refusal names the
field and the rule, such as a blank description or a label with a line break,
and never repeats the value. Each JSON route of the app refuses a field that
it does not read, as each `/v1` route does.

A paused run keeps the frameworks it selected. When the settings no longer
carry one of them, a continue of that run is refused with a message that names
the framework. You can still save answers on it, and the run continues when the
settings carry the framework again.

## What it shows you

**No model on the form.** The form shows no model, no credential status and no
sampling parameter. The models are the pair you selected in step 2 of
[First-Run](First-Run.md), since nothing is selected by default. The form
appears only after the credential check passes. The report carries the
**served** model build that answered each node.

**No input to an analysis can influence which model runs** — not a
form field, not a query parameter, not a header. The framework picker is not an
exception to this: it chooses what the app analyses, never what analyses it.
Model selection lives in
[`config/model_tiers.toml`](../config/model_tiers.toml) and the `KATRA_MODEL_*`
overrides. To change the model of a tier, or to give one node its own model,
use the [Settings page](#the-settings-page). A lane override is set only in
`config/model_tiers.toml`. The
save needs an administrator's Session, and it accepts only a request from the
app's own page: the same `Host` and `Sec-Fetch-Site` checks as each other
writing route.

**Progress, in stages.** A STRIDE run takes around 40 seconds, and each
further framework adds its own lane nodes to that. The page shows a progress bar
and one status line, for example
`1 of 5 stages complete · Checking the system map for gaps or conflicting details…`.
The bar counts completed stages, not elapsed time. A run that stops for your
answers has four stages: the system map, the details of the system model, the
choice of the checks for your system, and the questions. Its last step fills the
bar. A run toward a report has five stages: the system map, the details, the
choice of the checks, the review of the findings and the report assembly. Where
a deployment turns `KATRA_ASSERTIONS` off, the run makes no choice of checks,
so each run has one stage less. A job keeps the setting it started with, so a
change on the Settings page does not change the bar of a run in flight. The
status line names the next stage in plain words, and the page shows no graph
node name. Until the service sends the first line of a run, the bar shows no
count and the status line shows no words.
A run that continues a paused job starts its bar at the stage where that job
stopped, counted in the stages of a run toward a report, and the bar does not
go below it. Its first line reads "Using your
answers to continue the analysis…" after your answers, or "Continuing with
your Controls…" after a pause for your Controls alone. A reload shows the same
line. The bar of a follow-up starts at 0. So does the bar of the analysis of
an added framework, whose first line reads "Starting from the facts of your
earlier analysis…". So does the bar of a run that
continues a job of an earlier version of the app, where that job holds a step
that this version does not have.

**The report** has three sections under its title: **Report**, **Questions**
and **About the analysis**. The page opens on **Report**, and `?view=questions`
or `?view=about` opens the other two.

**Report** holds one block per framework you selected. Each block starts with a
summary: the confirmed findings by severity, how many findings are conditional
on missing information, and how many the review dismissed. The report is
complete for what you told it, and the summary says that you can use it without
answering a question. Where two or more confirmed findings rest on one control
that the description states is missing, a line names that one shared action and
the findings it addresses. Each finding is one row: its severity, its title, its
next action and its ID. Click a row to open it. The open row gives the lane, the
confidence and the verdict, the facts a conditional finding needs, the reason a
dismissed finding was dismissed, the full attack narrative, the affected
components and flows, and the two recommendations. The heading over the
recommendations follows the verdict: **Recommended actions**, **Potential
mitigations · if confirmed**, or **Original proposed mitigations · not active
actions**. **Evidence and justification** holds the grounds: the quotes,
unknown attributes and boundary crossings the agent raised the finding on, with
a quote the service could not find in its source marked as such. It also names
the questions that the agent says the finding answers. The confirmed
findings show open; the conditional and the dismissed findings each sit in a
closed section. A name that an agent writes, such as an element ID, an
attribute or an asset tag, shows as words. The name itself shows when you hover
over the words. An element shows as a tag in its own colour, with an outline
in a darker shade of it; each element of the model has a colour of its own,
the same in every view. A trust boundary shows as a grey tag, and a data flow as its
two endpoint tags with an arrow between them. A question about an element and
the Controls section show the element as the same tag.

**Other frameworks**, at the end of **Report**, has a closed view of each
framework that you can run and that the analysis did not select. No analysis ran
for it, so the view holds no finding, severity or verdict. Fixed rules compute
it from the facts of the assessment each time the page opens. For STRIDE the
view shows each lead: a question that a rule raised for an analysis to
investigate, with the elements and the open facts behind it. For ASVS it shows
each requirement of the three levels, and whether the requirement applies, does
not apply or is **Not decided**. A requirement reads **Not read yet** where it
waits on a fact that this analysis did not ask the sources for. Where the system
model shows that a framework does not apply, the view says that alone. Where the
model does not say, the view lists the questions that can decide it. The exports
and a print leave the views out. Where the service cannot compute a view, the
view says so, and the rest of the report shows as usual.

The view of a **View Framework**, such as a company standard, shows each requirement of
the standard under what its rules found. It says that no model ran, and it has no button.

| The view says | What it means |
| --- | --- |
| **Problem found** | A fact goes against the requirement. The view shows the fact |
| **For a person to decide** | No rule can decide it. The view shows the facts to read |
| **Not read yet** | The analysis did not ask the sources for a fact of the requirement |
| **Not decided** | The sources do not state a fact, or state it in two ways. The view shows the question |
| **No problem found** | The rules found no problem in what the sources state. It does not show that the system meets the requirement |
| **Nothing to check here** | The system model holds nothing that the requirement is about |
| **Not checked by a rule** | The view says why no rule checks it. A person must check it |

A requirement with a problem also names each of its facts that the analysis did not ask
for. An administrator turns a standard on
([Teams and Frameworks](#teams-and-frameworks)).

Each other view has a **Run the … analysis** button, with a choice for each option of
the framework, such as the ASVS level. The step uses model calls, and the view says so before the
start. It makes a new analysis with its own report
([An added framework](#an-added-framework)). A tab then takes the place of the
view. Where the analysis cannot start, the view gives the reason in place of the
button.

**Report** has a tab for each analysis of the assessment, where there is more than
one. The tab of another analysis loads its report and shows its findings below the
tabs. It links to the page of that report, which has its questions, its answers and
its downloads. A tab with no report says why: the run is in progress, it waits for
answers, it failed, it was stopped or deleted, or the service withholds the report.
Where a follow-up gives a later report, the tab shows that one. The exports and a
print hold the report of the page alone.

A box above the findings names each question to which another report of the
assessment has an answer that this report did not read. It says that the answer is
newer, where only the other analysis changed it after the added analysis started.
Where both analyses changed it, the box says that the answers differ and that the
service does not know which one is later. Nothing runs again by itself. To use the
other answer here, give it in **Questions**, where that section asks the question or
holds an earlier answer to it. In each other case this report takes no answer.

**Questions** shows only for an analysis with **Ask me questions to make the
report better.** ticked. It asks the facts that the conditional findings need,
in the same list as the questions before the analysis: a group for each kind
of question, an index of the groups, typed answers, and one shared answer for
the elements you tick where a question asks about several elements. The service
keeps which elements that answer covers. Each question says what became of it
before, names the findings that use it, and explains under its **?** what the
answer informs. A link from a finding opens its question, and a link from a
question opens its finding. **Save draft** keeps the answers and runs nothing.
A save, a draft or a start keeps all of its answers or none of them: where the
analysis would lose one, the page shows which one and nothing changes.
**Update report** starts the report's one follow-up. A final report shows its
answers here to correct instead, and a correction runs nothing.

**About the analysis** starts with the extracted system model: its diagram,
its boundary crossings and assumptions, its gaps, and a table for each element
kind. Then come the reference of each question
and each framework's notes and diagnostics. Two closed sections hold the rest:
**How this report was made** has the report's identifiers, times and the
versions that ran, and **Pipeline** has the served-build provenance and
fingerprint of every LLM node.

**The system model diagram**, above the DFD tables, draws the model: a dashed
column for each trust boundary, the elements inside the trust boundary the
model states, and an arrow for each data flow. The elements go down the page in
the order the data flows reach them, so a data flow inside a trust boundary
runs down its column and a data flow between trust boundaries runs across. A
coloured arrow crosses a trust boundary. A dotted arrow may cross one, because
a trust boundary is not stated. Each data flow's name sits on its arrow. An
element whose trust boundary the model does not state is drawn outside every
trust boundary, in the last column, named **No trust boundary stated**, and an
element whose trust boundary the service inferred says "trust boundary
assumed". Each element's box takes
the colour of its tag. Hover over an element or a data flow to see its whole name.
A legend under the diagram shows each element shape and each data flow line.
**Download as Mermaid**, under the legend, saves the same model
as a Mermaid flowchart (`system-model.mmd`) to paste into a document that
renders Mermaid. A comment on its first line states which shape names which
element type. Each trust zone is a subgraph labelled "Trust zone", each arrow
names its flow and the protocol where the model states one, and a flow that
crosses a boundary, or may cross one, takes a link style. A `style` line gives
each element the light colours of its tag. The file reads back as a `diagram`
source. Under the diagram, a table for each element kind (external entities, processes, data stores and data flows)
lists the same elements in words, with a column for each attribute. Hover over
a name to see its ID.

**Gaps in the system model**, in About the analysis, is a table of each
attribute that the description leaves open, with the count and the
elements it is open on. An attribute is open where the description does not
state it, or where the fact catalog qualifies the value the model shows. The
attribute on the most elements comes first. Where the report asks about an
element, an **Answer** link opens that question.

**The complete export** — the eye icon at the end of the tab row
(**Preview complete export**) shows the whole report as one document: every finding open, each question with
its history and the findings it informs, and About the analysis as an appendix.
The export has no editor; it gives the report's address to answer the questions
online. **Print or save as PDF** prints it, and **Close preview** returns the
page to the section and the open rows you had. A print from the browser prints
the same export. A print leaves out the sidebar, the tabs and the buttons, and
it always uses the light colours.

Each framework of a report lists each finding that a ticked Control row covers
in its own group, **Mitigation applied**, and in no other findings list. Code
decides which finding a row covers, with no model call: the row names the
finding's unit at the finest grain (one ASVS requirement, one STRIDE category),
and the Control's scope names an element or a trust boundary of the finding,
or is the whole application. Each finding in the group names each Control row
that covers it. The service verifies no Control. The Markdown export lists the
group under the same heading, and the CSV export names each covering row in
the `controls` cell of the finding.

**Controls**, under the findings of a job that copied a Control, starts with
three count lines, one for each stage: the match, the facts and the rows, such
as "Rows: 1 mitigates, 1 no finding." The Rows line counts every row of the
section, the rows of a Control that was left out too. Such a row shows
`no-finding`, or `left-out` where it names another version. The Markdown
export shows the same lines. Then one table holds each Control: what it
matched, the facts it wrote, each with the meaning of its state (`written`,
`changed` or `stated`), and its rows of the frameworks the job ran, each with
the outcome `mitigates`, `not-reached`, `wider-unit`, `no-finding` or
`left-out`. A row `mitigates` when it covers a finding, and it opens to the
claim ID of each one. A row is `not-reached` when a finding sits on its unit
and the Control's scope names no element of it. A row is `wider-unit` when it
names an ASVS chapter or section, which covers no finding. A row is
`left-out` when it names another version of its framework than the version
the analysis ran; its sentence names both versions. The match, or the reason
that the job left a Control out, shows as a sentence from the service. The
section reads the job's copy and the report's mitigating rows, so a later
edit of a Control changes nothing here.

The download icon at the end of the tab row opens a menu of **Download as
Markdown**, **Download as JSON** and **Download as CSV**. They send
`GET /report/{run}/export.md`, `GET /report/{run}/export.json` and
`GET /report/{run}/export.csv`. The
Markdown file holds the findings, the findings ruled out and the Controls
section. Under each finding, it names the questions that the agent says the
finding answers, as the report page does under **Evidence and justification**.
It labels each verdict in the words the report page shows, and it
says in words which check of the critic ruled a finding out. It escapes each
value, so a value forms no Markdown markup, no HTML, no Markdown link and no
GFM autolink. A viewer that links any bare domain name
can still link one. The JSON file holds the report and
the Controls section as `report` and `controls`. The CSV file holds one row
for each finding of each framework, and the findings ruled out too. Its columns
are `framework`, `id`, `title`, `status`, `severity`, `category`, `affected
elements`, `description`, `mitigation` and `controls`. The category is the
claim's lane, the field that each framework's ID rule names. For example, a
STRIDE finding's category is its STRIDE category. The severity and the
mitigation cells come from the record's own fields, through `JUDGEMENT_CELLS`
in `webapp/report_export.py`. A record that declares no such field leaves that
cell empty. The `controls` cell names each Control row that ruled on the finding,
as `Control name (unit, version X): ruling`, with ` | ` between two rows. A
`=`, `+`, `-` or `@`, or its full-width form, at the start of a cell, or
after a `;`, a tab or a line break, gets an apostrophe first. Quote marks and
white space before it, such as a space, U+00A0 or U+3000, do not hide it. A
cell that starts with a tab or a line break gets an apostrophe too. So
a line of a cell that starts with a hyphen shows an apostrophe. A spreadsheet
then shows the cell as text and does not run it as a formula, also when it
splits the file on `;` or on a tab. A `/v1` report carries no Controls section.

## When the configuration is wrong

The engine is empty in two states, and code tells them apart by the type of
the error of the build:

- **A new install.** No tier names a vendor and a model yet: the shipped
  config selects no vendor, and the loader raises `NoVendorSelected`. Each
  work page sends an administrator to `/settings#models`, the tier rows of
  the Models and vendors section. A note at the top of that section gives
  the steps: choose a vendor and a model for each tier, give the credentials
  of each vendor in its card below the tiers, then click **Check and
  save**. After the save, **Test connection** checks the credentials with
  the vendor.
- **A failure.** Any other error of the build, such as a broken tier config,
  a missing credential or an unsupported sampling parameter. The app still
  starts, but serves a **diagnostic page instead of the form**.

In both states there is no textarea and no **Prepare analysis** button, so no
analysis can run on a model nobody chose.

The diagnostic page has the sidebar and the style of the other pages. It says
in one sentence what failed, and links to the place of the repair: the row
that the error names, such as a sampling value that the model refuses, else
the section of the kind of error, such as **Models and vendors** or **Limits**. A
missing client library gets no link, because the install adds it. The raw
message of the error is in the closed disclosure "The message of the error".

Where the config itself read cleanly — the credential and sampling cases — the
page names the vendor your config selects, states the credential mode that
vendor runs under, and lists **every** environment variable that vendor needs,
marking the ones that are unset. It reports presence only and never prints a
value. Vertex is shown because it needs more variables than most, which is what
makes the next point visible:

```
vertex
Credential mode: iam. This vendor passes no credential material. The platform
supplies the identity, and the vendor's SDK resolves it from the environment
this process runs in.

KATRA_VERTEX_PROJECT   NOT SET
KATRA_VERTEX_LOCATION  NOT SET
```

A vendor whose provider needs a client library gets a row for that too, naming
the extra that installs it. Without it the page would mark every variable set
while the run still failed to bind.

All of them at once, rather than one per restart — the underlying check raises on
the first variable it finds missing, which would otherwise mean two restarts to
discover two variables.

The mode is **reported, never resolved**. Under `iam` the only way to find out
whether an identity exists is to ask for one, which is a network call on page
render and reaches the instance metadata service. So the page says what your
deployment declared and what the platform has to supply, and leaves the answer
to a run.

If the tier config is what failed, there is no selected vendor to report, and
the page shows no vendor section.

The [Settings page](#the-settings-page) serves also when the engine does not
build.

**Which settings stop the start.** Five settings stop the start, because a
login reads each of them: the job store settings, the
[network settings](Configuration.md#network-settings), the secret key file,
`KATRA_SETUP_CODE` and `KATRA_RECOVERY`. A `KATRA_RECOVERY` value that is not
a whole number stops the start. The process exits with a log line that names the setting.
Correct it in the environment and start the app again. Any other setting that
does not load leaves the engine empty, and an administrator repairs it on the
Settings page.

**While the engine is empty**, login and logout work for each role:

- An `administrator` of a new install goes to the Models and vendors
  section of the Settings page from each work page (`/`, `/files`,
  `/controls` and `/report/{id}`). After a failure, the administrator gets
  the diagnostic page there. The administrator gets the
  Settings page, the Accounts and Teams page, the page of one account, the
  Audit page and the Frameworks page. The Frameworks page reads the
  carried frameworks from the settings rows, so you can repair them there.
  Each of these pages except Settings shows a banner that links to the
  Settings page: to its Models and vendors section on a new install.
- A `member` gets a plain page on each work page. The page says that Katra is
  not ready, tells the member to ask an administrator, and has a "Log out"
  control. It names no vendor and no variable.
- Each work route of the analyses, the files and the Controls answers `503`
  with the reason `not-ready`. The stop of a running analysis is the one
  exception: it works, because the analysis spends paid model calls until it
  ends.

**Recovery is a save on the Settings page.** When the save passes, the engine
builds at once and the form shows, with no restart. The message of a save
that starts the engine says that Katra is ready, and links to the form of a
new analysis. The app does not watch its
files or its environment: after a hand edit of a config file, or a change to
the process environment, restart the app.

## The Files page

**Files**, between **Analyses** and **Controls**, keeps **Owner File**s: call
transcripts and Mermaid diagrams that you add to any of your analyses
(ADR 0118). Each file stays until you delete it. Retention does not remove it.

- **The list.** A table gives the name, the kind, the format, the size and the
  date of each file, the newest first. A line above it gives the count against
  `max_owner_files`.
- **Search and filters.** As on the Analyses page, a search box filters the
  list by name, and two selects filter it by kind and by format. The selects
  list the values of the format table.
- **Upload a file.** The button opens a menu with one item for each kind of
  file: "Transcript", "Mermaid diagram" and, where the service reads images,
  "Diagram image". Each item shows its extensions or its formats below its
  name, and opens the file chooser with only those extensions. The page
  finds the format of the file from its extension, not from the item. The page reads the
  file in the browser with the checks of
  the direct upload, then a dialog asks for the name and the kind. The name
  starts as the file name. A plain text file is a "Transcript" or a
  "Description", and a Mermaid file is always a "Diagram". `POST
  /workspace/files` receives the text in JSON, with the name, the kind and the
  format, and checks it again: the kind that the format's row allows, the byte
  limit of one job, the control characters, the name rule of a Source label,
  and the diagram type. It refuses a name that the page gives its own
  Sources, such as "Uploaded transcript", a name you already use, and an
  upload over the count limit.
- **Delete.** A dialog says that each analysis that used the file keeps its
  own copy of the text or of the confirmed reading.
  `DELETE /workspace/files/{file_id}` removes the row, the text or the image,
  and the readings of the file, and keeps nothing.
- **Upload a diagram image.** Where the model of `read_image` reads images
  (ADR 0166), the page also takes a PNG, JPEG, WebP, GIF or BMP image
  of 10 MB or less (`MAX_IMAGE_BYTES` in `katra.images`). Otherwise the page
  says why it takes no image, and `POST /workspace/files/images` refuses one. The page
  sends the name and the image's bytes as base64 in JSON. The server refuses a
  HEIC file by its first bytes and asks for a JPEG or a PNG export. It decodes
  the image in the sandbox and keeps the decoded PNG as the file. A bad image
  fails at upload. The upload makes no model call, and the page stays on
  Files. Cancel or Escape during the check closes the dialog. The server goes
  on with the check. When the check ends, the page names the file in Files, or
  says why the file is not there. Where the answer is lost, or is not a refusal
  with the service's message, the page says, in the dialog or above the list,
  that it does not know whether the file is in Files, and reads the list
  again. The list shows the format "PNG image" and the state of the file's
  readings, with a "Review" link. A file with no reading shows "Not read yet".
- **Review a reading.** The model reads an image only when you open its
  review. `/files/{file_id}/reading` asks
  `GET /workspace/files/{file_id}/readings` for the state of the file's
  reading: `unread`, `reading`, `failed` with its message and `retry`, or
  `read`. On a
  `unread` file, the page starts the first reading with
  `POST /workspace/files/{file_id}/read` and shows "The model reads the
  image" until the reading ends. A reload, or a second tab, starts no second
  reading: the first start reads only from `unread`
  (`starts` in `katra.reading_lifecycle`). A failed reading shows its reason. Only
  "Read again" reads the image again, with
  `POST /workspace/files/{file_id}/read-again`, which reads only an image
  that is `unread` or `failed`. So a page that another tab made stale starts
  no second reading. The page shows "Read again" only where `retry` is true.
  `retry` is false where a second reading gives the same result and costs a
  second model call: the model found no data flow diagram, the model refused
  the image, the reading passed the output limit, or the image is bad. A
  decode that fails at read time may read again. The server refuses each
  start of a reading of the image where `retry` is false, and answers its
  state with a `200`. Where the last "Read again" of a file that holds a
  reading failed, the answer gives its message beside the state `read`, and
  the page shows the reason beside the reading. "Read again" of such a file
  still reads, whatever the cause. The store keeps the failure and its cause, so a
  restart keeps this rule. The page then mounts the reading
  editor on the file's draft, or on its confirmed reading where the file
  holds no draft.
  The page shows no threat categories.
  The thumbnail is the PNG that `GET /workspace/files/{file_id}/image` serves. A
  click on the thumbnail pins the large image open. Escape and a click outside
  the thumbnail close it. The page saves each edit of a draft, one save at a
  time, so the service keeps the newest edit. An edit of a confirmed reading
  goes with its confirm. The server checks each reading again, and the page
  shows its refusal, such as an emoji in a name or a data flow that ends at a
  trust boundary. "Read again" (`POST /workspace/files/{file_id}/readings`)
  starts a reading of a file in any state but `reading`, and writes a new
  draft beside the confirmed reading,
  and a second "Read again" replaces that draft. "Read again" discards the draft
  and its unsaved edit. "Read again" decodes the stored PNG, so the reading
  takes the size of the upload from the file, and the page still shows "shrunk
  from W × H to W × H". An administrator's "Read again" on another account's
  file reserves that account's tokens and takes that account's one place in the
  image decode. The confirm of a draft deletes the confirmed reading that it
  replaces. "Discard the draft" asks you to confirm, then deletes the draft. A draft stays until you confirm it,
  discard it or delete the image. The delete of an image deletes its readings
  (ADR 0164).

The plus button in the description box opens a menu. The menu has the items
of the upload menu of the Files page, and "Select from Files" below a line.
Each item of a kind of file opens the file chooser with only the extensions of
that kind. "Select from Files" opens a
dialog with a checklist of your files and a "Manage files" link. The box shows
each chosen file as a chip with a Remove button. The submission sends the
chosen IDs in `owner_files`, and the server copies each file's text into the
job as a Source with the file's name as its label (ADR 0119). A diagram image
from Files goes to the list of diagrams (see below). A later delete or a new
upload changes no job and no report. When a chosen file is gone, the
submission is refused and the form shows the file as "Missing". An analysis
that you open again lists "Files used" from its own Sources: the label and the
kind of each copied file, and the label of each diagram reading with the words
"Read from an image". A later edit or delete in Files changes nothing there.

The menu of the plus button, the upload menu of the Files page and the
download menu of the report each open below their button. A menu opens above
its button when the window has no room for it below and more room above.

### Diagrams on the form

One list under the description box holds each diagram of the analysis: the
Mermaid upload, each image of the direct upload, and each image from Files.
"Diagram image" takes several images at once, where the model of
`read_image` reads images. Each image is 10 MB or less
(`MAX_IMAGE_BYTES`), and the list holds at most `max_sources` sources with the
other sources of the form.

- **The direct upload.** `POST /workspace/readings` takes the name and the
  bytes of one image as base64. The server refuses an account whose token
  window does not take a reading. A reading reserves the output cap of
  `read_image` once for each call that it can make. Where no block sets that
  cap, it is the target of `read_image` or the ceiling of its model, the lower
  of the two (see [Configuration](Configuration.md#sampling)). The server
  decodes the image at once, so a bad image fails at upload. It answers `201`
  with the new reading ID and the state `unread`. The upload makes no model
  call, and a Remove or a form that you leave costs no model call. The store
  keeps the decoded image as an object, and its state, until its reading writes
  a row, so a restart keeps it. An account holds at most `max_sources` images
  that are stored, read, wait or failed; the next upload gets a `429`. A stored
  image or a failure goes after one day. The direct upload keeps no file: the
  reading row holds the image name and lasts one day (ADR 0164).
- **The form.** The form shows no editor. Each image row shows one status
  line: *Stored*, *Failed* with the reason, *To check* or *Confirmed*. An
  image over 10 MB, or an image that the service refuses, gets a *Failed* row
  with the reason. A Files image enters the list with the state of its Files
  reading; with a draft and a confirmed reading, the form uses the confirmed
  one. A Files image with no reading shows *Stored*.
- **The wait.** "Prepare analysis" does not wait for a review. It stays
  disabled only while an upload is in its check, or a row is *Failed* at
  upload or *Missing*. A line counts the rows of each such state, such as
  "2 diagrams are not ready: 1 failed, 1 missing."
- **The review step.** "Prepare analysis" on a form with an image opens the
  review step, a full view of the page at `/?step=review` with its own
  history entry. A form with no image starts the analysis at once. The step
  asks for the state of each image, and starts the reading of each image
  that is not read: `POST /workspace/readings/{reading_id}/read` for a direct
  row, and `POST /workspace/files/{file_id}/read` for a Files row. A first
  start reads only from `unread`, so the service never reads one image
  twice. Each row shows *Reading* until its reading ends. The step then opens
  the reading editor of each row to check, in turn. "Check" and "Open" open a
  row out of turn. A failed reading shows its reason and "Remove". It also
  shows "Read again" where the state answer gives `retry: true`. "Read again"
  sends
  `POST /workspace/readings/{reading_id}/read-again` for a direct row and
  `POST /workspace/files/{file_id}/read-again` for a Files row; each reads
  only an image that is `unread` or `failed`. The analysis starts (`POST /analyze`) when you confirm the last
  image or remove it, and the questions follow as on a form with no image.
  Where each image is confirmed already when the step opens, "Start the
  analysis" starts it. The step hides that button while a confirm is in
  flight, and while the open review holds an edit that the service did not
  keep: an edit of a confirmed reading before its confirm, or an edit that
  the service refused. The analysis reads only the readings that the
  service holds. Where the service refuses the analysis, the step returns
  to the form, which shows the reason.
- **Back and reload.** "Back to the form" and the Back button of the browser
  return to the form, which keeps each confirm. Each way back to the form,
  also a refused analysis, goes back to the history entry before the step,
  so the next Back leaves the form, and "Prepare analysis" takes the focus. A
  move to another panel leaves the step and the focus to that panel. The page keeps the form in
  the storage of the tab while the step shows, so a reload of the step opens
  the same step. Each row asks for its state again, so a reload keeps each
  confirm and starts no second reading. After a reload, the thumbnail of a
  direct row shows "No image", because the page no longer holds the file.
- **The review.** The edits and the confirm of a direct row go to
  `PUT /workspace/readings/{reading_id}` and
  `POST /workspace/readings/{reading_id}/confirm`. Those of a Files row go to
  the routes of the Files review, and a line above Confirm says that the
  confirm changes the reading in Files for later analyses. The thumbnail of a
  direct row is the file that the page holds, drawn on a canvas. When the
  person opens another row's review, the page sends the unsaved edit of a
  draft, also an edit whose confirm the service refused. An edit of a
  confirmed reading goes only with its confirm, so the close drops it. The
  review sends no save while its confirm is in flight, also after a close:
  the close waits for the answer of the confirm. An edit that the person
  makes then, of a draft or of a confirmed reading, stays in the review
  after the service accepts the confirm, and waits for the next confirm.
  After a refused confirm, the edit of a draft goes with the next edit or
  with the close. Each review opens after the saves and the confirms that
  the closed reviews still send. A line names the row where the service
  refused the confirm of a closed review, where it did not keep the last
  edit, or where it accepted the confirm of a closed review but not the
  newer edit that the review held. The line shows for each way that closes
  a review and keeps its edit: in the review panel while the step shows,
  and in the problem area of the form after "Back to the form", the Back
  button or a move to another panel. After the answer of a confirm that
  dropped a newer edit, the step does not start the analysis by itself.
  After a 401 of a save or a confirm, the
  page goes to the login and drops the unsaved edit, so it sends no save.
  While the form selects a framework whose package declares element
  categories, a row of squares under the type of the selected element shows
  the threat categories to consider for that type, from the table of that
  package. Each such framework that the form selects adds its own row. For
  an element whose type the reading does not know, each row shows no
  category, and the editor writes the hint. After a type change, the squares
  and a note show the categories that the element lost or gained since the person
  selected it.
- **Remove.** Each row has Remove in every state, on the form and in the
  step. On a direct row, `DELETE /workspace/readings/{reading_id}` deletes
  the image or the reading at once. From then on, no route of the form
  answers the reading. Where the call still runs, the server deletes any row
  that the call writes at the end, before the next reading of the account
  starts; where that delete fails, the row stays until the sweep of its
  lifetime. Remove never deletes an Owner File or its readings.
- **A busy decode.** An account decodes one image at a time. An upload or a
  reading that starts while another upload or reading of the same account
  decodes waits for its turn, in the order of arrival. It starts when the
  decode before it ends. It waits at most half again the longest decode
  (`BUSY_WAIT_SECONDS`, `DECODE_TIMEOUT_SECONDS`), and then gets the busy
  refusal. The checks before the turn run again after a wait, so a wait
  spends nothing.
- **A refusal.** Where the service refuses the submission, the form reads
  Files again and asks again for the state of each row. The row of a gone
  Files image or of a gone reading shows *Missing*.
- **A login.** The form that the page keeps over a login holds each row's
  reading ID and never an image. After the login, the form reads each ID
  again. A reading that expired, that was deleted or that another account
  holds shows as *Missing*, with the same answer as an ID that never was.

The submission also takes `readings`: the IDs of confirmed readings of diagram
images, in the order of the list. The server writes each one into the job as a
`diagram` Source, with the Mermaid text that it writes from the typed DFD, and
refuses a submitted Source that carries a typed DFD of its own (ADRs 0162,
0164). A reading ID that is missing, not confirmed, another account's, or
older than one day for a reading with no file gets the refusal of a missing
file. Each Source takes the file name as its label. A repeated name gets a
number in the order of the list, across Files rows and direct rows, such as
"net.png (2)" (`katra.sources.numbered_label`). The report shows "Read from an image", the
image's digest and the model beside the Source's label.

## The Controls page

**Controls**, between **Files** and **Settings**, keeps your **Control**s
(ADR 0127). Each Control stays until you delete it. Retention does not remove
it.

- **The list.** The page has the Analyses page's shape: a "Find a Control"
  search box, a "Protects" filter and a "Framework" filter, a select column
  with "Delete selected", and a table of the name, what it protects, what it
  covers and the last update. The Name and Updated columns
  sort. The facts a Control states show on a line under its name. A line
  above the table gives the count against `max_controls`, such as "4 of 50
  Controls", and "Create a Control" is disabled at the limit. On a screen 640 px
  wide or less, each row keeps its select box, its name and facts, what it
  protects, the last update, "Edit" and "Delete". A "Details" line under the
  name opens what it covers, and stays open when the table redraws.
- **The editor.** "Create a Control", "Edit" or a click on a name opens the editor
  above the table: the name, then three cards in this order: "What it
  protects", "What it does" and "What it covers". Each card shows its place,
  such as "1 of 3", says when it is optional or required, and keeps its
  description behind a "?" beside its title. A new Control starts with nothing
  chosen in "What it protects", and "What it does" asks for that choice first.
  A Control needs at least one fact or one row, so "What it covers" is required
  while a kind is chosen and no protection is ticked. A Control of the whole
  application states no fact, so it always needs a row. "What it covers" takes
  a row by framework and unit, and the row keeps the package version. The units
  of the chosen framework show as a tree, each under the unit it sits inside,
  as an ASVS chapter holds its sections, with each unit's full label from its
  package's catalog. "Find a unit" shows each unit whose ID or label holds
  every word, under its chapter and section. Each unit has an "Add" button, and
  a unit that is a row already shows "Added", so no row goes in twice. A note
  shows under the rows when the Control does not cover the whole application
  and a row names a framework whose findings can name no element, because such a
  finding never reaches the Control. The note also says to choose the whole
  application "only when the protection covers every element of the
  application", because that choice removes the name and the facts of the
  element. "What it protects" takes the kind, the name
  and the aliases. A change of the kind removes the name, the aliases and each
  fact that the new kind does not take. A notice lists what the change removed
  and has an "Undo" button. The Undo stays until the next edit of what the
  Control protects or does. "What it does" is a checklist of protections,
  grouped by topic, such as "Encrypts its backups and snapshots." or "The
  internet cannot reach it.". Each tick writes the answer that makes its fact a
  protection: a Question Kind or one of its facets, the exposure `internal`, or
  the encryption at rest. "Encrypts its data at rest." also takes how the
  element does it. The service refuses every other fact and every answer that states a
  weakness or nothing, because a Control states only a protection. "Save
  Control" sends the Control, and an edit replaces it and keeps no earlier version. When another
  tab or window saved the Control after you opened it, the save keeps your
  changes and lists each field that differs from the version your changes
  started from, as the saved version holds it. "Keep my changes" makes your
  next save replace that version. "Open the saved version" discards your
  changes. When the editor has changes
  that you did not save, another Control or "Create a Control" opens a dialog with
  "Stay", "Discard changes" and "Save and open". The browser also asks before
  you leave the page with such changes, or during a save.
- **The counts.** A Control holds at most 20 aliases and 50 rows. The page
  checks each count before it adds an item, and it shows the sentence that the server uses for the same
  refusal. A fact of a Control takes no detail: the service refuses a fact
  with a detail, from the page and from `/v1`.
- **The routes.** `GET /workspace/controls` lists your Controls.
  `POST /workspace/controls` adds one and answers `201`.
  `PUT /workspace/controls/{control_id}` replaces one, and the body names the
  `updated_at` the page read: a Control that changed since is refused with
  `409`, and the refusal carries the saved version as `current`. Each save
  refuses a document
  that breaks a rule with `400` and the rule's sentence, such as "Give the
  Control a name.", and refuses a name you
  already use, an alias that another scope holds and a save over the count
  limit with `409`.
- **Delete.** A dialog says that each analysis that applied the Control keeps
  its own copy. `DELETE /workspace/controls/{control_id}` removes the row, and
  keeps nothing. "Delete selected" asks once for the
  count it shows. Another owner's Control answers as a Control that does not
  exist.

## Controls in an analysis

A **Control** records a protection that your systems already have, and it
names what it protects: the whole application, one trust boundary or one element
(ADR 0124). "Controls", in the settings column, names the ticked Controls in one line:
up to three names, then a count. **Choose Controls** opens a dialog that lists
each of your Controls with what it protects and its rows, each ticked. The
dialog finds a Control by its name, and **Tick all** and **Untick all** act on
the Controls it shows. It folds the Controls that are not for this analysis
under a count. The submission sends
the IDs of the Controls you tick in `controls`, and the job copies each one
(ADR 0127). A later edit or delete changes
no job. When a ticked Control is gone, the submission is refused, the line
counts it as missing, and the dialog shows it as "Missing". A Control that states no fact and has no row
of a selected framework at the version the service carries changes nothing in
the analysis, so the dialog shows it unticked and disabled, with the note "Not
for this analysis". The note says when its rows are not at the framework
version the service carries. The service refuses a submission that names one.
A Control with facts and rows only of other frameworks stays ticked, with the
note "Only its facts apply here". Under the line, when a Control is ticked,
one sentence says how the Controls apply: with the questions on, you confirm
what each one protects when the questions open; with the questions off, they
apply with no check by you. A Control of the whole application always applies,
a Control of an element or a trust boundary applies where its name or an alias
matches, and a Control that covers no element is left out.
Controls apply at the pause. With the questions off, a job with Controls also
pauses, and the service continues it at once with no answers (ADR 0125). The
last line of that job before its pause reads "Preparing your Controls…". The
page then shows "Continuing with your Controls…" until the next run starts. Each
Control takes its default match. A refusal, such as two Controls that write
one fact with two values, leaves the job at the pause, and the page shows the
refusal above the questions. Untick one of the Controls there, then continue.
The job keeps its own copy of each Control, so an edit in Controls changes
only a later analysis.
The refusal is stored on the job, so it stays after a restart. A restart does
not continue a waiting job. If the app stops before it continues the job, or
a continue ends without a report, the page says that the app did not continue
it, and you continue it.

The model exists only after the extraction, so the pause shows the match. The
questions of a paused analysis list each copied Control in `controls`: what
it matched, and why where it matched nothing.

- **A match is an equal element ID**, from the name, then from each alias. A
  similar name proposes nothing. The whole application always matches.
- **A trust boundary lists its elements.** An element that the description
  places in the trust boundary is ticked. An element that the service placed there by an
  inference (`zone-inferred`), and an element that no source placed
  (`no-zone-stated`), are listed unticked.
- **No match has a reason.** `missing-element` lists the elements of the
  scope's type to choose from, and a trust boundary to choose lists its elements.
  The choice applies to this analysis only. `empty-zone` is a trust boundary
  that holds no element.
- **A row of another package version is unticked.** A unit can change its
  meaning between two versions of a catalog.

This table is the current behaviour. ADRs 0123 to 0127 hold the decisions, and
ADR 0123 notes where a later ADR changed it.

| Case | Questions on | Questions off |
| --- | --- | --- |
| A name or an alias matches an element | The pause shows the match. You keep it, or untick the Control. | The Control applies to that element. |
| Nothing matches | The pause lists the elements of the scope's type to choose from. "Keep this name" adds the name as an alias. | The Control is left out, with its reason in the report. |
| A trust boundary | Each element that a source places in the trust boundary is ticked. An element that the service placed there, or that no source placed, is unticked, and you can tick it. | The Control covers only the elements that a source places in the trust boundary. |
| Two Controls give one fact two values | The save is refused. The refusal names both Controls and their values. Untick one of them. | The job stays at the pause with the same refusal. Untick one of them, then continue. |
| A row of another package version | The row is unticked at submission, and the report shows it as `left-out`. A Control with no row at the carried version and no fact cannot be ticked. | The same. |
| The service restarts while a job waits | The job stays paused for your answers. | The job stays paused. The page says that the app did not continue it, and you continue it. |

A save sends `control_scopes` to `/answer/{run}`: one entry for each Control
that applies, with its element and, for a trust boundary, the ticked elements.
A Control of a trust boundary that is off keeps its entry, with its trust
boundary and no ticked element. The service leaves that Control out, and the
page keeps a trust boundary that you chose until you load the page again. A Control with no entry is left out. A later
save can tick it again. "Keep this
name" sends `POST /workspace/controls/{control_id}/aliases`, which appends the
name to the Control's aliases. Each line names the facts the Control
answers, and says where the description already states one. A save that
leaves two Controls writing one fact with two values is refused. With no
save, the job takes the default resolution: each match as the pause first
shows it. An analysis that you
open again lists `controls_used` from its own copy, with the state
`applied` or `left-out`, or `pending` where the job serves no model: it is
not complete yet, it ended with no report (failed, stopped or rejected), or
the certification gate withholds its report.

## The Accounts and Teams page

**Accounts and Teams** (`/accounts`) has three tabs: **Accounts**, **Teams**
and **Invitations**. Each tab shows its count. The arrow keys, Home and End
move between the tabs. The URL holds the tab that is open, as `?tab=teams` or
`?tab=invitations`, so a reload and a link open the same tab. The path
`/teams` opens the Teams tab. "Invite a person" and "Create a Machine
Account" are at the top of the page. A tab or a filter with no row shows only
a sentence, such as "No open invitation.", and no table. At a phone width the
three tabs stay on one line, and each Team shows its facts one under the
other. "Delete the Team" has the same place on each Team row at each width. A
long Team name wraps beside the buttons.

The **Accounts** tab lists each account of the install with its kind, its
role, its Teams and its marks: "Disabled", and "Made by a recovery" for an
account that a `KATRA_RECOVERY` setup made. A kind filter above the list shows
All, People or Machine Accounts, and each button gives the count of its kind.
Each name opens the page of its account. Only an administrator sees the link
and opens the page (ADR 0149).

**Invite a person** makes an Invitation with a role, `member` or
`administrator`, and an optional note that only administrators see. It needs
a login in the last 15 minutes. The page shows the link once, with "Copy":
send it to the person. The link works once, for 7 days, and the service keeps
only a digest of its code. The person opens the link, gives their own name and
makes a passkey, and the service makes the account in the same step. The
**Invitations** tab shows each open Invitation with the account that made
it. "Revoke" asks you to confirm, then deletes the Invitation with no recent
login. A change of the
role of an account, its disable and its delete revoke each open Invitation and
each open Link Code that the account made, in the same step. A
used, revoked or expired link gets the same refusal (ADR 0137). An Invitation
goes to the source for people that is on. A source with a group mapping takes
no Invitation, because the mapping gives the role. While the passkey source is
off, it takes only an `administrator` Invitation, because then only a passkey
administrator logs in through it.

**Create a Machine Account** makes an account for a program, such as a CI
pipeline, that submits jobs through `/v1`. A Machine Account has the `member`
role and no web login: the service refuses its passkey login and ends each
Session that names it (ADR 0146). Its credential on `/v1` is an API Key, or
one Principal that a Link Code binds. The create needs a login in the last
15 minutes.

Each Machine Account row holds its **API Keys**, at most 2. "Create an API
Key" asks for a life of 30, 90 or 365 days, with 90 selected, and needs a login
in the last 15 minutes. The page then shows the new key once, with "Copy";
the service keeps only a digest and the last 4 characters as a hint. "Revoke"
asks you to confirm, then deletes the key with no recent login. The next
request with the key gets the answer of an unknown key.
A banner lists each valid key that expires in the next 14 days, and the row of
an expired key says that it expired (ADR 0151). The
[HTTP API guide](HTTP-API.md#api-keys) gives the answers of `/v1` to a key.

### The page of one account

The page of an account shows its marks, a link to its analyses, its role, its
identities and passkeys, and its number of open sessions. The disable and
the delete come last.

- **Work.** "Open this account's analyses" lists the analyses of that
  account. An administrator can open, change and delete them. Each access to
  another account's work writes an Audit Record before the read (ADR 0149).
  An answer, an Amendment or a continue by an administrator makes a job of the
  account that owns the analysis, and that job counts against the owner's
  limits. A change and a delete of another account's work need a login in
  the last 15 minutes. A stop of another account's running analysis needs
  none, because a running job spends paid model calls until it ends.
- **Limits.** "Save the limits" sets the account's Limit Override: the
  running jobs, the jobs in each window, the tokens in each window and the
  jobs that the web app keeps. An empty field uses the install value. The
  token bound across every account has no override (ADR 0142). The change
  writes an Audit Record, and the account's next job reads it. The save
  needs a login in the last 15 minutes.
- **Role.** "Save the role" gives the account the `administrator` or the
  `member` role. It needs a login in the last 15 minutes, and it applies at
  the account's next request. A Machine Account always has the `member` role.
- **A refused save.** A refused save of the role or the limits keeps the
  values that you typed. The page shows the refusal in the card of the field
  and marks the field. A save that passes keeps the values that you typed in
  another card.
- **Identities and passkeys.** "Remove" asks you to confirm, then removes a
  passkey of the account and ends each session that the passkey started. The administrator
  guard below applies, and no other rule does: an administrator can remove
  the last passkey of an account (ADR 0151). Where the removal ends your own
  session, the page goes to the login.
- **Link Codes.** "Make a Link Code" makes a code for a person who lost each
  device, or for the program of a Machine Account. It needs a login in the
  last 15 minutes. The page shows the link once, with "Copy": send it only to
  the person, and check first that the request comes from the person. For a
  Machine Account the page shows the bare code, which the program sends with
  its OIDC token to `POST /v1/account/link`
  ([HTTP API guide](HTTP-API.md#link-an-oidc-identity)). Only the answer for a
  Machine Account holds the bare code. The code works once,
  for 7 days, and the service keeps only a digest of it. Each open code shows
  the account that made it. "Revoke" asks you to confirm, then deletes an open
  code with no recent login, and a disable or a delete of the account revokes each of its open
  codes, with an Audit Record for each (ADR 0144). A person's Link Code adds
  a passkey, so a person who logs in through an OIDC source gets none, and
  the page does not show the card. A disabled account gets no Link Code.
- **Sessions.** "End each session" asks you to confirm, then ends each
  session of the account. It needs a login in the last 15 minutes. An end of a session stops no job.
- **Disable.** A disable ends each session of the account and refuses its
  logins and its `/v1` credentials at the next request. Running jobs finish,
  each queued job fails, paused jobs stay paused, and the work stays.
  "Re-enable" restores the logins (ADR 0143). A disable and a re-enable each
  need a login in the last 15 minutes.
- **Delete.** The form states that a disable keeps the work. A delete removes
  the account with its jobs, its Controls and its Owner Files, and Katra
  cannot restore them. Type the job count that the form shows, then click
  "Delete the account and its work". The service refuses the delete when the
  typed count is not the account's job count, and while a job of the account
  runs or waits in the queue. To delete an account with queued jobs, disable
  it first: the disable fails each queued job. Each deleted job keeps its
  usage row, and each Audit Record keeps the owner ID of the account. The
  delete ends each session of the account and needs a login in the last 15
  minutes (ADRs 0143, 0154). A person whose account an administrator deleted
  can come back only through a new Invitation, or a first login on an open
  source, and gets a new, empty account.

The service refuses each role change, each disable and each delete after
which no administrator can log in. An administrator can log in when the
account is enabled and holds at least one passkey of the host of the app, or a
Principal on an enabled OIDC source with a client ID (ADR 0143).

While an OIDC source logs people in, the Accounts list marks each
`administrator` account that holds passkeys as a passkey administrator
account. Its passkeys log in also while the passkey source is off, so it
stays the way in during an outage of the provider. Each login to it writes an
Audit Record of high severity and a `WARNING` log line that starts with
`alert:`; send that line to your alerting. Name the account in the
offboarding of its holder, because the provider does not end it (ADR 0151).

The service writes an Audit Record when an administrator makes a Machine
Account, makes or revokes a key, makes or revokes an Invitation, changes a
role, disables, re-enables or deletes an account, makes or revokes a Link
Code, and when a person uses an Invitation or a Link Code. A role change, a
disable and a delete write one revoke record for each code that they revoke,
with the cause. Each passkey add,
rename and removal and each end of a session writes one too.

### A Link Code

The link of a Link Code opens a page that names the account and lists its
passkeys, each checked. "Create a passkey" registers a passkey on this device.
A device that already holds a passkey of the account refuses the
registration, so a passkey cannot replace another in place. In the same step
the service removes each checked passkey, ends each session that it started,
deletes the code and logs the person in. The account page then opens the
rename of the new passkey, and offers to end the other sessions. A used,
revoked or expired code gets the same refusal, and each refused code counts in
the login row of the rate limit (ADR 0151).

## The Sign-in page

**Sign-in** in the Settings menu opens the page at `/sign-in`. The page has
two sections: **Identity sources** and **Sessions**. `/identity-sources`
leads to the page. Each change on the page needs a login in the last 15
minutes.

**Identity sources** lists the sources that log people in and the sources
that check `/v1` tokens. An install has one source that logs people in: the
passkey source or one OIDC source (ADR 0154). A source that only checks `/v1`
tokens has no such limit. Each source has an on/off switch, and a change of
the switch saves at once.

**Add an OIDC source** asks for a name, the issuer URL and the switch "Logs
people in". With the switch on, the form asks for the client ID, the client
secret, who can log in, an optional group claim and an optional API audience
for `/v1` tokens. With the switch off, the source only checks `/v1` tokens:
the form hides the client fields, who can log in, the group claim, the group
mapping and the MFA rule, and the API audience is the field that the source
needs. The server reads the switch and checks each body again. It refuses a
source that only checks `/v1` tokens and has a client ID, a client secret, an
open admission, a group claim, a group mapping or an MFA rule, and a source
that logs people in and has no client ID. The stored source keeps the switch
as its client ID: a source with a client ID logs people in. An edit that turns
the switch off removes the stored client secret.

With the switch on, you can paste the provider's **Client File** in place of
the issuer, the client ID and the secret: the OAuth client JSON of a Google
web application, the OIDC adapter JSON of a Keycloak confidential client, or
the output of `az ad app credential reset` (ADR 0168). The form then hides
those three fields. "Group mapping" shows only with a group claim. The edit
form shows the MFA rule, and "Values that count" shows only with a rule.
Register the redirect URI that the page shows,
`<Public Origin>/login/callback`, at the provider. The **Copy** button beside
it puts it on the clipboard. The save loads the discovery
document and checks that it names the issuer exactly, offers PKCE with `S256`,
and publishes an `RS256` signing key. The save takes the client authentication
from the same document: `client_secret_basic` where the provider states it or
states no list, else `client_secret_post`. The source card shows the method.
Where the provider sets the client authentication for each client, as PingOne
and Okta do, set the client to Client Secret Basic, or the test login fails.
Where the document names a pushed authorization request endpoint, the save
sends one such request, which checks the client ID, the secret and the
redirect URI together. A failed check names the check and changes nothing
(ADR 0144). The issuer never changes after the save: a provider with a new
issuer URL is a new source. The API audience must not be the client ID, so an
ID Token of the web login never passes as a `/v1` token (ADR 0146). An edit
that gives the source a new client ID turns the source off until a new test
login, and ends each of its sessions that can then no longer log in. An edit
that removes the client ID ends each session of the source, because no
back-channel logout can then reach it. The source stays on and checks `/v1`
tokens. The service refuses that edit when no administrator could log in
after it.

A new source that logs people in stays off and invitation only. **Test
login** sends you through the provider from your own session. It confirms the
source and makes no account, and the page then shows the group claim, `amr`
and `acr` of that login. Katra keeps these values only in your session. Each
administration page shows a banner while a new source waits for its test
login. Each new source is off at its save. A source that only checks `/v1`
tokens has no web login to test, so its switch puts it in use with no test
login.
Until then `/v1` refuses its tokens with `source-off`.

The switch turns on a confirmed source, or a source that only checks `/v1`
tokens. A source that logs people in turns
on only while no other one is on, so turn the passkey source off first. A
turn-off ends each session that came through the source and can no longer
log in; the sessions of a passkey administrator account stay. **Delete** asks
you to confirm, then deletes an OIDC source with its Principals and its
Invitations. Each session that came through the source ends, and an account
that it bound keeps its last role. The service refuses each change after
which no administrator can log in (ADR 0143).

- **Who can log in.** An open source gives a `member` account to each person
  at the first login. An invitation-only source admits a person only through
  an Invitation of that source, and refuses each other person with a plain
  page; the service stores nothing about that person (ADR 0137).
- **Group mapping.** A group claim and a role for each group value make the
  source open. Each login sets the role of the account from its groups, and
  binds the account to the source, so it logs in only through it. A token
  with no mapped group is refused. A login can take the role of the last
  administrator: the directory decides. That login writes its `role_changed`
  Audit Record marked for an alert and a `WARNING` line. A `KATRA_RECOVERY`
  setup then gives a new administrator (ADR 0138).
- **MFA rule.** The provider owns multi-factor authentication. An MFA rule
  names `amr` or `acr` and the values that count, and refuses an
  `administrator` login that does not meet it. The page saves a new rule only
  after a test login in your session that passes it. A session whose login
  does not meet the current rule of its source acts with the `member`
  permissions, also after a promotion or a stricter rule, and an
  administration page sends it to a new login (ADR 0139).
- **Client secret.** The store keeps the secret encrypted with AES-256-GCM
  under the secret key (ADR 0150). The page shows only that it is set and when
  it changed; an empty field on an edit keeps it. A secret that does not
  decrypt takes only its source out of use: the login page shows the source
  as not available, and the start writes an error line and an Audit Record.

Each request to a source, also the JWKS fetch of `/v1`, refuses a host that
resolves to a link-local or cloud metadata address, also inside a 6to4 or a
NAT64 IPv6 address, and each address of the local-use NAT64 prefix
`64:ff9b:1::/48`. A provider that resolves only to an address in
`64:ff9b:1::/48` does not work. Give it an IPv4 address or an address in
`64:ff9b::/96`. The request follows no redirect and uses only `https`. A
private address works (ADR 0140).

The service reads at most 1 MiB of an answer, and stops the read of the body
10 seconds after the start of the request. The time of the headers counts,
but the 10 seconds do not stop the read of the headers: each read of the
headers has only the timeout of one read, 5 seconds. One more read of the
body, of up to 5 seconds, can also pass the 10 seconds. The service asks for
an answer with no compression
(`Accept-Encoding: identity`) and refuses a compressed answer, so a provider
that sends gzip all the same does not work.

The login page shows each source that logs people in above the passkey
button. A login keeps its `state`, `nonce` and PKCE verifier in a login
record that works once for 10 minutes. Where the discovery document names a
UserInfo endpoint, each login reads it with the access token. A UserInfo
`sub` that is not the ID Token's `sub` refuses the login, and so does a
UserInfo request that fails. The account takes the name and the email of the
UserInfo answer, or of the ID Token where UserInfo gives none. A change that needs a recent login
sends an OIDC session through its provider with `prompt=login` and
`max_age=0`, and the service refuses an ID Token whose `auth_time` is absent
or more than 60 seconds older than the start of that login. A provider can log
a person in with no prompt while its own session lasts, so an OIDC login
counts as recent from the `auth_time` of its ID Token, and an ID Token with no
`auth_time` gives no recent login. "Log out" ends the Katra session only, and
the logged-out page links to the provider's logout where the provider has
one.

Give the provider the back-channel logout URI that the page shows for each
source, `<Public Origin>/logout/backchannel/<source ID>`. A logout token ends
only the sessions of that source with its `sid`, or with its `sub` where it
names no `sid`. A token with both ends the sessions that match both. The
route is the one write of the web app that needs no `Sec-Fetch-Site:
same-origin`, because the provider, not a page, sends it.

**Sessions** holds the idle timeout and the lifetime of a session of the web
app (see [The session timeouts](Configuration.md#the-session-timeouts)). They
are Deployment Settings. A changed value shows "Unsaved", "Was <old value>"
and Undo, and waits in the save bar. **Check and save** runs the check of a
Settings save, which writes nothing, and then the confirmation of each change
as old → new. The save writes the values and the revision, or writes nothing.
After a save, the message "Saved" shows at the bottom of the window.
A value that the process environment sets shows "Set by the environment" and
its variable, and the field is disabled. The section reads the settings rows,
so it works while the Deployment does not load.

## Your account

**Your account** in the side menu opens the page of your own account. It
lists your passkeys, at most 10, with the date of each add and last use, and
marks the passkey that started this session. Katra names a new passkey from
the browser and the system, "Phone" for a passkey on a phone, and "Security
key" for a USB or NFC key. "Rename" gives it your own name (#2425 D3).

"Add a passkey" registers a passkey on this device, and then opens its rename
with the name that Katra gave it. "Remove" asks you to confirm, then removes
one.
An add, a rename, a removal and an end of the other sessions each need a
login in the last 15 minutes. A
removal ends each session that the passkey started; the sessions of your
other passkeys stay. The service refuses the removal of a passkey after which
your account cannot log in, such as your only passkey. After an add or a
removal, the page offers to end your other sessions: "Keep them" or "End the
other sessions".

**Sessions** lists each session of your account with its browser label, such
as "Firefox on Windows", its login time and its last use, and marks this
session. "End" asks you to confirm, then ends one session. "End each other
session" asks you to confirm, then ends each session but this one. An
administrator also sees "End each session of the install". It asks you to
confirm, then ends each session but the administrator's own. Each end needs
a login in the last 15 minutes, and an end stops no job (ADR 0139).

Each administrator change also needs a login in the last 15 minutes (ADR
0139). A read needs none. A revoke of an Invitation, a Link Code or an API Key
needs none, so an administrator revokes a leaked credential at once. A stop
of another account's running analysis needs none, so an administrator stops
its paid model calls at once.

A page with a change that needs a recent login asks for it when it opens and
less than 5 minutes of the 15 remain: a prompt shows "Confirm your login".
The prompt shows also after a change that the service refused for an old
login, and the focus moves to its button. On the Settings, Frameworks and
Sign-in pages the prompt sits in the save dock at the bottom of the window.
On the other pages it sticks to the top of the window. So the prompt is in
view wherever you started the change. A click starts the passkey login; the
page never opens the passkey dialog by itself, because a browser can refuse a
dialog that no click started. The login offers only the passkeys of your
account. Where the device still answers with a passkey of another account,
the page shows a notice and keeps your session. The service accepts a confirm
only from the account of the session, and refuses a passkey or a provider
identity of another account.

A passkey confirm keeps the page as it is, and the page stays where you were.
Where the page can, it sends the refused change again; on the other pages you
send the change again. A session of an OIDC source confirms through its
provider, which then opens the same page again.

Five pages keep your place across the provider login: Settings, Frameworks,
Sign-in, Accounts and Teams, and the page of one account. Before such a page
goes to the provider, it keeps your place in the browser tab's session
storage: the unsaved changes, the scroll position, and whether a save was in
progress. The entry names the page and your account. When the provider opens
the page again, the page puts back the changes and scrolls to your place:

- On the Settings, Frameworks and Sign-in pages, a save from the save bar
  that was in progress starts again from its check. The confirmation shows,
  and nothing saves until you accept it.
- A change with no confirmation, such as an OIDC source, a Machine Account,
  an Invitation, a Team name, or the role and limits of an account, does not
  send by itself. The page puts back the typed values, and opens the dialog
  of the change again where the change has one. You send the change again.
- The page never keeps a typed key or secret: a vendor key, a client secret
  or a client file. Each such field is marked, and the page asks you to type
  it again. A save that waits for a key does not start by itself.
- The entries of the Settings and Frameworks pages also name the revision of
  the saved values. The entry of the Sign-in page names the revision of the
  session timeouts. Where that revision changed in the meantime, the page
  puts back nothing, also not the form of an OIDC source, and says that you
  must make the changes again. A change to an identity source does not stop
  the put-back.

Each open of the page removes its entries, so another account that opens the
page in the same browser tab gets nothing.

## The Audit page

**Audit** lists the Audit Records of the install, newest first. Only an
administrator sees the link and opens the page, through the permission
`audit.read` (ADRs 0145, 0149). Each request to the page, its list, its
export and its chain check writes an `audit_read` Audit Record before it
reads a record. A request whose record does not write gets no answer. The
"Changed by" text of the Settings page reads the records under the same rules.

With no filter in its URL, the list opens on the records of the last 24 hours.
The filters above it select a start time, an end time, an event, an outcome
(`allowed` or `refused`), an account ID and a record number. The page's URL
holds the filter in the same keys as `/audit/records`: `since`, `until`,
`event`, `outcome`, `account` and `record`, for example `/audit?record=42`.
The page opens with the filter of its URL in the form, and sends that query to
`/audit/records`, which checks a value of the URL as it checks a value of the
form. A new filter from the form replaces the URL, so a copy of the link opens
the same list. A record number filter shows that one record, with no default
start time, and a line above the list names it with a "Clear the filter" link.
A filter that no Audit Record matches shows only "No record matches the filter.",
and no table.
The "From" field shows the default start time, and the form does not send it,
so the server sets the default for each filter. The event filter lists the
events in groups by subject, such as "Sign-in and sessions", "Teams" and
"Audit Records". `EVENT_GROUPS` in `webapp/audit_page.py` gives the group of
each event, and `EVENT_LABELS` gives the label that the filter and the list
show for each event, such as "Login refused" for `login_refused`. The filter
sends the event name. A record of a Framework Restriction shows the display
name of its framework in the Target column. The list shows the newest 500
records of the filter, and a line says when the filter holds more. Each row
shows the record number and the start of its hash, the time, the event, the
outcome, the account as it was at the event, the client address, the target
and the detail. A record names the person by the name and the email that the
account had at the event.

**Export as JSON Lines** downloads each record of the filter, with no limit,
as one OCSF 1.10.0 event on each line. It is the same event that the service
writes to the log stream. Its product name is the name that the record
stores: the display name in force when the service wrote the record. So a
record from before a rename keeps the name before the rename. The
`unmapped` part of each event holds the record number, `prev_hash` and `hash`,
so another system can check the chain: each `hash` is the SHA-256 of the
`prev_hash` and the fields of the record, the product name included. The export ends at the newest record
when the request came, so a record written during the download is not in it.

**Check the chain** checks each record from the oldest one. Each record must
follow the record before it and hold its hash, and its own fields must give
its hash. The last record must be the head that the install held when the
check started. One check from the Audit page runs at a time in each web app
process: a second request while a check runs gets `409`. A break shows a
banner on each administration page that names the first broken record. A new
break, or a break that moved to another record, also writes an error line to
the log and an `audit_chain_broken` Audit Record. A break that stays at the
same record writes neither again.

The audit sweep runs the same check once each hour. The check of the sweep
only sets a break and never clears the banner. The banner stays until an
administrator clicks **Check the chain** and that check finds no break. The
service keeps running after a break: compare the records with the copy in
the log system.

The audit sweep finds the newest record that is older than
`KATRA_AUDIT_RETENTION_DAYS`, 365 days by default. It deletes that record and
each record with a lower number, and writes an `audit_swept` record that
holds the hash of the last deleted record. The chain check starts from that
record. See [Audit retention](HTTP-API.md#audit-retention).

## Teams and Frameworks

Each framework is open to every account. An administrator can restrict a
framework to an audience of Teams and accounts (ADR 0148).

The **Teams** tab of the Accounts and Teams page lists each Team with its
name, its first three members and the count of the others, and its
**Frameworks**: each framework whose audience holds the Team, with a link to
the section of that framework on the Frameworks page. "Create a Team" makes a
Team with no member. "Edit" opens the name of a Team in a field: Enter or
"Save the name" saves it, and Escape or "Cancel" closes it with no change.
"Add a member" opens a dialog with the members of the Team, each with
"Remove". A field in the dialog finds an account outside the Team by its
name, and shows at most 8 accounts, each with "Add". A Team can hold a person
and a Machine Account, and an account can be in more than one Team. A
Deployment holds at most 100 Teams (`MAX_TEAMS`), and a Team holds at most 500
accounts (`MAX_TEAM_MEMBERS`). The store refuses a make or an add that goes
over a limit. The form shows a refused make with the limit, and the dialog
shows a refused add with the limit. The dialog also shows a refused remove,
and the row of the Team shows a refused name.
"Delete
the Team" opens a dialog that lists each framework whose audience the delete
changes. The delete runs only when you confirm it. The accounts and their work
stay.

Each page shows a framework by the display name of its Framework Package,
such as "STRIDE" and "OWASP ASVS". The name holds no version. URLs, anchors, form
values, stored rows and the API keep the registry name, such as `stride`.
The analyst pages follow the same rule: the job form, the Analyses page, the
questions, the report, the Markdown export, the Controls page and the review
sitting. Each page reads the name from the data the server sends, which
`framework_display_name` gives. A search or a framework filter matches the
display name and the registry name. The CSV export keeps the registry name.

**Frameworks** (`/frameworks`) shows one section for each framework of the
registry. The "Carried" switch says whether the deployment carries the
framework. A framework that is not carried shows one line: no account can run
it. A carried framework shows "Who can run it": "Every account", or "Only some
Teams and accounts". The second choice shows the Teams and accounts that can
run it, each with a remove button, and a field that adds one. After these sections,
the page shows one for each **View Framework**, which is off at the start. Its section
says "see" in place of "run", because no job runs it. Where its folder does not load,
the section gives the reason. The page reads
the carried frameworks from the settings rows, so it also works while the
engine is empty. The path `/framework-access` also opens this page.

Each change on the Frameworks page waits in the save bar, with "Unsaved", the
saved value and Undo. "Check and save" runs a check that writes nothing, then
shows each change as old → new. After a save, the message "Saved" shows at
the bottom of the window. The save writes the carried frameworks and
each restriction in one transaction, or writes nothing (ADR 0171). A save that
changes the carried frameworks also needs the permission to change the
Settings, and it runs the check of a Settings save. The process environment
can set the carried frameworks: then the switches are locked and show the
variable.

Each change on the Teams tab and on the Frameworks page needs a login in the
last 15 minutes.

These rules apply:

- An account can run a restricted framework when the account, or one of its
  Teams, is in the audience. No entry denies.
- An administrator can run each framework that the install carries.
- An empty audience leaves the framework to administrators. A Team delete,
  an account delete and the removal of the last entry leave the framework
  restricted. Only a save of "Every account" opens it to every account again,
  and it deletes the audience.
- A member sees only the frameworks that the member can run, in the picker
  and in the Controls editor, with no note about the others. A submission
  that names another framework gets one `422`. Its message lists only the
  frameworks that the account can run, so a restricted framework reads as one
  that the install does not carry.
- With no framework open to the account, the form page says so and offers no
  submit.
- The check runs when a run starts. A running analysis finishes, and each
  stored analysis, report and Control stays with its Owner. An answer, a
  continue or an Amendment that starts a run gets the same `422` as a
  submission when the Owner of the analysis cannot run one of its
  frameworks. A save of answers, a draft and a correction still work.
- A restriction outlives its framework. A restriction of a framework that
  the install no longer carries stays, and it applies again when the
  framework comes back.

`/v1` uses the same check, so a Machine Account in a Team of the audience
can run the framework. The service writes an Audit Record for each change of
a Team, of its members, of an audience and for each removal of a
restriction.

## The Settings page

**Settings** shows each Deployment Setting in its section, in this order:
**Models and vendors**, **Analysis**, **Limits**, **Brand**, **Environment**
and **Diagram reader**. Each section has a heading and one lead sentence, and the
Settings menu opens each section. The search field filters the rows of all
sections, and it opens each closed panel that holds a match. It hides a group
heading with the rows of its group. The page serves
also when the engine does not build. On a new install, a note at the top of
Models and vendors gives the steps of the setup. After a failure, a banner
says what failed, as the diagnostic page does, and links to the place of the
repair.
The loader's message is in a closed disclosure. `SECTIONS` and `PARTS` in `webapp/settings_page.py` give the order
and the parts of each section, and each setting names its part. The module
docstring of `webapp/settings_page.py` names each file that makes the page.

- **Models and vendors** has one column for each tier, with the lines
  Vendor, Model and Thinking level. Below the tiers are the closed panel
  "Advanced sampling" and the switch "Require a certified configuration".
  The panel has one column for each tier, with the lines Temperature, Top p,
  Seed, Max output tokens, Constrain output and Structured output. Each line
  has the control that its loader allows: a choice of a closed set, a number
  field with the loader's range, or a switch. An empty field shows the value
  that applies after the save: the shipped value, or "Model default"
  ("None" for the seed, "Fits the model" for the output tokens) where the
  shipped file sets none. A save of an empty field removes the value that
  this page saved. While "Require a certified configuration" is on, with the
  unsaved changes applied, and a row of the panel has the "uncertified" note,
  the panel warns that the service withholds the report of each uncertified
  run. Below the switch, the section shows one
  card for each vendor that a tier or a node override uses, with the unsaved
  changes applied. A card appears and goes away at once when a change of a
  tier or an override changes its vendor. The heading of a card names the
  vendor by its display name, and the card says "used by the <tier>" or "a
  node override". The rows of a card drop the vendor name from their labels,
  such as "Project" for the Vertex AI project. The search, the save bar and
  each error keep the full label, such as "Vertex AI project". A vendor in
  the `iam` mode shows its login command in a "Credentials" row, with a
  Copy button. The foot of each card has a "Test connection" button, and
  its help line says "The test uses the saved settings and runs no model."
  Below the cards, the closed panel "Advanced: node overrides" holds review
  independence and the model of each LLM node. Its summary says how many
  nodes have an override, and the review independence.
- **Test connection** sends one request to the vendor, and one request for
  each model that a tier or an override selects on the vendor, with the saved
  credentials, never the unsaved changes. No request runs a model.
  - Anthropic, OpenAI and Gemini list their models. Amazon Bedrock lists its
    foundation models. OpenRouter gives the facts of the key.
  - For each selected model, Anthropic, OpenAI and Gemini get the model.
    OpenRouter lists the endpoints of the model. Amazon Bedrock gets the
    inference profile of a scoped ID, such as `us.anthropic.…`, or else the
    foundation model. Vertex AI counts the tokens of one word with a Gemini
    model at the saved location, because its global model entry stays after
    Vertex AI retires the model. A Claude model on Vertex AI gets no model
    request, because Google's Claude token count names no model in its URL. A `404` names the model that the vendor does not serve.
    Anthropic keeps a retired model in its list, so the test reads the
    `lifecycle` of the answer, and `retired` names the model too.
  - In the `iam` mode the test reads the login chain of the platform. Vertex
    AI reads Google's Application Default Credentials. It lists the models of
    the saved project and location, on the host that a run uses.
  - Amazon Bedrock in the `iam` mode reads the standard AWS chain: an attached
    role, `AWS_PROFILE` or SSO. It lists the foundation models of the saved
    region.
  - The app reads a login chain only when an administrator presses the
    button. A save or a check never reads it.
  - The words below the button say what the test found, and then what to do.
    A key vendor gives one result for 401 and another for 403. A login can
    find no credentials, expire, or get a refusal. The vendor can refuse the
    permission. The saved project, location or region can be wrong. The login
    library can fail to load. The app can fail to reach the vendor. The
    vendor can take more than 5 seconds, or give another error. The vendor
    may not serve a selected model: the words name the model and tell you to
    choose another model on the Settings page.
  - A login result shows the login command of the vendor: `gcloud auth
    application-default login` or `aws sso login`.
  - A test that works also warns about each tier or override on the vendor
    whose model writes fewer output tokens than the target of that tier (see
    [Configuration](Configuration.md#sampling)). The warning names the model,
    its output ceiling, the tier or the override, and the target. It says that
    a large description can stop with `truncated` on this model. A cap that
    the config states gives no warning, and a model with no known ceiling
    gives none. The route `POST /settings/vendors/<vendor>/test` puts each
    warning in the `warnings` list of its answer.
  - The page never shows the vendor's answer, a key, a token, an account, an
    ARN or a credential path. The log holds the status code or the type of
    the error. For a login error, the log also holds the message of the login
    library.
  - Under `KATRA_OFFLINE`, or while the process sets a variable that the
    service does not read, the test sends no request and says so.
  - Each test writes a `vendor_access_tested` Audit Record, which names the
    model where a model request gave the result. One account can run 10
    tests in a minute.
- **Analysis** holds the optional passes. Its lead links to the Frameworks
  page, which holds the carried frameworks.
- **Limits** puts each limit under the scope that it bounds. "Size of one
  job" holds the max source size and the max sources. "Storage for each
  owner" holds the max owner files and the max controls. "Throughput" holds
  the budget window, which is the window of each "per window" limit. "Each
  owner" holds the max active jobs, the max jobs per window and the max
  tokens per window. A Limit Override can replace these three for one
  account. "All owners" holds the install running jobs and the global max
  tokens per window. The closed panel "Retries and timeouts" holds the
  attempts, the timeout of one call, the job deadline, the deadline
  allowance for each wave and the retry budget ratio. A number field shows
  its unit, such as "bytes" or "ms", inside the field.
- **Brand** holds the display name and the logo of the deployment. The name
  takes at most 40 characters: letters, marks, digits, spaces and the
  punctuation `-_.,:;!?()+/'@#`. A mark must follow a letter or a digit, with
  at most two after each one, and a name holds at least one letter or digit.
  The name holds no control, formatting or emoji character, and no character
  that draws nothing, such as a Hangul filler.
  The page trims the spaces at the ends, and an empty name means "Katra".
  `KATRA_BRAND_NAME` in the process environment sets the name too. The logo
  row shows the saved logo, a file field and "Restore the default". The logo
  must be a PNG, WebP or JPEG file of at most 256 KB, at most 512 × 512 px and
  at least 64 px tall. The page refuses a larger file at once. The check of
  the save refuses each other file on the row, with the rule. The page cannot
  show an unsaved file, so the row shows its name until the save. The server
  decodes the file with the image decoder in its sandbox and stores the
  decoded PNG, never the uploaded file. `/brand/logo` serves the stored PNG
  to any caller, as `image/png` with `nosniff`,
  `Content-Security-Policy: default-src 'none'`, and an ETag of its SHA-256.
  `_stated_name` in `src/katra/brand.py` is the one reader of the name, and
  `read_logo` is the one reader of the logo. `read_brand` calls both, and the
  cell holds its result. The writer of each Audit Record reads the name
  through `brand_name`, which calls `_stated_name` too.
  Each page shows the name in place of "Katra": the page titles, the
  sidebar link home, the login and sign-in pages, the not-ready and
  diagnostic pages, the banners and the help text. A template writes
  `<!--brand-->`, and `render` in `webapp/page.py` fills it with the escaped
  name of the cell. The sidebar link takes the name in `shown`. Each page puts
  the name in the `data-brand` attribute of its `<body>`, and a page script
  reads it with `brandName()`, never from a constant. A refusal that the
  server sends as JSON names no product. The lint
  `test_no_page_text_spells_the_product_name` refuses "Katra" in a template, a
  page script and a string of the service's Python. It names each string that
  is not page text in `PRODUCT_NAME_SITES`. A page with no `data-brand` raises
  at `brandName()`.
  Each log line that the app writes names the display name in its `service`
  field. A line that `uvicorn` writes before the app starts holds `Katra`.
  Each Audit
  Record stores the display name in force at its write, and its audit line
  names that name as the OCSF product
  ([the HTTP API guide](HTTP-API.md#logs)). A change of the name in force
  writes a `brand_changed` Audit Record ("Brand name changed") with the name
  before and after. A save of the page writes it with the administrator as
  the actor. A start with another `KATRA_BRAND_NAME` in the process
  environment writes it with the service as the actor.
  A new passkey takes the display name as the name of its relying party, so
  the passkey dialog and the password manager show it. The RP ID stays the
  host of the Public Origin, so a rename does not change it and each passkey
  still logs in. An existing passkey keeps the name that its password manager
  stored at its registration.
  The sidebar link home shows the logo in place of the stack icon. The logo
  is 32 px tall and keeps its ratio. The stylesheet caps its width at 120 px,
  or 44 px in the folded sidebar, and the image then shrinks inside its box.
  Its `alt` is the display name. With no logo, the link shows the stack icon.
  Where a logo is set, each page links two tab icons: `/brand/icon-32` as
  `rel="icon"` and `/brand/icon-180` as `rel="apple-touch-icon"`. The image
  decoder makes each icon in its sandbox from the stored PNG: it fits the logo
  in a transparent square and centres it. The app keeps the icons of the
  current logo, so the decoder runs once for each logo and side. The icon
  routes answer with the headers of `/brand/logo`, and the ETag of an icon is
  the SHA-256 of the icon. A route answers 404 where no logo is set or the
  decoder makes no icon. Each URL of the logo and the icons holds
  the start of the logo digest in `?v=`, because a browser keeps a tab icon by
  its URL apart from the HTTP cache. With no logo, a page links no icon.
- **Environment** lists the job storage settings under "Storage" and the
  network settings under "Network". Only the process environment sets them,
  so the page only shows them, and a change takes effect after a restart.
  Where a setting of a group is not set, one line under the group lists each
  one.
- **Diagram reader** holds no setting. It shows the limits of the sandbox
  that the diagram reader runs under on this host, as one line that the start
  log also writes. Where the host refuses the limits, the line says that the
  diagram reader does not run (ADR 0165).

A change to some settings moves the Execution Identity of a run: the vendor,
the model and the sampling of a tier, the vendor and the model of a node
override, and each optional pass. The row of such a setting has the note "The
newest run was certified for this setting. A change can make runs uncertified
until a sweep blesses the new fingerprints." only while the newest completed
job was certified for the part that the setting changes:

- a tier vendor or model row: the tier's binding;
- a tier sampling row: the tier's binding, or the binding of a node override
  that uses the tier's sampling. A node override with no sampling of its own
  uses its tier's sampling, so a change to the tier's sampling also changes
  the runs of that override. An override with its own sampling does not make
  the tier's sampling rows warn;
- a node override row: the binding that the node runs on now, where the job's
  frameworks hold the node;
- a pass switch: the whole run, where the pass changes the graph of that job's
  frameworks. The capability reader changes it only for a framework that reads
  capabilities.

With no completed job, or with a newest completed job that was not certified
for that part, no row, no Models note and no confirmation shows the note. A
newest completed job with no certification was not certified, so it shows no
note, also when an older job has a certification. The note shows only to a
role that can read the job of each owner (`work.read_any`).

Each page shows a vendor by its display name, such as "OpenAI" and "Amazon
Bedrock", from the `display_name` field of its row in `VENDORS`. A vendor
choice shows the display name and sends the registry name, such as `openai`.
The search of the Settings page matches the display name and the registry
name.

Each on/off setting is a switch with the word "On" or "Off" beside it. A line
under each value says where the value comes from, when that matters:

| Line | When it shows |
| --- | --- |
| "Unsaved", "Was <old value>" and Undo | The value has an unsaved change. Undo removes the change. |
| "Set by the environment" and the variable | A variable of the process sets the value. The field is disabled: unset the variable to change the value on the page. |
| "Shipped: <value>" and "Reset to shipped" | A settings row of the job store sets the value, and a shipped TOML file holds a value too. |
| "Refused" and the loader's message | The loader refuses the TOML file or its path. |
| "Default" | A switch that no source sets shows the value that applies. |

A value from a shipped TOML file or from a default has no line.

A value that a save of the page sets also shows "Changed by <account>, <date>"
under its name. The page takes the account and the date from the newest
`settings_changed` Audit Record that names the variable of the row, and the
text links to that one record on the Audit page (`/audit?record=<number>`).
The page reads the newest 500 of these records, in one read for each load of
the page. Only a caller whose role holds
`audit.read` gets the text, and the read writes an `audit_read` Audit Record
first, as a read of the Audit page does. A value that the process
environment, a file or a default sets shows no "Changed by".

The page shows only the rows that a loader reads now. The vendor rows follow
the vendor of each tier and that vendor's credential mode, with the unsaved
changes applied, so one save sets a tier and its key. The job storage rows
follow the selected job store, object store, object credential mode and
database. The TLS key file shows only when a certificate file or a key file is
set.

The lines Thinking level, Temperature, Top p and Seed of a tier follow each
model that uses the tier's sampling, with the unsaved changes applied. These
models are the tier's model and the model of each node override on the tier.
An override that the sampling file gives a block of its own does not count. A
line shows its field only where each of these models takes the value.
Otherwise the line says "This model takes no temperature." or names the node
whose model takes none. The thinking line offers "Model default", `low`,
`medium` and `high`; the first choice removes a saved level. For a tier model
that the list does not hold, the thinking line says that the save checks the
model.

A model that takes only one value, such as a temperature of 1 alone, does not
take the param, so the line hides its field. The line then says "This model
takes only temperature 1." or names the node. A saved value equal to that one
value keeps its field with that note and no error, because the save takes it.
A model that the list does not hold shows the field, and the save checks it.
Each other saved value that a model does not take keeps its field, with an
error and a "Clear" button, until the value goes. Max output tokens, Constrain
output and Structured output always show. `katra.model_gate.takes_param`
decides each listed model, and `katra.model_gate.only_value` gives the one
value. The save runs the same checks.

A change of a sampling setting can make runs uncertified until a sweep blesses
the new fingerprints. A save checks each sampling value with the sampling loader, and a value
that the loader refuses shows on its row. The save then builds each model
with its sampling. Where a model refuses a sampling value, the refusal shows
on the row of that value: the tier's sampling field, or the tier's model row
for a value that the page does not offer. A refusal of a node override's
sampling shows on the model row of that node.

The node panel starts with review independence: a choice of `shared`,
`distinct_model` and `distinct_source_vendor`. Then it has one line for each
LLM node, with:

- the node key, such as `critic/stride`;
- "Runs on": its tier, such as "Strong tier", or "An override";
- the vendor and the model that the node runs on, with the unsaved changes
  applied.

"An override" starts on the vendor and the model of the tier, where the tier
has a pair, and shows a vendor choice and a model field. A node runs on an
override where its vendor has a value. A choice of the tier removes the override
that this page saved. An override whose vendor the process environment or the
model tier file sets stays an override, and the page can change only its vendor and
its model. A `recritic/<framework>` line says that it follows
`critic/<framework>` and has no control, because the re-ask always runs on the
model of its critic. A lane key, `analyze/<framework>/<lane>`, has a line only
when the model tier file gives it an override, and the page only shows it. The
panel names that file. When the loader refuses the file, the panel shows its
message in place of the lane lines.

A save runs the loader, so its review-independence check refuses a critic that
sits too close to its analysis. The loader gives each breach as data: the
framework, the analysis node, the critic and what the two share. The row of
review independence shows one short line for each framework, such as
"analyze/stride and critic/stride run on one model. Give critic/stride an
override, or set review independence to shared.", and the panel opens. The
loader's full message stays in the answer of the save and on the command
line. A save that gives the critic of each such framework another model
passes (ADR 0170).

When each refusal of a save sits on a row, the save-error box says only that
the save failed and how many rows to fix, with a link to the first row. A
refusal with no row shows in the box in full.

The page can tell whether a model takes a thinking level, but not which levels
it takes: the pinned litellm checks the parameter and not its value. A save of a
level on a model that takes none is refused on the tier's thinking row, or on
the model row of the node override whose model takes none.

A key never shows. A saved key shows "Key saved" and a "Replace the key"
button, which opens an empty key field. The page never opens a key file or
decrypts a key. A
value that holds a password in a URL is not shown.

The model field of each tier suggests the models that the pinned litellm map
lists for the vendor of the tier. A model that the map does not list shows a
note. The note is not a refusal: the map lags each new model.

Each text field that is not a key shows an example value that its loader
accepts, such as "e.g. global". A field that no value passes shows "Not
set", for example the upstreams of a vendor that routes to one provider.
The Vertex AI location field also suggests `global`, `us` and `eu`, and
takes any other location.

A stored setting that this version does not read shows with its key. The
engine does not build with such a row, so the banner also names it. The row of
a [retired experiment flag](Configuration.md#optional-passes) is the one
exception: the engine ignores it. "Remove the setting" adds the removal of a
row to the unsaved changes.

When no loaded secret key matches the stored key ID, the banner says so and
offers the reset of the lost secrets. It lists what the reset
clears: each stored vendor key and each client secret of an identity source.
Type `reset the secrets` and press "Reset the lost secrets". The reset needs a
login in the last 15 minutes, and it writes an Audit Record.
[Configuration](Configuration.md#the-secret-key) describes the key.

To take screenshots of the sections, run this command with the `browser`
group of [Browser tests](#browser-tests):

```bash
uv run --group browser python -m tests.settings_screenshots <folder> --open
```

It serves the app as the browser tests do and writes one PNG for each section
at 1280 px and 390 px, as `<section>-<width>.png`. `--section` and `--width`
choose other sections and widths, `--row VAR=value` adds a settings row, and
`--open` opens each closed panel. The docstring of
`tests/settings_screenshots.py` gives each option.

### A save

Change a value, and the save bar shows at the bottom of the window. It names
each unsaved change as a link to its row, and the Settings menu shows the count
of unsaved changes of each section. The bar shows only while a change waits.
After a save, the message "Saved" shows at the bottom of the window. A row
that a link or the focus reaches stops above the bar and the message.
"Discard" drops each change. "Reset to shipped" on a value from this page
deletes its row, so the shipped value applies again. A value from the process
environment cannot change here: unset the variable first.

A save needs a login in the last 15 minutes. After a refusal for an old
login, "Confirm your login" confirms with a passkey and sends the save again,
so the unsaved changes stay. A session of an OIDC source confirms through its
provider, which opens the page again without the unsaved changes.

A key field only writes. Type a key to save it, or to replace the saved key. The
save bar names the key setting and never the key.

"Check and save" first sends the changes to the check
(`POST /settings/check`), which writes nothing. The server checks each value
against the value rule, and each key against the rule of a secret
([File permissions](Configuration.md#file-permissions)). Then it builds a test
Deployment from the new settings with the loaders that the startup uses. No
check calls a provider. The check refuses a key for a vendor that no tier and
no override uses after the save, on the row of the key. When a check fails, the app changes nothing, and the page lists one
message for each refusal. A message names the setting and the rule, and never
repeats the value.

When the check passes, a confirmation lists each change with its value now and
its value after the save. A key and the logo show only "saved", "replaced" or
"deleted". The confirmation says that the changes save together, or none of
them saves.
The server computes the effects of the changes, and the confirmation shows
only those effects:

- A change to a setting whose row has the "uncertified" note shows that note
  beside it.
- Each stored key that the save deletes shows with its reason and a box to
  tick. "Save and delete" stays off until you tick each box. You cannot undo
  the deletion of a key.

No setting of the page needs a restart, so no change shows that effect.
"Cancel" or Escape closes the confirmation, writes nothing and gives the focus
back to "Check and save". The save sends the same changes as the check, and
names each key that you confirmed. The server refuses a save that does not
name exactly the keys that it deletes.

The save runs the check again. When it passes, the app encrypts each new key
under the secret key, and
writes the changed rows, the next revision and an Audit Record in one
transaction. The new settings apply at once, with no restart. After the save:

- The next analysis runs on the new settings. An analysis that runs at the save
  finishes on the settings that started it.
- A change to the carried frameworks refuses a later answer to a paused analysis
  that selected a removed framework, with a message that names it.
- A change to `require_certified` or to a tier changes whether an older report
  shows, as a restart does.
- A save that leaves no tier and no override on a vendor deletes the stored key
  of that vendor, after you confirm the deletion.

The Audit Record holds the value before and after the save of each setting
that the page shows, and only "set", "replaced" or "removed" for a key and for
the logo (`brand.logo`). Each save writes one log line that names the changed
settings and no value. The first saved key of an install makes the secret key
([Configuration](Configuration.md#the-secret-key)).

The page loads with the settings revision. The server refuses a save from a
tab that loaded before another save, and the message tells you to reload the
page. So a save never writes over a change that it did not see.

## Its limits, which are the point

- **Loopback by default.** The app binds `127.0.0.1:8000`, and its Public
  Origin is `http://localhost:8000`. To serve a network, set the
  [network settings](Configuration.md#network-settings) in the process
  environment. Each route needs a Session, which a passkey login starts. A
  program uses [`/v1`](HTTP-API.md).
- **A running-job limit for each account.** A submission of an account that
  already runs or queues `max_active_jobs` runs, from the web app and `/v1`
  together, is refused with a message rather than queued. A Limit Override
  can change the number for one account.
- **A running-job limit for the install.** When the running runs and the
  waiting runs of the web app and `/v1` together fill the
  `install_running_jobs` places, a new run waits in a queue. The page shows it
  as "Waiting for a free place", and it starts when a place is free. The page
  names no other account
  ([ADR 0142](adr/0142-the-install-limit-queues-a-job-and-the-account-limit-refuses-it.md)).
- **At most 20 runs for each account.** The app holds at most 20 jobs of each
  account that the web app started, and it deletes the oldest finished job of
  that account first. A job that `/v1` started does not count. A Limit
  Override can change the number for one account. A
  job the app cannot read has finished. A job that waits for your answers is
  never deleted. When every held job waits
  for answers, a new submission is refused until you answer or continue one.
  A refused submission deletes nothing.
  A deleted job leaves the usage row the store's admission reads
  ([ADR 0066](adr/0066-a-deleted-job-leaves-a-usage-row.md)).
- **No accounts.** If you want the JSON, take it from the
  engine directly; [`examples/embed.py`](../examples/embed.py) is four lines from
  `report.model_dump_json()`.

## Where the runs are kept

The app keeps its runs in a job store. It reads the store settings of the
[`/v1` service](HTTP-API.md#job-storage) and builds the store as the service
does, with one difference: where a store setting is unset, the app gives a
default. With no store setting, the app keeps its runs in SQLite and a file
root in its data directory, `$XDG_DATA_HOME/katra`, or
`~/.local/share/katra` where `XDG_DATA_HOME` is unset
([ADR 0111](adr/0111-the-first-run-app-keeps-its-runs-in-sqlite-by-default.md)):

| Setting | Default |
| --- | --- |
| `KATRA_JOB_STORE` | `sql` |
| `KATRA_DATABASE_URL` | `sqlite+aiosqlite:///` and the data directory, then `/jobs.db` |
| `KATRA_OBJECT_STORE` | `filesystem` |
| `KATRA_OBJECT_ROOT` | the data directory, then `/objects` |

A default applies only where the selected rows read it. So with
`KATRA_JOB_STORE=memory`, the app gives no database or object setting, and
with `KATRA_OBJECT_STORE=s3`, it gives no object root. The Settings page
shows each default value, and a change there takes effect at the next start.

So a first run needs no setting and no command, and a restart keeps every
run. The `web` dependency group carries the `sql` extra, so `uv run` installs
the SQLite packages with the app. The app makes the data directory and the
object root with mode `0700` where they do not exist. It makes the database
file with mode `0600`, and migrates it itself
([ADR 0110](adr/0110-the-first-run-app-migrates-a-sqlite-job-store.md)).
Where the file is at an older revision, the app migrates it to the latest one
and logs one line that names the two revisions. A file at a revision that
this app does not know stops the startup. A data directory or a root that a
group or others can open also stops the startup. The app does not change its
mode.

To keep nothing past the process, select the `memory` store on the Settings
page. It is the `sql` store on a SQLite database and an object root in a new
private temporary directory, which the process removes when it exits, so it
needs the `sql` extra. A restart then loses every run, account and Session.
A PostgreSQL database still needs
[the migration step](HTTP-API.md#the-migration-step) before the app starts.

An unusable setting stops the startup, and the app does not fall back to
another store. At startup, the app logs the store class it built.

The app starts in the order of [the service](HTTP-API.md#the-startup), and a
failed step stops the startup. The differences are the store defaults at the
first step, and the private directories and the SQLite migration before the
store is built. The app builds the store and runs these steps before it builds
the engine, so they also run when the app serves the diagnostic page. The
restart scan fails each run that was running at the last stop, and the run
shows a message that names the restart. Submit that run again. The scan
assumes that one instance serves the store (ADR 0154), so it also fails the
running jobs of the other app. After the engine builds, the app gives each
free place to the oldest queued run that it submitted. Where an older `/v1`
job waits, the app leaves the place to `/v1` for up to 15 seconds and one
claim interval of 5 seconds, and `/v1` normally starts its job at its next
claim. While `/v1` does not run, this wait comes back after each pass-over of
15 seconds. To end this cost, start `/v1`, or disable the account of the
queued `/v1` job: a disable fails the job. A queued run that the engine
cannot run, or whose sources are missing, changed or do not read, fails with
a message that tells you to submit it again.

After a restart over a `sql` store, the list of analyses shows the runs from
before the restart. Each report opens, and your drafts, saved answers and
corrections stay. A run that waits for your answers can be answered.

The bound of 20 runs applies to each account. The app chooses the runs to delete
before it admits a new run, and it deletes them after the admission. A chosen
run that changes in that time stays, and the app then holds one run over the
bound. Each delete writes one log line with the cause `workspace`.

## How the report page is rendered

`webapp/report_view.html` is a self-contained renderer for the
[report schema](Report-Schema.md) — inline CSS and JS, no build step, no
dependencies. The app reads it, substitutes your run's JSON into its
`<script type="application/json" id="report">` block, and serves the result.

The page sits in the workspace layout: it carries the workspace styles, the
sidebar, and the **Description** and **Reports** tabs of the report's analysis.
**Description** opens the analysis at its description, and **Reports** opens
the list of its reports.

It holds no report of its own, so opening it from disk shows nothing. It is a
template belonging to this app, not a sample to look at.

An agent writes an element ID in backticks, because that is how the prompt hands
it over. The page reads a pair of backticks around a non-empty span as a `code`
element and renders no other Markdown, so a description names
`flow:process:web-api>store:orders>write` in the same face the element table does. A quote is
excluded: its text is the submitter's own words, and a backtick among them is one
of those words.

## How the pages are protected

Two rules, held over every page rather than only the report page.

**Untrusted text reaches the DOM as text.** Every value the submitter can
influence renders as `textContent` or as a constructed node, never by assigning
a string of markup. That includes the form page, which is not obvious: a source
label and a validator message both travel back to it over SSE, and neither is
escaped for markup on the way. There is no escape helper on any page, which is
what makes forgetting one impossible rather than merely unlikely.

**An uploaded transcript or diagram reaches the server as text, never as a
file.** The form page reads the file in the browser. It refuses a file larger
than the deployment's `max_source_bytes` before it reads a byte, then refuses
bytes that are not strict UTF-8, then refuses any control character other than
a tab or a line break. The file's extension finds its row in the format
table, `katra.sources.FORMATS`, which the server renders into the
page with the `accept` value of the file field. A file with no row is refused,
and the upload takes the row's default kind: a `.txt`, `.vtt` or `.srt` file is
a `transcript`, and a `.mmd` or `.mermaid` file is a `diagram` (ADR 0120).
`POST /analyze` receives the text as a source in its JSON body, the same shape
as a pasted description, so no route parses a file, a file name or a content
type. The server renders the words of each refusal that it also makes into the
page, so the page and the server word a refusal in one way.

**Each write route reads its body through one reader,** `json_body` in
`webapp/page.py`. It refuses a media type other than `application/json` with
`415`. It refuses a body over the route's limit with `413`, and it stops the
read at the first byte over the limit. The limit is `MAX_SAVE_BYTES` for the
two Settings routes. The two Control save routes use `max_control_body_bytes`.
It takes each field of a Control at its bound in 4-byte characters, and it
doubles that, as the job guard does. So
the routes accept each Control that the rules accept. Each other route is a job route, and it reads its
body through `_job_body`. There the limit is twice the deployment's
`max_source_bytes`, the guard that `/v1` also applies. It refuses a body
that does not arrive in `body_seconds` of the route's limit with `408`.
`body_seconds` in `katra/api.py` gives 10 seconds, plus 1 second for each
32 KiB of the limit, and `/v1` applies the same rule to its guard. It refuses
with `413` a body of more than 200,000 JSON strings, lists, objects and
commas, and a body with more than 200 keys in one JSON object or more than
20,000 in all, before a route reads it, as `/v1` does. It refuses with `400` a
text that holds a surrogate code point.

**Every page carries a strict nonce CSP,** `default-src 'none'` with a fresh
per-response nonce on each inline block and no `'unsafe-inline'` anywhere. A
page declares what it does as a `Grants` in `webapp/page.py`, and its policy
follows from that declaration; a page that declares nothing is granted nothing.
Each policy grants only what its own page does:

| Page | Grants beyond `default-src 'none'` |
| --- | --- |
| Report | `script-src`/`style-src` nonce, plus `connect-src 'self'` for `/answer/{run}`, `/correct/{run}` and `/add-framework/{run}`. It loads nothing. |
| Form | the same, for `/example`, `/analyze`, `/answer/{run}`, `/amend/{run}`, `/events/{run}`, `/workspace/runs`, `/workspace/files`, `/workspace/readings` and `/workspace/controls`, and `img-src 'self'` for the PNG of a Files image. No `data:` or `blob:` image: the thumbnail of a direct upload is a canvas. |
| Diagnostic | `style-src` nonce only — it runs no script, so it is granted none. |
| Settings | `script-src`/`style-src` nonce, plus `connect-src 'self'` for `/settings`, `/settings/check` and `/settings/secrets`. It draws its table from the data in the page. |
| Files | `script-src`/`style-src` nonce, plus `connect-src 'self'` for `/workspace/files`. |
| Review of a reading | `script-src`/`style-src` nonce, `connect-src 'self'` for `/workspace/files/{file_id}/readings`, and `img-src 'self'` for the PNG of the image. No `data:` or `blob:` image. |
| Controls | `script-src`/`style-src` nonce, plus `connect-src 'self'` for `/workspace/controls`. |

`base-uri` and `form-action` are `'none'` everywhere; the form posts through
fetch, so a navigation away from it would be something going wrong. A page and
its policy are built together and served together, so serving one without the
other is not something the code can express.

Every response also carries `X-Content-Type-Options: nosniff` and
`Referrer-Policy: no-referrer` — those are per response rather than per page,
which is why they are not part of the CSP.

The bind is the first of these and not the whole of them: a page you visit can reach the address of the app, and DNS rebinding is how it tries. Three controls stop it, and each refuses something the others do not — the `Host` check refuses a rebound name, the `Sec-Fetch-Site` check refuses a write that did not come from this page, and `frame-ancestors 'none'` refuses a page that would frame this one to borrow its origin. `webapp.login.HostCheck` holds the `Host` check, which accepts only the host of the Public Origin. `webapp/page.py` holds the other two.

## Grouped workspace

Use **New analysis** to enter a name and a system description. The framework
picker is generated from installed packages, including their declared options.
It offers only the frameworks that your account can run (ADR 0148).
Frameworks start unselected; questions are enabled by default. Read **How questions work** on the description page before preparing an analysis. Each question group starts collapsed. Click its heading,
or its link in the group index, to open it. The group index jumps to a group without
changing its answers or the engine's question order. Shared answers, row
exceptions, earlier answers, skipped questions and follow-up rules use the
existing answer service.

The sidebar holds one menu. For an administrator, **Settings** is the last
entry, under **Files**, **Controls** and **Your account**. A member sees no
Settings entry (ADR 0149).

Each administration page shows the Settings menu at the left of its content.
The menu has three groups. **Deployment** holds one entry for each section
of the Settings page and the Frameworks page: **Models and vendors**,
**Analysis**, **Frameworks**, **Limits**, **Brand**, **Environment** and
**Diagram reader**.
**People and access** holds **Accounts and Teams** and **Sign-in**. The page
of one account marks **Accounts and Teams**.
**Records** holds **Audit**. The menu marks the page that is open. On the
Settings page it marks the section in view, and it shows the count of unsaved
changes of each section. The sidebar marks Settings. On a narrow screen the
menu is above the content. `ADMIN_MENU` in `webapp/admin_pages.py` holds the
menu. It takes the Deployment entries from `SECTIONS`, and `_PAGE_AFTER`
puts the Frameworks entry after Analysis.

An administration page asks before you leave it with unsaved changes. The
unsaved changes are the changed rows and removals of the Settings page, the
name of a new Team, a changed Team name, a changed role or limit on the page of
one account, each changed switch and restriction of the Frameworks page, each
changed session timeout of the Sign-in page, and the changed fields of an open
form: an OIDC source with its "Logs people in" switch, an Invitation or a
Machine Account.
While a change waits, a link to another page of the app and "Log out" open the
confirmation "Leave this page?" with "Stay" and "Leave". "Stay" keeps the page
and gives the focus back to the link. A reload, a closed tab or a link out of
the app shows the browser's own warning. A link that only scrolls the page,
such as a section of the Settings menu or a change in the save bar, never asks.
After a save or a discard, a link leaves at once.
`webapp/static/leave_guard.js` holds the rule, and each page gives it the count
of its unsaved changes.

"Log out" and the theme switch are at
the foot of the sidebar on each page. The switch has two buttons, "Light
theme" and "Dark theme", and the button of the theme the page shows is
pressed. The browser keeps the choice, and each page sets it before it draws.
With no choice, each page follows the system setting. The sidebar stays in
view as the page scrolls.

**Description**, **Questions** and **Reports** belong to the same analysis.
Use **Analyses** to reopen a paused analysis or review its retained reports.
Reopening a running analysis polls a read-only snapshot, leaving its original
progress stream alone. An account may hold at most 8 progress streams open at
once. The app refuses one more with `429` and a message that gives the count,
and the page then polls the snapshot of the analysis instead. A broken stream
also makes the page poll the snapshot. An analysis that the app cannot read, because another
schema version stored it or a stored value is one the app no longer lists,
stays in the list. A run whose stored value the app no longer lists shows as
**Cannot be read**. Its pages return `409` and ask you to submit it again. Names are limited to 200 characters on one line.

The list shows each analysis's name, creation date and status, and can be
sorted by name or date. The search box filters the list by the shown name, the
system name and the frameworks.
The status and framework selects filter it more.

- **Rename** gives the analysis a title. The list shows the title in place of
  the system name, and a blank title shows the system name again. The report
  keeps the system name that you submitted
  ([ADR 0106](adr/0106-a-workspace-title-is-the-workspaces-own-name-and-the-report-keeps-its-system-name.md)).
- **Stop** shows on an analysis that is in progress, and the progress panel
  shows **Stop analysis**. Each asks you to confirm. A stop ends the run at once, and the analysis shows
  **Stopped**. The run makes no report, and the tokens it used stay counted.
  A stopped follow-up gives its questions back to the paused run, so you can
  answer them again. A run that ends before the stop reaches it ends as it
  ran
  ([ADR 0109](adr/0109-a-person-can-stop-a-run-and-the-job-ends-stopped.md)).
- **Delete** removes the analysis with each of its reports, after you
  confirm. You cannot delete an analysis while it runs. Stop it first. If an answer in
  another tab starts a job of the analysis during the delete, the delete
  stops with the same message and says how many of its jobs it deleted
  first. The analysis stays in the list
  ([ADR 0107](adr/0107-a-delete-keeps-a-job-whose-child-is-in-flight.md)).
  The app keeps a usage
  row for each deleted job, so a delete does not reset the usage limits
  ([ADR 0066](adr/0066-a-deleted-job-leaves-a-usage-row.md)).
- Select analyses with the checkboxes, then use **Delete selected**. The
  checkbox in the header selects each analysis that the filters show. The page
  lists each analysis that it could not delete, with the reason.

The bound of 20 runs for each account still applies. With the `memory` store,
a restart clears everything; with a `sql` store, the analyses stay
([Where the runs are kept](#where-the-runs-are-kept)). The UI writes no answers
to browser storage. When a Session ends, the analysis page keeps the typed name
and description in the tab, with the account ID, until a new login of the same
account. Each request reads the Session and the Account, and one route table
and one check decide each access (ADR 0149).

## Questions and answers

This section gives the rules of the questions, the answers, the amendments
and the corrections of an analysis, and the routes that the pages send.
[Question progress and reports](#question-progress-and-reports) tells how the
page saves an answer. `/v1` asks no questions
([HTTP API](HTTP-API.md#questions-and-links)).

| Route | Body | Answer |
| --- | --- | --- |
| `POST /analyze` | The submission, with `"questions": true` where you tick **Ask me questions**, and `answers_from` for **Reuse answers from**. | `{"run"}`: the ID of the new job. |
| `POST /answer/{run}` | `links`, `facts`, `shares`, `skip`, `take_back`, `presented`, `renames`, `control_scopes`, `revision` and `save`. | `{"run"}` with the ID of the new job where the answers start one. A save to a paused job answers `{"run"}` with the job's questions object. A save of a report's draft answers `{"saved": true, "revision", "draft"}`, where `draft` holds the whole draft. |
| `POST /amend/{run}` | `{"text", "revision"}`. | `{"run"}`: the ID of the new job. |
| `POST /add-framework/{run}` | `{"framework": {"name", "options"}}`. | `{"run"}`: the ID of the new job. |
| `POST /correct/{run}` | `{"facts", "revision"}`. | `{"run"}`. No job starts. |

A refusal is JSON with a `message`. A refusal of a capability contradiction
also carries `contradiction` (see [Refusals](#refusals-of-an-answer)).

**Where the questions are.** A paused analysis gives its questions in the
`questions` object of `GET /workspace/runs/{run}`. The object holds `run`,
`link_questions`, `fact_questions`, `early_questions`, `early_blocked`,
`early_unnecessary`, `policy_version`, `fallback`, `final`, `early_stop`,
`early_held_back`, `early_below_floor`, `early_summary`, `framework_gates`,
`skipped_early`, `skipped_links`, `answered_early`, `answered_links`,
`revision`, `resumed_by`, `answer_limits`, `carried_kept`,
`carried_kept_links`, `carried_dropped`, `carried_dropped_links`,
`carried_renames`, `rename_choices`, `detected_facts` and `element_hues`. The
report page of a finished analysis holds its questions, its draft and its
corrections in the page. The service derives each list from the job when the
page reads it. `resumed_by` names the job that this job's answers started,
while that job is in flight or has its report. The job then asks nothing until
that job fails.

**The service certifies a waiting job in two parts.** It checks a paused job
over the nodes it ran before it paused, under the rules of
[When the report is withheld](HTTP-API.md#when-the-report-is-withheld). The
service refuses the questions and the answers of a paused job with `409` under
the same rules. The job that your answers start carries the result of the job
that you answered, paused or finished. The service serves its report only where
both runs pass. `/answer/{run}`, `/amend/{run}`, `/correct/{run}`,
`/add-framework/{run}` and an `answers_from` also refuse with `409` a job of
[another schema version](HTTP-API.md#a-job-from-an-older-schema-version).
An unreadable job that continues another job locks that job only where its
stored status is `completed` or `awaiting-answers`.

### Link questions

A report can ask which element of the model a **principal** is: "shopper
accounts", "the calling teams", "ML engineers". The sources state facts about
these principals, such as "no MFA for shopper accounts". They never say which
element each principal is, so no rule can place those facts.
`link_questions` lists the questions. Each entry is
`{key, principal, rows, options, suggested}`. `rows` is the number of stated
facts that an answer places. `options` lists the elements that an answer can
name, each as `{id, name}`. `suggested` is the one option whose name matches
the principal, with no regard to case, punctuation or a plural, or `null`. It
is a suggestion only: an answer places a fact, and a suggestion places
nothing. The question with the most rows comes first.

A link answer is `{"principal", "element"}`. `element` is the ID of an
external entity, a process or a data store, or `none` where the principal is
no element of the model. A link answer can name only a principal that the job
asked about, or one that an earlier save answered. An answer about a
principal replaces an earlier answer about the same principal. **A link answer
does not delete a row of the catalog.** A row of a Source that says which
element the principal is stays in the catalog. Where that row is open, or
names another element, it moves to the list of superseded rows of the catalog,
also where a reviewer set it aside, and no analysis reads it. Where it names
the element of your answer, also where a reviewer set it aside, or the
sources state it only for a scope, such as one environment, it stays beside
your answer.

### Questions before the analysis

**Ask before the analysis runs.** A job with `"questions": true` stops after
extraction, and after the assertion pass where the deployment runs one. It
ends in `awaiting-answers` and waits. Its questions come from what it read so
far. Answer them with `POST /answer/{run}`, or send `{"links": []}` to
continue with no answers. Each of the two starts the analysis as a new job. A
job with `questions` off never stops, and its report asks no questions. A
deployment that builds no assertion catalog asks no link question, and asks
its early questions.

A waiting job also lists `early_questions`: the open facts of its model, the
most likely needed first, before any finding exists. Each entry is
`{key, kind, label, reasons, frameworks, choices, form, suggestions, facets,
asks, max_length, decisions, group, group_heading, element, parent, gates,
conflict, excerpts, reason, rank}`. `kind`, `form`, `suggestions`, `facets`, `asks` and
`max_length` have the meaning that they have for
[the report's open facts](#the-reports-open-facts). An early question asks
every facet of its question. `frameworks` names the selected frameworks that
an answer serves. `choices` lists each choice as `{id, name}`. `name` is the
name of the element where the choice is an element, and is empty otherwise.
`excerpts` lists the words of the sources that the question's element came
from, one for each citation of the element that quotes words. It is empty
where the question names no element. `group` is the question kind
or the attribute. `group_heading` is its question with no element named, so a
page can ask each question once and list the elements under it by their
`element` name. The list keeps its order in a group and across the groups.

`conflict` is `null` unless the Sources state different values for the
field ([ADR 0163](adr/0163-an-answer-is-the-adjudication-of-a-conflict.md)).
It is then `{lead, question, values, reading_words, note, compared}`. `lead`
is the sentence "Your sources state this differently.", and `question` is the
question of the field about the element. Each entry of `values` is `{value,
label, said}`: the value as a choice takes it, its label, and each Source that
states it as `{source, quote}`. A confirmed reading has a `quote` of `null`;
show `reading_words`, "the confirmed diagram reading", in its place. Show each
quote as the text of its own element, so a quote that holds a quotation mark
shows as written. The values come first among the `choices`. The question
comes before each field question with no conflict in its framework's turn, it
passes the floor, and it needs no prior rate. Where the deployment sets
`KATRA_ASSERTIONS` off, no rows compare the Sources. A trust boundary question about
an element that a confirmed reading places then has `compared` false, `lead`
`null`, no `values`, and the `note` "This deployment does not compare sources,
so their values are not shown." It keeps its place in the list, and the floor
applies. Show each string as text.

`reasons` gives the effect sentence of each rule that reads the fact on the
element: what an answer informs. Where no rule reads the fact, it gives one
sentence that says why the job asks the question. The list ranks a field
question by its relevance, and the floor reads its score. The entry sends
neither value. The job asks an attribute only where the model, with the
assertion catalog applied, leaves it open: `unknown`, possibly with a
qualification after it, or a trust boundary that the service inferred. Send the answers
as `facts`. The analysis then reads your answers, so the findings rest on
them.

**A paused job asks one adaptive list**
([ADR 0078](adr/0078-a-paused-job-asks-one-adaptive-list.md)).
`early_questions` holds every recommended question of the pause at once, the
most useful first. `policy_version` names the policy that built it
(`adaptive-1`). The `decisions` of a question counts its choices: one for
each facet, or else one. A field question needs a `score` of at least 1, and
a capability question at least 2. One pause asks at most 30 capability
questions for each selected framework. A question that two frameworks share
counts for each of them
([ADR 0074](adr/0074-each-framework-has-its-own-question-limit.md)).
Field questions have no limit: the floor decides which of them the list asks
([ADR 0088](adr/0088-field-questions-have-no-limit.md)).

A capability question whose `parent` is open is not in the list. It is in
`early_blocked`, with the `reason` `parent-undecided`, and takes no place. It
joins the list when the parent gets the answer "yes". In the turn of one
framework, the list ranks a capability by its band and by the units that it
can settle. It ranks a field question by the prior for each choice. What an
answer settles breaks a tie. Each capability row carries `rank`:
`settles_at_most` and `settles_at_least` over its answers, and for each
answer what it `settles` and what it `unlocks`. `settles` is the other
questions that the answer proves settled or unnecessary. `unlocks` is the
questions that the answer adds to the list. The `rank` of a field row is
`null`, because no rule proves that a field answer removes another question.
An answer can add questions, and it can remove them. `early_unnecessary` lists
each question of the first list that a saved answer proved unnecessary, with
its `reason`: `parent-absent`, `gate-satisfied`, `gate-refuted`,
`fact-settled` or `no-longer-needed-by-selected-units`.

**Save to keep the answers.** Send answers with `"save": true`. The service
writes them onto the job, and no model runs. The answer holds the questions
with the saved answers in. A save can also send `skip`: a list of keys of
listed questions that you set aside to answer later. A skip is not an answer.
The fact stays open, the list leaves it out, and it takes no place under the
limit. A link question takes a skip by its `key`, a string. The skip places the
principal nowhere, and it is not `"none"`. `skipped_early` lists each skipped
early question, and `skipped_links` each skipped link question. The service
still takes an answer to a skipped question. A question with facets can take a
skip beside a part answer. The service keeps the facets sent and sets the other
facets aside. The service refuses a skip beside a complete answer. A save must answer,
skip or take back at least one question.

**Take an answer back.** The latest choice of the person counts, also where that
choice is no answer. A save can send `take_back`: a list of
`{"key", "facets"}`. `key` is the key of the answered question, and the string
`key` for a link question. `facets` names the parts that go, and an empty list
takes the whole answer back. The other parts and the note stay. The job then
holds no answer there, the list can ask the question again, and the run reads
none. A covered element leaves its shared answer for these parts. The service
stores no take-back: it stores what is left.

Where an applied Control states the fact, the answer of the Control holds again.
An answer that an earlier analysis read stays: one that an amended job carried,
or one that the report of a follow-up read. The service refuses the request with
`400` and names the question. "I don't know" replaces a carried answer, and
another answer replaces one that the report read. A follow-up can take back an
answer of its draft. The service also refuses a take-back outside a save, one of
an answer that the job does not hold, and one beside a new answer to the same
part.

**Say what you presented.** A save or a start of a paused job sends
`presented`: the keys of the early questions that the page showed. The job
records them as shown. The report reads that record to tell a skipped
question from a question left blank or never shown
([ADR 0069](adr/0069-a-skip-is-of-a-question-the-page-presented.md)).
The service takes a skip only of a presented question, and refuses with `400`
a key that the list does not hold. Send only the keys that the page showed.

**Send the revision you read.** `revision` counts the saves of a job: the
saves of a paused job, the saved drafts of a finished report, or the
corrections of a final report. Each answer to a paused job, each save and
each correction carries the `revision` that its questions came with. The
service refuses with `400` an answer with no revision, and with `409` an
answer whose revision another save moved. Of two saves that read one
revision, only the first saves. So a page left open on an earlier revision
cannot write over a later one. A finished report's run can send its
`revision`, and the service checks it where it does. A save never starts the
analysis. When the saved answers leave nothing to ask, `early_stop` says so,
and a send with no `save` starts the analysis. `answered_early` and
`answered_links` list each saved answer with its question, and you can send a
new answer to each of them. A question with facets stays in the list while a
facet has no answer.

**An empty list does not say that every fact is settled**
([ADR 0068](adr/0068-a-pause-says-what-it-leaves-open.md)). `early_stop` is
`null` while the job asks something. It is `budget-exhausted` when the limits
hold questions back, `below-floor` when only questions under a floor are left,
`skipped` when the submitter skipped each question left, and `nothing-left`
when no open question is left. `early_held_back` lists the questions that the
limits hold back (`reason` `answer-limit`). `early_below_floor` lists the open
questions under a floor (`below-floor`). The list leaves them out, and the
service still takes an answer to one. `early_summary` says what the list holds
and what the pause leaves open:

- the questions that the list recommends (`recommended`), and their
  `recommended_choices`;
- the questions that the page presented so far (`introduced`), and their
  `choices`;
- the saved answers that are `settled`, `partial` or `unknown`;
- the questions `skipped`, `held_back`, `below_floor`, `blocked` and
  `unnecessary`;
- for each framework that runs and whose units apply by a rule over
  capabilities, its units by state and band (`applicability`), with the
  unknown units that no open question can settle (`unaskable`). These are
  units, not findings.

**A framework that does not run asks nothing**
([ADR 0067](adr/0067-a-paused-job-asks-what-decides-a-framework-first.md)).
`framework_gates` maps each selected framework to its precondition, read with
the saved answers in: `satisfied`, `refuted` or `undecidable`. A refuted
framework asks no question. An undecidable framework asks only the facts that
decide it, first and outside the limits. Each such question lists the
framework in `gates`. `early_blocked` holds the questions that an undecidable
framework asks when an answer satisfies its gate, at or above the floor, with the
`reason` `gate-undecided`. So a page can say what a gate answer unlocks.

**Review what the extraction read.** The `detected_facts` of a paused job lists
each element of its model, in model order, with `name`, `type`, its
`citations`, and `facts`. `citations` holds each quote of the element as
`{"excerpt", "label"}`: the words, and the label of the source they came from. `facts` holds each
attribute that the model states, as `{"attribute", "label", "value", "inferred"}`.
`label` is the attribute as a page names it, such as "trust boundary" for
`trust_zone`.
`type` is the prefix of the element's ID: one of `entity`, `process`, `store`,
`flow` and `boundary`. An attribute that the model leaves `unknown` is an open
fact and the job asks it, so the list leaves it out. `inferred` holds the basis
where extraction recorded the value as an assumption. It is empty where a
source states the value. A finished report lists no detected facts: its model
is in the report. Correct a wrong fact with an amendment.

**Colour each element.** `element_hues` gives the hue of each element in
degrees, by element ID: the colour of the element's tag on the pages.

A paused job lives through a restart on the `sql` store, and the `memory`
store loses it (see [Where the runs are kept](#where-the-runs-are-kept)).

### Amendments

**An amendment corrects the model itself**
([ADR 0072](adr/0072-a-paused-job-s-description-can-be-amended.md)). An answer
cannot add a component or a flow, and a fact that the model states takes no
answer. Send `POST /amend/{run}` with what is true, in your own words, and
the `revision` that you read. A new job extracts the sources again with the
amendment added, and pauses again. The amendment's label is `Amendment` and
the lowest number that no source label of the job uses. The new job carries
the answers of this job. Its own questions take each answer that they still
ask, and `carried_dropped` and `carried_dropped_links` list the others. While
the new job is in flight or has a report, this job takes no answer. Where the
new job fails, this job takes answers again.

The service refuses an amendment with `400` where the job does not wait on
answers, `text` is blank or `revision` is missing. It refuses with `409` where
the revision moved before or during the read, or where a job already locks
this one. A job that selects a framework that the settings do not carry is
refused as [What you select](#what-you-select) tells.

### Carried answers

**Carry the answers of an earlier job.** Tick **Reuse answers from** and
choose an earlier analysis. `POST /analyze` then sends `answers_from`, the ID
of that job, beside `"questions": true`. The new job carries each answer that
the earlier job holds: its saved answers, a report's draft and a final
report's corrections, each later one over the earlier one. It carries no fact
that a Control of the earlier job stated, so it asks for that fact unless one of
its own Controls states it. Its own questions
take each answer that they still ask, and `carried_dropped` and
`carried_dropped_links` list the others. An answer names an element by its
ID, and an ID follows the element's name. So an answer carries where the new
description gives the element the same name. A job that you do not own reads
as `404`. The service refuses with `400` where `questions` is off, or where
the earlier job holds no answer of yours. The earlier job does not change, and a later
delete of it does not change what the new job carries. See
[ADR 0079](adr/0079-a-new-analysis-can-carry-an-earlier-job-s-answers.md).

`carried_kept` lists the key of each carried fact answer that the questions of
this job take. `carried_kept_links` lists the `key` of each link question
whose carried answer the job takes. So a page can show which answers came from
the earlier job. An answer that you save to the same question replaces the
carried answer and leaves these lists. Each entry of `carried_dropped` has a
`reason`. The reason is `missing-element` where the entry names an element
that this model does not have. It is `not-taken` where the questions of this
job refuse the entry, because the sources state the fact or no question asks
it.

**Map a renamed element** where the new description gives it a different name
([ADR 0116](adr/0116-an-owner-maps-a-carried-answer-s-element-to-a-new-one.md)).
`rename_choices` lists each missing element with the elements of its type
that it can map to. Send a save to the paused job with `renames`: each rename
that the job holds after the save, each as
`{"earlier": "<missing element ID>", "element": "<element ID of this model>"}`.
Leave `renames` out to keep the renames that the job holds. The service
carries the answers of the element to the element that you name, and the
answers of each flow whose ID names it. The service never maps an element by
a similar name. It refuses with `400` a rename to an element of another type,
a rename to an element that a carried answer already names, a rename of an
element that no carried answer names, and two renames of one element.
`carried_renames` lists the renames that the job holds.

### The report's open facts

Most findings are conditional: they rest on facts that the sources never
state, such as how the system protects a flow. `fact_questions` lists each such fact
that the findings of the report cite. The facts that the most important
waiting findings need come first. For example, a critical finding that waits
on two facts comes before a low finding that waits on one
([ADR 0056](adr/0056-the-findings-that-wait-decide-the-follow-up-order.md)).
`band` names the most important finding that waits on the question, such as
`critical` for STRIDE or `level 1` for ASVS:

```json
{"key": ["flow:entity:customer>process:web-app>login", "encryption_in_transit", "", "", "", ""],
 "kind": "attribute", "basis": "evidence",
 "label": "Is the connection Customer → Web App encrypted?",
 "cited_by": 4, "covered_so_far": 3, "choices": [],
 "form": "control", "suggestions": ["HTTPS", "TLS 1.3", "TLS 1.2"],
 "max_length": 200, "band": "high",
 "findings": ["stride/I-01", "stride/I-02", "stride/T-03", "stride/T-04"]}
```

- `key` names the fact. Send it back with no change in your answer.
- `kind` is one of these:
  - `attribute`: a value that the model left unknown, a trust boundary that the
    service inferred, or a value that the catalog's facts contradict or leave
    open;
  - `assertion`: a fact that the sources left open or disagree about, such as
    a fact about a principal or a credential, or a fact for one scope, such as
    one environment. The key names the place of the fact, so it stays the same
    after you answer;
  - `question`: one of a fixed list of questions about one element, such as
    "What limits bound the requests the Web App accepts?";
  - `subject`: a question that the reviewer wrote in its own words, because
    no listed question fitted. A subject is one line, with no double quote and
    no control, formatting, invisible or emoji character. The service refuses a
    key that names another subject;
  - `capability`: a closed fact about the whole application, such as a
    browser frontend.
- `basis` is `evidence` where the evidence of a finding rests on the fact,
  and `critic` where only the reviewer's verdict names it. The `evidence`
  questions come first, and their order stays the same when the analysis runs
  again on the same drafts. The `critic` questions follow, and their order can
  change, because the reviewer's verdicts vary between runs.
- `fallback` counts the reviewer's questions that used the fixed list
  (`typed`), the questions that it wrote in its own words (`free_text`), and
  the share that fell back (`rate`).
- `covered_so_far` is the number of findings that have an answer to each fact
  that they wait on, after you answer this question and each question above
  it. It counts answers, not verdicts: only the run after the answers rules on
  each finding again. A draft that the reviewer rejected still ranks the
  questions, but no count includes it. Answer from the top, as far as you
  like. The list has no cap.
- `form` says how to answer. `choice` means one of `choices`. Where the model
  holds nothing that the answer can name, such as a credential, a `choice` has
  no `choices`. Such a fact takes only `unknown`, and `detail` can say more.
  `control` means a control with no closed set, such as `authentication`. Send
  `none` where there is none, `unknown` where nobody knows, or name the
  mechanism. `suggestions` then lists common mechanisms to start from, and your
  text can say more, such as how the system rotates a key. `facets` means a
  question kind with several parts, listed in `facets` as `{id, question}`.
  Answer each part that you can with `yes`, `no`, `not applicable` or
  `unknown`, and send them as a `facets` map in place of `value`. The service
  writes the line of the answer from them. `text` means free text.
- `max_length` is the longest answer that the fact takes, in characters. It is
  the smaller of the attribute's own limit, such as 200 for `authentication`,
  and the room on the line that the answer writes. That room keeps space for
  the longest `detail`, so an answer at `max_length` takes any detail. The
  service refuses one character more.
- `choices` lists the values that the fact takes. A question kind that asks
  whether something holds, such as "Can content it takes run code with its
  authority?", takes `yes` or `no`. Under each `form` except `choice`, the list
  is empty. The form `text` takes free text on one line.
  The service writes each answer as one line of the answers source, and that
  line may hold at most 1,000 characters. So the words of the line and the
  name of the fact leave less than that for the answer. An attribute other than
  `data_description` takes at most 200 characters. An answer about a control,
  such as `authentication`, names the mechanism, or is `none` where there is
  none. It cannot be blank or start with another negation, such as "no" or
  "not". It cannot start with a doubt, such as "TBD" or "I don't know": send
  `unknown` for that.
- The value `unknown` says that you do not know. Each fact takes it, whatever
  its `choices`. The service writes nothing for it, so the fact stays open, and
  the analysis reads your answer as a line of the answers source.
- `findings` names each finding that waits on the fact, as
  `framework/claim`. Your answers cover a finding when each question that names
  it has an answer, in any order. So you can count what a set of answers covers.

Send `facts` beside `links` or in place of them:

```json
{"facts": [{"key": ["flow:entity:customer>process:web-app>login",
                    "encryption_in_transit", "", "", "", ""], "value": "TLS 1.3"},
           {"key": ["process:web-app", "", "", "", "capacity-limits", ""],
            "facets": {"rate": "yes", "quota": "not applicable"}}]}
```

A question kind with facets takes only a `facets` map, or the value
`unknown`. A facet that you leave out has no answer. In a later save, a facet
answer adds to the earlier answer: a facet that you leave out keeps its
earlier answer. Each fact takes an empty map with a `detail`: it keeps the note,
answers nothing and leaves an earlier answer as it was. An empty map with no
`detail` takes the note away and leaves the rest of the answer. The service
refuses this with `400` where an earlier analysis read the note, so you can only
write another note there. An answer whose facets are all `unknown` says that you do not
know. A finding counts as covered only when each facet of the kind has `yes`,
`no` or `not applicable`, because the reviewer names the kind that a finding
waits on, not a facet.

The service takes a fact answer only for a fact that this job asked: a
question in `early_questions` while the job waits at its pause, or in
`fact_questions` when it is finished. A fact that an earlier save answered can
take a new answer.

The service takes an attribute answer only where the model leaves the
attribute open, where the catalog's facts contradict the attribute or leave it
open, or where an earlier save answered it. The service reads the model with
the assertion catalog applied, as the analysis reads it. So a fact that the
catalog states takes no answer, also while the job waits at its pause. The
service refuses with `400` an answer to an attribute that the sources state.
While the job waits at its pause, an `unknown` answer to a fact that an
earlier save settled takes back the earlier answer, and the fact is open
again. The follow-up of a report refuses it: send a value to change it.

The service writes an attribute answer onto the model that the new job
analyses, and the notes of the element say that you gave it. Where a follow-up
changes an answer, its note replaces the note of the earlier answer. The attribute
keeps your answer: no row of the catalog writes over it. **An answer does not
delete a row of the catalog.** Where your answer supersedes a row of a Source,
the row moves to the list of superseded rows of the catalog with its value, and
no analysis reads it. Where a later answer no longer supersedes the row, it
comes back to the rows that the analysis reads. An attribute answer supersedes
an unscoped row of the catalog about that attribute in two cases: one of the
two says that the control is there and the other says that it is not, or its
predicate holds one value that is a reference or a fixed term, such as a trust
boundary, and your answer gives another one. Each other row stays beside your
answer, such as a second mechanism of one connection, or a value in free text
such as "TLS 1.3" beside your "TLS 1.2". The report shows both. An answer to
`exposure` also writes a stated row about whether the internet can reach the
element, and supersedes an open row about that. An answer to any other
attribute writes no row. So a row that says that a second factor is required
stays beside your answer that a connection has no authentication. A row that
the sources state only for a scope, such as one environment, stays in the
catalog beside your answer, and your answer settles the attribute. An inferred
trust boundary that you answer loses its inferred mark. An assertion answer
writes a stated row at its place. An answer to a question kind writes a stated
row for each part that it answers, about that element, unless the sources state
that part. An assertion answer, or a part, supersedes each row of the catalog
at its place (the same subject, predicate and scope) that is open, set aside
(`unsupported` or `unresolved`), or disagrees with your answer. A row that
states the same value as your answer stays, also where the case or the spacing
of a value in free text differs, and the two are two Observations of one
Assertion. The answer "I don't know" writes no row, and it takes back the row
that your earlier answer to the same question wrote. A subject answer reaches
the analysis as your words in the answers source. Your answer settles the fact,
also where the sources said a different thing. Fact answers need no assertion
catalog, so each deployment takes them.

### The follow-up

**Answer against the finished job.** This is the usual way after a report:

```http
POST /answer/{run}
Content-Type: application/json

{"links": [{"principal": "shopper accounts", "element": "entity:shopper"}]}
```

The service starts a new job and answers with its `run`. That job continues
from the System Model and the catalog of the finished job, so no extraction
and no assertion pass runs again. Your answers apply to the catalog that asked
the question, and only the analysis and the review steps use model calls. It
is a new job: it counts toward the runs of your account and the token budget,
and the service refuses it in the same ways as a submission. The report of the
finished job does not change.

**A report gives one follow-up.** The questions of a report are its
follow-up. Only the report of a job with `"questions": true` asks them. The
report of each other job lists no question and refuses an answer with `400`.
Answer the questions, and the analysis runs one more time. The report of that
run is final: `final` is `true`, it asks no questions, and the service
refuses an answer to it with `400`. The follow-up does not ask a fact that an
earlier answer answered, and an "I don't know" answer counts. The follow-up
asks a question with facets again only for the facets that no answer
answered. You can still send a new answer to a fact that an earlier save
answered, to change it.

Each fact question carries `needs`: each finding that waits on the question,
with the facets that it needs. A finding that names none of the facets needs
each facet, and a fact answered in one value has no facets
([ADR 0073](adr/0073-a-finding-can-wait-on-some-facets-and-an-answer-can-carry-a-detail.md)).
Each question also carries `asks`: the facets that its waiting findings need,
which the page shows as inputs. You can still answer each facet
([ADR 0112](adr/0112-the-report-page-asks-only-the-facets-its-findings-need.md)).

**A shared answer covers several elements.** A body can carry `shares`, each
as `{"answer": {"key": [...], ...}, "covers": ["<element id>", ...]}`. The key
of the answer is the key of the question of each element, with the element
left empty. The service writes the answer as the own answer of each covered
element, and checks each one as any other answer. The service refuses with
`400` a body that also gives a covered element its own answer to a part of the
share, and a body with two shares of one question. A share replaces each earlier
share of its question. So an element that leaves `covers` loses only the parts and the note
that the share wrote, and an empty `covers` takes the share back. In the follow-up of a
report, an empty `covers` takes back only a share of the draft, and a share that
the report read stays. The follow-up of a report also refuses a share that takes an
element back. It refuses an `unknown` answer to that element in the same way:
send a value to change it. A later answer of the element's own takes over the
parts that it names, and the share keeps its other parts there. So
`answered_shares` can hold two shares of one question, for different elements.
Where one body takes an element out of a share and gives its own answer, each
part of the share that the answer does not name goes. In the follow-up of a
report it stays, because a follow-up reopens no part. Each covered element counts
toward the bound of fact answers in one request. The questions object holds
the held shares as `answered_shares` and the draft shares of a report as
`draft_shares`
([ADR 0114](adr/0114-a-shared-answer-is-stored-with-the-elements-it-covers.md)).

**An answer can carry a detail.** A fact answer can carry a `detail`: one
line, at most 300 characters, in your own words, such as an exception to a
"yes". It follows the answer on its line of the answers source, and no code
reads a fact out of it.

Each fact question also carries `history`, what became of it at the pause:

- `skipped`: you skipped it;
- `unanswered`: the page showed it, and you left it blank;
- `partial`: you answered some facets;
- `unknown`: the answer was "I don't know";
- `answered`: the answer gave a known value to each facet that the finding
  needs;
- `open`: the page never showed it.

A follow-up must add information: a new or a changed link, or an answer whose
known content changes. Where each answer is `unknown` or repeats an earlier
answer, the service refuses with `400`, no job starts, and the follow-up stays
available.

**A follow-up larger than one request saves a draft**
([ADR 0070](adr/0070-a-follow-up-saves-a-draft-in-batches.md)). One request
carries at most the `answer_limits` that the questions publish: `facts`,
`links`, `skips` and `take_backs` for one request, `held_facts` and `held_links` for all the
answers that a job holds, and `detail` for the characters of the detail of one
answer. A report can ask more than one request carries. Send `"save": true`
with your `revision` to keep a batch as a draft. No job starts, and the
follow-up stays available. The report page shows the draft. A later batch
replaces an earlier draft answer to the same fact or principal. A send with no
`save` runs the follow-up on the draft and the answers that it carries, and an
empty send runs it on the draft alone. A change to an earlier answer counts in
the batch that sends it.

### An added framework

**Add a framework to a finished report.** Send its name and its options:

```http
POST /add-framework/{run}
Content-Type: application/json

{"framework": {"name": "asvs", "options": {"level": 2}}}
```

The service starts a new job for that framework alone, and answers with its
`run`. The job starts from the System Model, the catalog and the answers of the
finished job, so no extraction and no assertion pass runs again. A correction or a
saved draft answer replaces the answer that the report read. Where the follow-up of
the finished job has a report, the job starts from that report. Where the framework needs facts
that the finished analysis did not ask the sources for, one step reads the
sources for those facts alone. It changes no fact that the assessment holds. The
new job counts toward the runs of your account and the token budget, as a
submission does.

**The two reports are apart.** The page of each one shows the other in a tab. The
first report does not change, and it keeps its
own follow-up. The new report has one follow-up of its own, where the first job
asks questions. An assessment takes one analysis for each added framework. You can
start it again where it failed or was stopped. You cannot start it again after a
delete of its report, and a delete that makes room for a new analysis counts too.

The service refuses the start for each of these causes:

| Status | Cause |
| --- | --- |
| `400` | The finished job selected the framework. The system model shows that the framework does not apply. The finished job ran no assertion pass, so no step read the facts that the framework needs. The follow-up of the finished job still runs. The service requires certification, and the framework needs a new reading of the sources. Or the job is itself the analysis of an added framework, or a follow-up of one: start from the first report. |
| `404` | The job is not yours, or does not exist. |
| `409` | The job is not completed, its report is withheld, or it is [from another schema version](HTTP-API.md#a-job-from-an-older-schema-version). A job for this framework runs, or has a report. Or a save moved the revision of the finished job while the service read it. |
| `422` | The deployment does not carry the framework, you cannot run it (ADR 0148), or an option has a value that the framework does not take. |

### Corrections

**A final report takes corrections.** Send them to `POST /correct/{run}`: a
new value or a new note for an answer that the run of the report read, or
`unknown` where the answer was a guess. The service keeps them beside the report, and does not
write the report again. A correction takes no answer back, because the
service stores each correction as an answer. Where a person sets an answer to
"(leave unanswered)", the page sends nothing. It says that the answer stays, and
that "I don't know" replaces it. The report page lists the corrections with each corrected
finding: each finding that quotes the value or the detail of a corrected
answer, in its line or in a line that a Control wrote the fact on, or that
grounds on its attribute or on a fact that the answer wrote, or that waits on
it. The analysis does not run again. A correction carries the `revision` that
its questions came with
([ADR 0090](adr/0090-a-correction-names-the-revision-it-read.md)).

The service refuses a correction with `400` for each of these causes:

- The report is not final.
- `facts` is empty, or `revision` is missing.
- A correction names no answer that the report read.
- The corrections change no value and no note.
- A correction only takes a note away.
- A correction cannot hold beside another answer. Correct the two answers in one
  request then.

It refuses with `409` where another correction moved the revision.

### Refusals of an answer

| Status | Cause |
| --- | --- |
| `400` | The request sends `links` and this deployment builds no assertion catalog. Two answers name the same principal or the same fact. A fact answer states a fact that cannot hold beside another answer of the request or an earlier answer, such as no validation beside a question part that says that the body is validated. Two questions ask one fact, such as a link question and the question of an open row, and their answers cannot both hold; the message then names both questions. A link answer names a principal that the job did not ask about. A fact answer names a fact that the job did not ask, a value that the fact cannot take, or a line longer than 1,000 characters. |
| `400` | The answers leave a capability present while an ancestor capability is absent. The body then carries `contradiction`, `{"part", "ancestor"}`: the keys of the two capability questions, which a page can answer together in one request. |
| `400` | The request changes nothing. A run of a report holds no answer, and the report has no draft. A save of a draft holds no answer and no `take_back`. A save of a paused job holds no answer, no `skip` and no `take_back`, and states no `renames` and no `control_scopes`. Each answer of a follow-up is `unknown` or repeats an earlier answer. A start of a paused job with no answers is not refused: it means "continue with no answers". Or the job's report is final: its follow-up ran. |
| `400` | A `take_back` comes outside a save. It names one question two times, an answer that the job does not hold, an answer that an earlier analysis read, or a part that the same request answers. |
| `400` | An entry of a list is malformed, or a list holds more than its limit: 50 links, 200 facts, 200 shared answers, 250 skips, 250 take-backs, 1,000 presented questions, 1,000 renames. Each element that a shared answer covers counts as a fact. Or the job would hold more than 1,000 facts or 250 links. |
| `400` | The sources of the job, with the answers composed in, are over the size or count limit of this deployment. The service refuses a save too, so no saved answer holds a job that no start can run. |
| `404` | The job is not yours, or does not exist. |
| `409` | The job is not completed and does not wait on answers. Or its report is withheld, its report carries no catalog, or it is [from another schema version](HTTP-API.md#a-job-from-an-older-schema-version). |
| `409` | The answers of the job already started a job that is in flight or finished. A job takes one continued job. It takes answers again only where that job failed, was rejected, was stopped, or is unreadable with a stored status other than `completed` or `awaiting-answers`. |
| `409` | A save moved the revision after this request read it. |
| `422` | The answers start a job that selects a framework that this deployment does not carry, after a change of `KATRA_FRAMEWORKS_CARRIED`, or that the Owner cannot run (ADR 0148). It is the refusal of a submission that names such a framework. The message names the framework. A save, a draft and a correction start no job, so they still pass. |

## Frontend security controls

Keep untrusted names, descriptions, question text and messages in text nodes.
The workspace uses native DOM construction, no HTML-string rendering or
external scripts. Keep nonce-based CSP, frame protection, no-store responses,
host validation and same-origin checks on each write route of the web app.
These follow the
[OWASP XSS prevention](https://cheatsheetseries.owasp.org/cheatsheets/Cross_Site_Scripting_Prevention_Cheat_Sheet.html),
[CSP](https://cheatsheetseries.owasp.org/cheatsheets/Content_Security_Policy_Cheat_Sheet.html)
and [CSRF prevention](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)
guidance. CSP supplements text-only rendering; it does not replace it.

Run the offline workspace and browser tests to cover hostile names, same-origin
write refusal, question revisions, reopening runs and responsive layouts.
Treat this as a set of tested controls, not an OWASP certification. The app
binds to loopback by default. To serve a network, use an `https` origin; see
[Network settings](Configuration.md#network-settings).

Each job belongs to the **Account** whose Session submitted it. A member reads
and changes only the jobs of its own account. A request for another account's
job reads as a job that does not exist, unless the caller's role holds the
permission for the work of every account; each such access writes an
**Audit Record**.


### Question progress and reports

The number of recommended questions can rise as well as fall when an answer
lists a part or removes a question, and the page says so.

Each answer is saved as it is given, one request at a time for the run, with
the revision the page read. A chosen option is sent at once; typed text waits
400 ms after the last keystroke. The save line says something only on an error:
**Not saved** when a save fails, with **Save now** to send it again, or **Not
saved: an answer changed elsewhere** beside a conflict. A stale
revision makes the page read the answers again: an edit the other tab did not
touch is sent again, and an edit over an answer that changed elsewhere is shown
beside that answer with **Keep mine** and **Take theirs**. A shared answer over
an element that another tab answered asks the same question in the row of that
element, and the page sends the shared answer after the submitter chooses.
**Cover every element** asks nothing: it leaves the element with its own answer.
**Skip for now** of a question in conflict asks for the choice first.
Where the shared answer itself changed in another tab, the page shows the saved
one and says so. A lost response is
read back the same way before anything is sent again, and **Start the analysis**
saves what is pending first and starts once. "(leave unanswered)" over a saved
answer is an edit too: the page takes the answer back, and says so where the
service keeps it. In a row, "A mechanism, in my own words" with no text is no answer
yet. Where the submitter leaves the row so, it shows "(leave unanswered)". A start that the service refuses
because the page was behind shows the newer answers, and the next click starts the
analysis. An
edit over an answer another tab removed waits for the submitter in the same way.
Where another tab started or amended the analysis, the page says that the analysis
no longer waits for answers, and it draws no questions of the other job. Where the
service refuses a save although the page read the newest answers, the save waits for
**Save now**. A save larger than one request
goes in batches at the `answer_limits` the service publishes. Leaving the page
with an unsaved edit sends it, and the browser asks to confirm. A new row the
service ranks above the editor that has the focus waits until the focus leaves
it. Where the service refuses answers that would leave a part present under an
absent ancestor, its refusal names both questions, and the page offers to answer
the other one the same way in one save. A row the list no longer holds shows no
**Skip for now**, because the service takes a skip only of a listed question.
The job store holds the answers. A `sql` store keeps them across a restart,
and the `memory` store loses them when the app stops.

When no recommended question remains, **Start the analysis** becomes the primary
action. Skipped questions remain open facts, not negative answers.

Reopening a running analysis shows its progress bar and status line from its
session snapshot, without consuming its live progress stream. Before the first
stage completes, the line reads `0 of N stages complete`, where N is the stage
count that [Progress, in stages](#what-it-shows-you) gives, and names the
current stage. A completed analysis opens its
report directly. Report entries use the analysis name and generation timestamp;
the report header labels its generation time in UTC.

Question headings use sentence case. Keep original component names and acronyms
in question text; do not title-case model data. Encryption questions use the
model's structured flow endpoints rather than parsing arrow labels or IDs.
