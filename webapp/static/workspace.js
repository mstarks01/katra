// Workspace navigation renders server data as text; answer rules stay in first_run.js.
const workspace = (() => {
  const panels = ["description-panel", "review-panel", "progress-panel", "asked", "reports-panel", "library-panel"];
  let current = null;
  let generation = 0;
  // The runs whose stop is in flight: a redraw keeps their Stop button off.
  const stopping = new Set();
  let progressRun = null;
  let sentLine = null;
  let stepStatus = null;
  let stepStarted = 0;
  let elapsedTimer = null;
  // A running analysis shows its progress under the tab of what it produces
  // next: Questions where it will stop to ask, Reports where it runs to a report.
  const progressTab = () => current?.pauses ? "questions-nav" : "reports-nav";
  const mark = (id) => {
    const tabs = {"description-panel": "description-nav", "asked": "questions-nav", "reports-panel": "reports-nav", "progress-panel": progressTab()};
    for (const button of ["description-nav", "questions-nav", "reports-nav"]) {
      el(button).setAttribute("aria-current", tabs[id] === button ? "page" : "false");
    }
  };
  const showPanel = (id) => {
    // A move to another panel by any way leaves the review step of the form.
    if (id !== "review-panel" && typeof formDiagrams !== "undefined") formDiagrams.leave(id);
    panels.forEach((name) => { el(name).hidden = name !== id; });
    mark(id);
  };
  const running = () => current?.status === "running";
  // The words for each value of a closed service set, from the service
  // (webapp.page_words.FORM_WORDS).
  const FORM_WORDS = JSON.parse(document.getElementById("form_words").textContent);
  const labels = FORM_WORDS.page_status;
  // A page shows a framework by its display name and sends its registry name.
  const frameworkNames = FORM_WORDS.framework_names;
  const message = (text) => { el("workspace-message").textContent = text; };
  // What a queued analysis shows while it waits for a free place (ADR 0142).
  const WAITING = "This analysis waits for a free place. It starts when a running analysis ends.";
  const metadata = (data) => {
    el("description").readOnly = true;
    el("analysis-name").readOnly = true;
    el("frameworks").disabled = true;
    el("go").hidden = true;
    el("load").hidden = true;
    el("upload").hidden = true;
    el("transcript-note").hidden = true;
    el("diagram-note").hidden = true;
    el("diagram-rows").hidden = true;
    el("diagram-review").hidden = true;
    el("diagram-wait").hidden = true;
    // A reopened analysis lists the job's own Sources of Owner Files and of
    // readings, by the names they had when it ran, and offers no choice
    // (ADRs 0119, 0162).
    el("chosen-files").hidden = true;
    el("files-used-list").replaceChildren(...data.files_used.map((file) => h("li", {}, `${file.label} (${file.note})`)));
    el("files-used").hidden = !data.files_used.length;
    formControls.drawUsed(data.controls_used);
    el("upload-file").disabled = true;
    el("ask").disabled = true;
    current = data;
    el("analysis-header").hidden = false;
    el("new-analysis-title").hidden = true;
    el("description-remaining").hidden = true;
    el("analysis-title").textContent = data.name;
    el("analysis-state").textContent = labels[data.status];
    el("analysis-frameworks").textContent = data.frameworks.map((name) => frameworkNames[name]).join(" · ");
    el("questions-nav").disabled = !(data.status === "awaiting-answers" || (data.status === "running" && data.pauses));
    el("stop-run").hidden = data.status !== "running";
    if (!el("progress-panel").hidden) mark("progress-panel");
    el("report-list").replaceChildren();
    data.reports.forEach((report) => {
      const link = h("a", { class: "analysis-row" }, "");
      const generated = h("time", {}, "Generated " + new Date(report.generated_at).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"}));
      generated.dateTime = report.generated_at;
      link.append(h("strong", {}, report.name), generated);
      link.href = "/report/" + encodeURIComponent(report.run);
      el("report-list").append(link);
    });
    // A failed or stopped analysis makes no report, so its panel shows how it
    // ended in the style of the form's problem line. A failure that the
    // service names comes with its own next step.
    const ended = {
      failed: data.failure ?? "The analysis failed. Open an earlier paused run to retry, or start a new analysis.",
      stopped: "You stopped the analysis. Open an earlier paused run to retry, or start a new analysis.",
    }[data.status];
    if (!data.reports.length && ended) el("report-list").append(h("div", { class: "problem" }, ended));
    else if (!data.reports.length) el("report-list").append(h("p", { class: "muted" }, "Your reports will appear here after the analysis finishes."));
  };
  const fetchRun = async (id) => {
    const response = await fetch("/workspace/runs/" + encodeURIComponent(id));
    const problem = "Could not load this analysis. Try again.";
    if (!response.ok) throw new Error(await messageOf(response, problem));
    const data = await jsonOf(response);
    if (!data) throw new Error(problem);
    return data;
  };
  // One DELETE per analysis; a refusal does not stop the others. A refusal
  // for an old login stops them, because the server refuses each of them
  // too (ADR 0139); the banner offers the login.
  const deleteRuns = async (runs) => {
    const reports = runs.reduce((total, run) => total + run.reports.length, 0);
    const one = runs.length === 1;
    const sure = await confirmAction({
      title: one ? `Delete “${runs[0].name}”?` : `Delete ${counted(runs.length, "analysis", "analyses")}?`,
      body: `The delete removes ${one ? "the analysis and its" : "the analyses and their"} ${counted(reports, "report", "reports")}.`,
      action: one ? "Delete the analysis" : "Delete the analyses",
    });
    if (!sure) return;
    const refused = [];
    for (const run of runs) {
      const response = await fetch("/workspace/runs/" + encodeURIComponent(run.run), {method: "DELETE"});
      if (await recentLogin.refused(response)) {
        refused.push("Confirm your login, then delete “" + run.name + "” and each analysis after it.");
        break;
      }
      if (!response.ok) refused.push(run.name + ": " + await messageOf(response, "Could not delete it."));
    }
    await library();
    message(refused.length ? "Not deleted. " + refused.join(" ") : "Deleted " + counted(runs.length, "analysis", "analyses") + ".");
  };
  // Stop the analysis's run. A 204 says the run ended, and a 202 that it
  // still ends; resolves to whether it ended and the page's message for it,
  // a lost connection included. Both Stop buttons stop here, and the run
  // stays in `stopping` until the answer comes.
  // The question before a stop: a stopped run cannot start again.
  const askStop = (run) => confirmAction({
    title: `Stop “${run.name}”?`,
    body: "The run ends at once and makes no report, and it cannot start again. The tokens that it used stay counted.",
    action: "Stop the analysis",
  });
  const stopRun = async (run) => {
    let response;
    stopping.add(run.run);
    try {
      response = await fetch("/workspace/runs/" + encodeURIComponent(run.run) + "/stop", {method: "POST"});
    } catch {
      return {ended: false, text: "Not stopped. The connection to stop “" + run.name + "” was interrupted."};
    } finally {
      stopping.delete(run.run);
    }
    if (response.status === 204) return {ended: true, text: "Stopped “" + run.name + "”."};
    if (response.status === 202) return {ended: false, text: "Stopping “" + run.name + "”. Its run ends after its current step."};
    return {ended: false, text: "Not stopped. " + await messageOf(response, "Could not stop it.")};
  };
  const rename = (run, cell) => {
    const input = document.createElement("input");
    input.value = run.name;
    input.maxLength = el("analysis-name").maxLength;
    input.setAttribute("aria-label", "New name for " + run.name);
    renaming = input;
    let settled = false;
    const save = async (keep) => {
      if (settled) return;
      settled = true;
      let refusal = "";
      if (keep && input.value !== run.name) {
        const response = await fetch("/workspace/runs/" + encodeURIComponent(run.run) + "/title", {
          method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify({title: input.value}),
        }).catch(() => null);
        if (!response) refusal = "Not renamed. The connection was interrupted.";
        else if (await recentLogin.refused(response)) refusal = "Not renamed.";
        else if (!response.ok) refusal = await messageOf(response, "Could not rename it.");
      }
      if (renaming === input) renaming = null;
      await library();
      if (refusal) message(refusal);
    };
    input.onkeydown = (event) => {
      if (event.key === "Enter") save(true);
      else if (event.key === "Escape") save(false);
    };
    input.onblur = () => save(true);
    cell.replaceChildren(input);
    input.focus();
    input.select();
  };
  // The list keeps its sort, its ticked rows and an open rename input across
  // each read, so the answer to a Stop, a Delete or a Rename changes only the
  // rows.
  let sortBy = "date";
  let descending = true;
  const selected = new Set();
  let renaming = null;
  // An administrator opens another account's analyses from the page of that
  // account: the list then names that account (ADR 0149). The Analyses link
  // lists the caller's own.
  let listedAccount = new URLSearchParams(location.search).get("account");
  const library = async () => {
    const ticket = ++generation;
    showPanel("library-panel");
    el("analysis-header").hidden = true;
    const query = listedAccount ? `account=${encodeURIComponent(listedAccount)}` : "";
    history.replaceState(null, "", query ? `/?view=analyses&${query}` : "/?view=analyses");
    try {
      const response = await fetch(query ? `/workspace/runs?${query}` : "/workspace/runs");
      const data = response.ok ? await jsonOf(response) : null;
      if (!data) throw new Error("Could not load analyses. Try again.");
      // A later load, or another view, owns the page now.
      if (ticket !== generation) return;
      // The owner types a new name. The read after the rename draws the rows.
      if (renaming?.isConnected) return;
      for (const run of [...selected]) {
        if (!data.some((row) => row.run === run)) selected.delete(run);
      }
      const fill = (select, values, label) => {
        const chosen = select.value;
        select.replaceChildren(select.options[0], ...values.map((value) => {
          const option = h("option", {}, label(value));
          option.value = value;
          return option;
        }));
        select.value = values.includes(chosen) ? chosen : "";
      };
      fill(el("analysis-status"), Object.keys(labels), (status) => labels[status]);
      fill(el("analysis-framework"), [...document.querySelectorAll("input[name=framework]")].map((box) => box.value), (name) => frameworkNames[name]);
      let shown = [];
      const render = () => {
        el("analysis-rows").replaceChildren();
        const text = el("analysis-search").value.toLocaleLowerCase();
        const status = el("analysis-status").value;
        const framework = el("analysis-framework").value;
        shown = data.filter((run) =>
          [run.name, run.system_name, ...run.frameworks, ...run.frameworks.map((name) => frameworkNames[name])].some((value) => value?.toLocaleLowerCase().includes(text))
          && (!status || run.status === status)
          && (!framework || run.frameworks.includes(framework)));
        shown.sort((left, right) => {
          const order = sortBy === "name"
            ? left.name.localeCompare(right.name, undefined, { sensitivity: "base", numeric: true })
            : new Date(left.created_at) - new Date(right.created_at);
          return (descending ? -order : order) || left.name.localeCompare(right.name);
        });
        shown.forEach((run) => {
          const link = h("a", {}, run.name);
          link.href = "/?run=" + encodeURIComponent(run.run);
          const created = h("time", {}, new Date(run.created_at).toLocaleDateString(undefined, {dateStyle: "medium"}));
          created.dateTime = run.created_at;
          const row = h("tr", {}, "");
          const selectCell = h("td", {}, "");
          const nameCell = h("td", { class: "name-cell" }, "");
          const dateCell = h("td", {}, "");
          const statusCell = h("td", {}, "");
          const actionCell = h("td", {}, "");
          const box = document.createElement("input");
          box.type = "checkbox";
          box.checked = selected.has(run.run);
          box.setAttribute("aria-label", "Select " + run.name);
          box.onchange = () => { box.checked ? selected.add(run.run) : selected.delete(run.run); update(); };
          const actions = h("div", { class: "row-actions" }, "");
          const renameButton = h("button", {}, "Rename");
          renameButton.type = "button";
          renameButton.setAttribute("aria-label", "Rename " + run.name);
          renameButton.onclick = () => rename(run, nameCell);
          const deleteButton = h("button", { class: "danger" }, "Delete");
          deleteButton.type = "button";
          deleteButton.setAttribute("aria-label", "Delete " + run.name);
          deleteButton.onclick = () => deleteRuns([run]);
          actions.append(renameButton);
          if (run.status === "running") {
            const stopButton = h("button", { class: "danger" }, "Stop");
            stopButton.type = "button";
            stopButton.setAttribute("aria-label", "Stop " + run.name);
            stopButton.disabled = stopping.has(run.run);
            stopButton.onclick = async () => {
              if (!await askStop(run)) return;
              stopButton.disabled = true;
              const {text} = await stopRun(run);
              await library();
              message(text);
            };
            actions.append(stopButton);
          }
          actions.append(deleteButton);
          selectCell.append(box);
          nameCell.append(link);
          dateCell.append(created);
          statusCell.append(h("span", { class: "badge" }, labels[run.status]));
          actionCell.append(actions);
          row.append(selectCell, nameCell, dateCell, statusCell, actionCell);
          el("analysis-rows").append(row);
        });
        showTable("analysis-list", "analysis-empty", shown.length);
        el("analysis-empty").textContent = data.length
          ? "No analyses match your filters."
          : "Start with a system description. Your analyses will appear here.";
        for (const key of ["name", "date"]) {
          el("sort-" + key).setAttribute("aria-sort", sortBy === key ? (descending ? "descending" : "ascending") : "none");
        }
        update();
      };
      // Only rows the filters show count as selected.
      const update = () => {
        const chosen = shown.filter((run) => selected.has(run.run));
        el("delete-selected").disabled = !chosen.length;
        el("delete-selected").textContent = chosen.length ? "Delete selected (" + chosen.length + ")" : "Delete selected";
        el("select-shown").checked = Boolean(shown.length) && chosen.length === shown.length;
        el("select-shown").indeterminate = Boolean(chosen.length) && chosen.length < shown.length;
      };
      el("select-shown").onchange = () => {
        shown.forEach((run) => { el("select-shown").checked ? selected.add(run.run) : selected.delete(run.run); });
        render();
      };
      el("delete-selected").onclick = () => deleteRuns(shown.filter((run) => selected.has(run.run)));
      el("library-panel").querySelectorAll("[data-sort]").forEach((button) => {
        button.onclick = () => {
          const key = button.dataset.sort;
          descending = sortBy === key ? !descending : key === "date";
          sortBy = key;
          render();
        };
      });
      el("analysis-search").oninput = render;
      el("analysis-status").onchange = render;
      el("analysis-framework").onchange = render;
      render();
    } catch (error) { if (ticket === generation) message(error.message); }
  };
  // Reopening polls snapshots, never competes with the original SSE consumer.
  const open = async (id) => {
    const ticket = ++generation;
    try {
      const data = await fetchRun(id);
      if (ticket !== generation) return;
      metadata(data);
      // A report's tabs open its analysis at its description or its report list.
      const view = ["description", "reports"].find((name) => name === new URLSearchParams(location.search).get("view"));
      history.replaceState(null, "", "/?run=" + encodeURIComponent(data.run) + (view ? "&view=" + view : ""));
      el("description").value = data.description;
      el("analysis-name").value = data.name;
      for (const checkbox of boxes) {
        const chosen = data.selection.find((item) => item.name === checkbox.value);
        checkbox.checked = Boolean(chosen);
        if (chosen) optionsOf(checkbox).forEach((control) => {
          control.value = JSON.stringify(chosen.options[control.dataset.option]);
        });
        sync(checkbox);
      }
      // The snapshot lists only the reports the app serves.
      const served = data.reports.some((report) => report.run === data.run);
      if (data.questions) showQuestions(data.questions);
      else if (data.status === "waiting") {
        // The page names no other account: only that a place is not free.
        showPanel("description-panel");
        message(WAITING);
        setTimeout(() => { if (ticket === generation) open(data.run); }, 1500);
      } else if (data.status === "running" || data.continuing) {
        if (el("workspace-message").textContent === WAITING) message("");
        showPanel("progress-panel");
        el("status").hidden = false;
        processing(data.progress, data.run);
        setTimeout(() => { if (ticket === generation) open(data.run); }, 1500);
      } else if (view === "description") {
        showPanel("description-panel");
      } else if (served && !view) {
        location.replace("/report/" + encodeURIComponent(data.run));
      } else {
        showPanel("reports-panel");
        if (data.status === "completed" && !served) message("The report of this analysis is withheld.");
      }
    } catch (error) { if (ticket === generation) message(error.message); }
  };
  // The link opens the list in place; library() writes the same URL.
  el("library-nav").addEventListener("click", (event) => {
    event.preventDefault();
    listedAccount = null;
    library();
  });
  el("stop-run").addEventListener("click", async () => {
    // The question waits for the person, so the run is fixed before it.
    const run = current;
    if (!await askStop(run)) return;
    el("stop-run").disabled = true;
    const {ended, text} = await stopRun(run);
    el("stop-run").disabled = false;
    // The list may show this run's Stop, held off while the stop ran.
    if (!el("library-panel").hidden) await library();
    // An ended run shows its own status on the next read.
    if (!ended) message(text);
  });
  el("description-nav").addEventListener("click", () => showPanel("description-panel"));
  el("questions-nav").addEventListener("click", () => showPanel(running() ? "progress-panel" : "asked"));
  el("reports-nav").addEventListener("click", () => {
    if (!running() || current.pauses) return showPanel("reports-panel");
    // A run toward a report shows its progress above the earlier reports.
    showPanel("progress-panel");
    el("reports-panel").hidden = false;
  });
  const track = async (id) => {
    history.replaceState(null, "", "/?run=" + encodeURIComponent(id));
    const ticket = generation;
    try {
      const data = await fetchRun(id);
      if (ticket === generation) metadata(data);
    } catch (error) { if (ticket === generation) message(error.message); }
  };
  // A one-second count shows that a long step still runs. It sits outside
  // the status region, so a screen reader hears only a change of step.
  const elapsed = () => {
    if (el("status").hidden) {
      clearInterval(elapsedTimer);
      elapsedTimer = null;
      return;
    }
    const seconds = Math.floor((Date.now() - stepStarted) / 1000);
    const clock = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
    el("status-elapsed").textContent = FORM_WORDS.progress_panel["still-working"].replace("{clock}", clock);
  };
  // Show the progress line of the run. `sent` is the line the service sends:
  // its count of complete stages, its count of stages, its words
  // (webapp.progress) and the number of its last event. The stream and the
  // status answer both send lines, so the page keeps the line of the latest
  // event. Before the service sends a line, the page shows no words and the
  // bar shows no count, because only the service knows where a run starts and
  // how many stages it has.
  const processing = (sent, runId) => {
    const progress = el("analysis-progress");
    if (runId && progressRun !== runId) {
      progressRun = runId;
      sentLine = null;
      stepStatus = null;
      progress.removeAttribute("value");
      progress.removeAttribute("aria-valuetext");
    }
    if (sent) {
      progress.max = sent.count;
      progress.value = Math.max(progress.value, sent.stage);
      if (sent.seq > (sentLine?.seq ?? -1)) sentLine = sent;
    }
    const status = sentLine?.words ?? "";
    if (sentLine) {
      const complete = FORM_WORDS.progress_panel["stages-complete"].replace("{complete}", progress.value).replace("{count}", progress.max);
      progress.setAttribute("aria-valuetext", complete);
      el("status-text").textContent = `${complete} · ${status}`;
    } else {
      el("status-text").textContent = status;
    }
    if (status !== stepStatus) {
      stepStatus = status;
      stepStarted = Date.now();
    }
    elapsedTimer ??= setInterval(elapsed, 1000);
    elapsed();
  };
  const grouped = () => {
    showPanel("asked");
    if (current) metadata({...current, status: "awaiting-answers"});
    indexQuestions();
  };
  // The index beside the list, built by question_list.js. A click marks the
  // link as the current one.
  const indexQuestions = () => indexGroups(el("question-index"), el("list"), (box, link) => {
    el("question-index").querySelectorAll("a").forEach((item) => item.removeAttribute("aria-current"));
    link.setAttribute("aria-current", "true");
  });
  el("questions").addEventListener("change", indexQuestions);
  // Capture the entry route before live progress changes it to ?run=.
  const params = new URLSearchParams(location.search);
  queueMicrotask(() => {
    if (params.get("run")) open(params.get("run"));
    else if (params.get("view") === "analyses") library();
    fetch("/workspace/runs").then((response) => response.ok ? jsonOf(response) : []).then((runs) => {
      runs.slice(0, 5).forEach((run) => {
        const link = h("a", {}, run.name);
        link.href = "/?run=" + encodeURIComponent(run.run);
        el("recent-analyses").append(link);
      });
      // Each earlier analysis whose answers a new one can carry (ADR 0079).
      const reuse = document.getElementById("answers-from");
      if (reuse && runs.length) {
        runs.forEach((run) => {
          const option = h("option", {}, run.name);
          option.value = run.run;
          reuse.append(option);
        });
        // A form that the page kept at the end of a Session names its choice.
        if (runs.some((run) => run.run === reuse.dataset.kept)) reuse.value = reuse.dataset.kept;
        el("answers-from-field").hidden = false;
      }
    }).catch(() => message("Recent analyses are unavailable. You can still start a new analysis."));
  });
  return {showPanel, track, grouped, processing, open};
})();
