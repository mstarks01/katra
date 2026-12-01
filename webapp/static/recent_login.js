// The recent-login banner of a page with a write that needs a login in the
// last few minutes (ADR 0139). The page shows it at open when the server says
// that the window ends soon, and after a write that the server refused with
// `reauth-required`. Its button logs in with a passkey of the session's
// account and opens the page again, or sends a session of an OIDC source
// through its provider, which opens the page again. A browser can refuse a
// passkey dialog that no click started, so the page never opens the dialog
// by itself.
const recentLogin = (() => {
  const banner = document.createElement("div");
  banner.className = "problem";
  banner.setAttribute("role", "status");
  banner.hidden = true;
  const text = document.createElement("p");
  const button = document.createElement("button");
  button.type = "button";
  button.className = "primary";
  button.textContent = "Confirm your login";
  const problem = document.createElement("p");
  banner.append(text, button, problem);
  document.getElementById("main").prepend(banner);
  button.addEventListener("click", async () => {
    problem.textContent = "";
    try {
      await passkeys.confirm();
      location.reload();
    } catch (error) {
      problem.textContent = error.message;
    }
  });
  const offer = (words) => {
    text.textContent = words;
    banner.hidden = false;
  };
  const needed = () => offer(
    "This change needs a recent login. Confirm your login, then try again.");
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
    // the login. The page reads the answer's own message after it.
    refused: async (answer) => {
      if (answer.status !== 401) return false;
      const data = await jsonOf(answer.clone());
      if (data?.reason !== "reauth-required") return false;
      needed();
      return true;
    },
  };
})();
