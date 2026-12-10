// The warning before a person leaves an administration page that holds unsaved
// changes. A page calls `leaveGuard.watch(count)` once, where `count()` gives
// the number of its unsaved changes, and `leaveGuard.update()` after each
// change of that number that no input or change event carries. A page whose
// changes are form fields fills each field with `keep` and counts the fields
// with `edited`.
// While the count is over 0, a click on a link to another page of the app asks
// in the shared confirmation (confirm_dialog.js), and the browser warns before
// a reload, a closed tab or a link out of the app (`beforeunload`). The page
// holds the `beforeunload` handler only while the count is over 0.
// A link that only scrolls the page never asks. A form submit never leaves an
// administration page, because its policy holds `form-action 'none'`.
const leaveGuard = (() => {
  let count = () => 0;
  let armed = false;

  const warn = (event) => {
    event.preventDefault();
    event.returnValue = "";
  };
  const arm = (on) => {
    if (on === armed) return;
    armed = on;
    if (on) addEventListener("beforeunload", warn);
    else removeEventListener("beforeunload", warn);
  };
  const update = () => arm(count() > 0);

  // The words of a number of unsaved changes.
  const unsavedText = (number) => (number === 1 ? "1 unsaved change" : `${number} unsaved changes`);
  // Resolves true when nothing waits or the person chooses to leave.
  const ask = () => {
    const unsaved = count();
    if (!unsaved) return Promise.resolve(true);
    return confirmAction({
      title: "Leave this page?",
      body: `Your ${unsavedText(unsaved)} will be lost.`,
      cancel: "Stay",
      action: "Leave",
      final: "",
    });
  };
  // Open `url` with no browser warning, for a navigation that the person chose.
  const leave = (url) => {
    arm(false);
    location.assign(url);
  };

  // A link to another page of the app. A link that opens elsewhere (a new tab,
  // a download, another origin) or that only scrolls this page is not one.
  const appLink = (event) => {
    if (event.defaultPrevented || event.button !== 0) return null;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return null;
    const link = event.target.closest?.("a[href]");
    if (!link || (link.target && link.target !== "_self") || link.hasAttribute("download")) return null;
    const url = new URL(link.href);
    if (url.origin !== location.origin) return null;
    const scrolls = url.pathname === location.pathname && url.search === location.search && url.hash !== "";
    return scrolls ? null : link;
  };

  document.addEventListener("click", async (event) => {
    const link = appLink(event);
    if (!link || !count()) return;
    event.preventDefault();
    if (await ask()) leave(link.href);
    else link.focus();
  });
  document.addEventListener("input", update);
  document.addEventListener("change", update);

  // How many of `fields` differ from the value that `keep` put in them: an
  // input or a textarea against its default value, a select against its
  // default option.
  const edited = (fields) => fields.filter((field) => {
    if (!(field instanceof HTMLSelectElement)) return field.value !== field.defaultValue;
    const initial = [...field.options].find((option) => option.defaultSelected) ?? field.options[0];
    return field.value !== (initial?.value ?? "");
  }).length;
  // Put `value` in `field` as the value that holds no change.
  const keep = (field, value) => {
    field.value = value;
    if (field instanceof HTMLSelectElement) {
      for (const option of field.options) option.defaultSelected = option.selected;
    } else {
      field.defaultValue = value;
    }
  };

  return {
    watch(counter) {
      count = counter;
      update();
    },
    update,
    unsavedText,
    ask,
    leave,
    edited,
    keep,
  };
})();

