// The Files section: the Owner Files of the caller's account (ADR 0118). A
// file name and each value the server sends reach the page as text nodes,
// never as markup.
(() => {
  const el = (id) => document.getElementById(id);
  const limits = JSON.parse(el("files_limits").textContent);
  // The image upload: whether the service reads images, the extensions that
  // select it, and the most bytes of an image (katra.images).
  const images = JSON.parse(el("image_upload").textContent);
  const hasImageName = (name) => images.extensions.some((extension) => name.toLowerCase().endsWith(extension));
  const isImage = (name) => images.reads_images && hasImageName(name);
  el("image-hint").hidden = !images.reads_images;
  const cell = (text, className) => {
    const td = document.createElement("td");
    td.textContent = text;
    if (className) td.className = className;
    return td;
  };
  let files = [];
  let pending = null;
  let deleting = null;

  const show = (box, text) => {
    el(box).textContent = text;
    el(box).hidden = !text;
  };
  const atLimit = () => files.length >= limits.max_owner_files;

  // The filters, as on the Analyses page: the search reads the name, and
  // each select lists the values of the format table.
  const option = (value, text) => {
    const item = document.createElement("option");
    item.value = value;
    item.textContent = text;
    return item;
  };
  el("files-kind").append(...[...new Set(textFile.rows.flatMap((row) => row.kinds))]
    .map((kind) => option(kind, textFile.kindLabel(kind))));
  el("files-format").append(...textFile.rows.map((row) => option(row.format, row.label)));
  if (images.reads_images) el("files-format").append(option(images.format, images.format_label));

  // The words of the readings of an image file.
  const readingWords = (readings) => {
    if (readings.draft && readings.confirmed) return "Confirmed, with a draft to review";
    if (readings.draft) return "Draft to review";
    if (readings.confirmed) return "Confirmed";
    return "No reading";
  };

  const draw = () => {
    el("files-count").textContent = `${files.length} of ${limits.max_owner_files} files`;
    el("upload-file-button").disabled = atLimit();
    if (atLimit()) show("files-problem", textFile.refusals.at_limit);
    const text = el("files-search").value.toLocaleLowerCase();
    const kind = el("files-kind").value;
    const format = el("files-format").value;
    const shown = files.filter((file) => file.name.toLocaleLowerCase().includes(text)
      && (!kind || file.kind === kind)
      && (!format || file.format === format));
    el("files-table").hidden = !shown.length;
    el("files-empty").hidden = Boolean(shown.length);
    el("files-empty").textContent = files.length
      ? "No files match your filters."
      : `No files yet. Upload a transcript${images.reads_images ? ", a Mermaid diagram or a diagram image" : " or a Mermaid diagram"}.`;
    el("files-list").replaceChildren(...shown.map((file) => {
      const row = document.createElement("tr");
      const added = document.createElement("time");
      added.dateTime = file.created_at;
      added.textContent = new Date(file.created_at).toLocaleDateString(undefined, { dateStyle: "medium" });
      const when = document.createElement("td");
      when.append(added);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "quiet";
      remove.textContent = "Delete";
      remove.setAttribute("aria-label", `Delete ${file.name}`);
      remove.addEventListener("click", () => {
        deleting = file;
        el("delete-question").textContent = `Delete “${file.name}”?`;
        el("delete-dialog").showModal();
      });
      const actions = document.createElement("td");
      if (file.format === images.format) {
        const review = document.createElement("a");
        review.href = `/files/${encodeURIComponent(file.id)}/reading`;
        review.textContent = "Review";
        review.setAttribute("aria-label", `Review the reading of ${file.name}`);
        const state = document.createElement("span");
        state.className = "hint";
        state.textContent = ` ${readingWords(file.readings)} `;
        actions.append(review, state);
      }
      actions.append(remove);
      row.append(
        cell(file.name, "name"),
        cell(textFile.kindLabel(file.kind)),
        cell(file.format_label),
        cell(textFile.size(file.size_bytes), "size"),
        when,
        actions,
      );
      return row;
    }));
  };

  // An upload and a delete each read the list again. Only the answer to the
  // last read draws, so an older list never replaces a newer one.
  let loads = 0;
  const load = async () => {
    const asked = ++loads;
    const listed = await fetch("/workspace/files")
      .then((answer) => (answer.ok ? jsonOf(answer) : null), () => null);
    if (asked !== loads) return;
    if (!listed) {
      show("files-problem", "Could not load Files. Reload the page.");
      return;
    }
    files = listed;
    draw();
  };

  // A chosen file is read and checked in the browser, then named and kinded
  // in the dialog. The server checks it again before it keeps it.
  el("upload-file-button").addEventListener("click", () => el("file-input").click());
  let picks = 0;
  el("file-input").addEventListener("change", async () => {
    // Only the latest file that the person picks fills the dialog.
    const pick = ++picks;
    const [file] = el("file-input").files;
    el("file-input").value = "";
    if (!file) return;
    show("files-notice", "");
    if (atLimit()) {
      show("files-problem", textFile.refusals.at_limit);
      return;
    }
    if (isImage(file.name)) {
      pickImage(file, pick);
      return;
    }
    if (hasImageName(file.name)) {
      show("files-problem", images.off);
      return;
    }
    const read = await textFile.read(file, limits.max_bytes, "Files keeps");
    if (pick !== picks) return;
    if (read.error) {
      show("files-problem", read.error);
      return;
    }
    show("files-problem", "");
    pending = { row: read.row, text: read.text, kind: read.row.default_kind, image: null };
    el("upload-facts").textContent = `File: ${file.name} · ${read.row.label} · ${textFile.size(new TextEncoder().encode(read.text).length)}`;
    el("upload-name").value = file.name.slice(0, limits.name_chars);
    el("upload-name").maxLength = limits.name_chars;
    const choices = read.row.kinds.map((kind) => {
      const label = document.createElement("label");
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "upload-kind";
      radio.value = kind;
      radio.checked = kind === pending.kind;
      radio.addEventListener("change", () => { pending.kind = kind; });
      label.append(radio, ` ${textFile.kindLabel(kind)}`);
      return label;
    });
    const legend = el("upload-kinds").querySelector("legend");
    el("upload-kinds").replaceChildren(legend, ...choices);
    el("upload-kinds").hidden = read.row.kinds.length < 2;
    el("upload-fixed-kind").hidden = read.row.kinds.length > 1;
    el("upload-fixed-kind").textContent = `Kind: ${textFile.kindLabel(pending.kind)}. A ${read.row.label} file is always a ${pending.kind}.`;
    show("upload-problem", "");
    el("upload-dialog").showModal();
  });
  // The image upload whose read runs, and its name. A Cancel during the
  // read closes the dialog, but the service goes on with the read: the page
  // then stays on Files and says what the read gave.
  let reading = null;
  const cancelUpload = () => {
    if (reading && reading.sending === pending) {
      show("files-notice", `The service still reads “${reading.name}”. The page stays here. When the read ends, the page says whether the file is in Files.`);
      el("upload-save").disabled = false;
    }
    pending = null;
    el("upload-dialog").close();
  };
  el("upload-cancel").addEventListener("click", cancelUpload);
  // Escape closes the dialog as Cancel does.
  el("upload-dialog").addEventListener("cancel", cancelUpload);
  el("upload-save").addEventListener("click", async () => {
    if (!pending) return;
    const name = el("upload-name").value;
    if (!name.trim()) {
      show("upload-problem", "Give the file a name.");
      return;
    }
    el("upload-save").disabled = true;
    // The dialog can close and open on another file while this save runs:
    // the answer then changes only the list and the notice.
    const sending = pending;
    if (sending.image) {
      await saveImage(sending, name);
      return;
    }
    try {
      const saved = await fetch("/workspace/files", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, kind: sending.kind, format: sending.row.format, text: sending.text }),
      });
      if (!saved.ok) {
        const message = await messageOf(saved, "The service could not keep the file. Check Files before you upload again.");
        if (pending === sending) show("upload-problem", message);
        return;
      }
      const body = await jsonOf(saved);
      if (pending === sending) {
        pending = null;
        el("upload-dialog").close();
      }
      const removed = body?.removed_emoji ? ` Removed ${body.removed_emoji} emoji.` : "";
      show("files-notice", `“${body?.name ?? name}” is in Files.${removed}`);
      await load();
    } catch {
      if (pending === sending) show("upload-problem", "The connection was interrupted. Check Files before you upload again.");
    } finally {
      el("upload-save").disabled = false;
    }
  });

  // An image is read in the browser only as its bytes. The server decodes it
  // in its sandbox and refuses each image that it does not read.
  const pickImage = (file, pick) => {
    if (file.size > images.max_bytes) {
      show("files-problem", images.too_large);
      return;
    }
    const reader = new FileReader();
    reader.addEventListener("load", () => {
      if (pick !== picks) return;
      show("files-problem", "");
      // A data URL is "data:<type>;base64,<data>": the server takes the data.
      const data = String(reader.result).split(",", 2)[1] || "";
      pending = { row: null, text: null, kind: "diagram", image: data };
      el("upload-facts").textContent = `File: ${file.name} · Image · ${textFile.size(file.size)}`;
      el("upload-name").value = file.name.slice(0, limits.name_chars);
      el("upload-name").maxLength = limits.name_chars;
      el("upload-kinds").hidden = true;
      el("upload-fixed-kind").hidden = false;
      el("upload-fixed-kind").textContent = "Kind: Diagram. A model reads the image when you save it, and you then review the reading.";
      show("upload-problem", "");
      el("upload-dialog").showModal();
    });
    reader.addEventListener("error", () => {
      if (pick === picks) show("files-problem", "The page could not read this image. Choose it again.");
    });
    reader.readAsDataURL(file);
  };
  // The answer opens the review of the new file, unless the person
  // cancelled the dialog during the read: the page then stays on Files.
  const saveImage = async (sending, name) => {
    reading = { sending, name };
    show("upload-problem", "");
    el("upload-fixed-kind").textContent = "The model reads the image. This can take a minute.";
    // A line of the read's outcome: in the dialog while it stays open, and
    // above the list after a Cancel. A refusal with the service's message
    // (`known`) means that the service kept no file. Any other answer, or a
    // lost one, does not say, so the page says that it does not know and
    // reads the list again.
    const fault = (message, known) => {
      const line = known ? message : `The page does not know whether “${name}” is in Files. ${message}`;
      if (!known) load();
      if (pending === sending) {
        show("upload-problem", line);
        return;
      }
      show("files-notice", "");
      show("files-problem", known ? `“${name}” is not in Files. ${message} To try again, upload the image again.` : line);
    };
    try {
      const saved = await fetch("/workspace/files/images", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, data: sending.image }),
      });
      if (!saved.ok) {
        const message = await messageOf(saved, null);
        fault(message ?? "The answer did not come from the service. Check Files before you upload again.", message !== null);
        if (pending === sending) el("upload-fixed-kind").textContent = "Kind: Diagram.";
        return;
      }
      const body = await jsonOf(saved);
      if (pending === sending && body?.id) {
        window.location.assign(`/files/${encodeURIComponent(body.id)}/reading`);
        return;
      }
      if (pending === sending) {
        pending = null;
        el("upload-dialog").close();
        el("upload-save").disabled = false;
      }
      show("files-notice", `“${body?.name ?? name}” is in Files. Select Review to check its reading.`);
      await load();
    } catch {
      fault("The connection was interrupted. Check Files before you upload again.", false);
    } finally {
      if (reading && reading.sending === sending) reading = null;
      // A Cancel during the read gave Save back to the next upload.
      if (pending === sending) el("upload-save").disabled = false;
    }
  };

  el("delete-cancel").addEventListener("click", () => {
    deleting = null;
    el("delete-dialog").close();
  });
  el("delete-go").addEventListener("click", async () => {
    const file = deleting;
    deleting = null;
    el("delete-dialog").close();
    if (!file) return;
    try {
      const removed = await fetch(`/workspace/files/${encodeURIComponent(file.id)}`, { method: "DELETE" });
      if (!removed.ok && removed.status !== 404) {
        show("files-problem", await messageOf(removed, "The service could not delete the file. Reload the page."));
        return;
      }
    } catch {
      show("files-problem", "The connection was interrupted. Check Files before you delete again.");
      return;
    }
    show("files-problem", "");
    show("files-notice", `“${file.name}” is deleted. The analyses that used it keep their copy.`);
    await load();
  });

  el("files-search").addEventListener("input", draw);
  el("files-kind").addEventListener("change", draw);
  el("files-format").addEventListener("change", draw);

  load();
})();
