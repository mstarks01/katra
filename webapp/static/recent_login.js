// The recent-login prompt of a page with a write that needs a login in the
// last few minutes (ADR 0139). The page shows it at open when the server says
// that the window ends soon, and after a write that the server refused with
// `reauth-required`. The prompt sits in the save dock of a page that has one,
// and else at the top of the main column, where it sticks in the window. A
// refusal moves the focus to its button. The button logs in with a passkey of
// the session's account, or sends a session of an OIDC source through its
// provider, which opens the page again. A browser can refuse a passkey dialog
// that no click started, so the page never opens the dialog by itself.
//
// A passkey confirm keeps the page as it is: it runs the refused write again
// where the page gave one, and gives the focus back. A provider confirm opens
// the page again, so before it leaves, the page keeps its spot in
// `sessionStorage` (`keep`): the unsaved edits, the scroll position, and
// whether the refused write was the page's save. The entry names the page,
// the account and the revision of the edits. The next open of the page by
// that account puts the edits back, scrolls to the spot and starts the save
// again, which shows its confirmation; an entry of another revision puts
// nothing back. Each open of the page removes each entry of the page. A page
// never puts a typed key in its edits.
const recentLogin = (() => {
  const banner = document.createElement("div");
  banner.className = "problem recent-login";
  banner.setAttribute("role", "status");
  banner.hidden = true;
  const text = document.createElement("p");
  const confirmButton = button("Confirm your login", confirmLogin, "primary");
  const problem = document.createElement("p");
  banner.append(text, confirmButton, problem);
  const dock = document.getElementById("save-dock");
  if (dock) dock.prepend(banner);
  else document.getElementById("main").prepend(banner);
  // The write to send again after a passkey confirm, or null, and the element
  // that held the focus when the server refused it.
  let retry = null;
  let focused = null;
  // The page's spot (`keep`), or null.
  let spot = null;
  const PREFIX = "katra.recent-login:";
  const pageKey = () => `${PREFIX}${location.pathname}:`;

  // Keep the spot of the page before a provider login. True where the entry
  // is stored, so the page may leave with no warning.
  const keepSpot = () => {
    if (!spot) return false;
    try {
      sessionStorage.setItem(pageKey() + spot.account, JSON.stringify({
        account: spot.account,
        revision: spot.revision(),
        edits: spot.edits(),
        scroll: scrollY,
        resume: retry !== null && retry === spot.resume,
      }));
      return true;
    } catch {
      return false;
    }
  };
  // Open the provider's URL. A page with a kept spot leaves with no warning
  // of unsaved changes, because the next open puts them back.
  const leave = (url) => {
    if (keepSpot() && typeof leaveGuard !== "undefined") leaveGuard.leave(url);
    else location.assign(url);
  };

  // Confirms the login with a passkey, then sends the refused write again.
  async function confirmLogin() {
    problem.textContent = "";
    try {
      await passkeys.confirm(leave);
      banner.hidden = true;
      const again = retry;
      const back = focused;
      retry = null;
      focused = null;
      if (back?.isConnected && !back.disabled) back.focus({preventScroll: true});
      if (again) await again();
    } catch (error) {
      problem.textContent = error.message;
    }
  }
  // Show `words`, with the button where the person must log in.
  const offer = (words, withButton = true) => {
    text.textContent = words;
    confirmButton.hidden = !withButton;
    problem.textContent = "";
    banner.hidden = false;
  };
  const needed = () => {
    focused = document.activeElement;
    offer("This change needs a recent login. Confirm your login, then try again.");
    // A dialog that the refused write closes gives the focus back to its
    // opener, so the focus moves after the caller's next step.
    setTimeout(() => confirmButton.focus({preventScroll: true}));
  };

  // The entry of this page and `account`, read once. Each entry of the page
  // goes, so another account never reads it and none stays behind.
  const takeEntry = (account) => {
    try {
      const mine = pageKey() + account;
      const entry = sessionStorage.getItem(mine);
      for (const key of Object.keys(sessionStorage)) {
        if (key.startsWith(pageKey())) sessionStorage.removeItem(key);
      }
      const read = entry === null ? null : JSON.parse(entry);
      return read !== null && typeof read === "object" && read.account === account ? read : null;
    } catch {
      return null;
    }
  };

  return {
    // Offer the login after a write that the server refused for an old login.
    needed,
    // `data` is the page data: `recent_login_minutes` and `confirm_login`.
    atOpen: (data) => {
      if (!data.confirm_login) return;
      offer(`A change on this page needs a login in the last ${data.recent_login_minutes}`
        + " minutes, and yours ends soon. Confirm your login now, so that a change"
        + " does not stop halfway.");
    },
    // Whether the server refused `answer` for an old login; it then offers
    // the login. The page reads the answer's own message after it. `again`,
    // where the page gives it, sends the refused write again after the
    // confirm.
    refused: async (answer, again = null) => {
      if (answer.status !== 401) return false;
      const data = await jsonOf(answer.clone());
      if (data?.reason !== "reauth-required") return false;
      retry = again;
      needed();
      return true;
    },
    // Keep the spot of the page across a provider login, and put back the
    // spot that this account kept before. The page calls it once, after its
    // data loads.
    // - `account`: the account of the session (`login_account` of the page
    //   data).
    // - `revision()`: the revision that the edits rest on, or null for a page
    //   with none.
    // - `edits()`: the unsaved edits as JSON data, with no typed key.
    // - `apply(edits)`: put back the edits of an entry, whose values the page
    //   checks again; it gives the label of each key to type again.
    // - `resume`: the page's save. The open starts it again where the save
    //   was the refused write and no key waits to be typed again.
    keep(given) {
      if (typeof given.account !== "string") return;
      spot = given;
      const entry = takeEntry(given.account);
      if (!entry) return;
      if (entry.revision !== given.revision()) {
        if (entry.edits == null) return;
        offer("The saved values of this page changed while you logged in again, so"
          + ` ${brandName()} did not put back your unsaved changes. Make them again.`, false);
        return;
      }
      const retype = entry.edits == null ? [] : given.apply(entry.edits);
      if (Number.isFinite(entry.scroll)) scrollTo(0, entry.scroll);
      if (retype.length) {
        offer(`Type again: ${retype.join(", ")}. ${brandName()} does not keep a typed key while`
          + " you log in again. Then save.", false);
      } else if (entry.resume === true && given.resume) {
        given.resume();
      }
    },
  };
})();
