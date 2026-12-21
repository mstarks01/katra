(() => {
  const workspace = document.querySelector(".workspace");
  const toggle = document.getElementById("sidebar-toggle");
  const key = "katra-sidebar-collapsed";

  // The page a link opens is the current page; the root serves several views,
  // so its links mark none. Each page with the Settings menu belongs to
  // Settings.
  const here = document.getElementById("admin-menu") ? "/settings" : location.pathname;
  document.querySelectorAll("#sidebar-navigation a").forEach((link) => {
    if (link.pathname !== "/" && link.pathname === here) {
      link.setAttribute("aria-current", "page");
    }
  });

  const setCollapsed = (collapsed) => {
    workspace.classList.toggle("sidebar-collapsed", collapsed);
    toggle.setAttribute("aria-expanded", String(!collapsed));
    const label = collapsed ? "Expand sidebar" : "Collapse sidebar";
    toggle.setAttribute("aria-label", label);
    toggle.title = label;
    // A collapsed link or button shows only its icon, so its title names it
    // on hover.
    document.querySelectorAll("#sidebar-navigation > a").forEach((item) => {
      if (collapsed) item.title = item.textContent;
      else item.removeAttribute("title");
    });
  };

  // "Log out" ends the Session, and the login page opens (ADR 0139). A page
  // with unsaved changes (leave_guard.js) asks first. A log out that gets no
  // answer keeps the page, opens the sidebar and shows NO_APP_ANSWER under
  // its foot.
  const logout = document.getElementById("logout");
  if (logout) {
    const problem = document.getElementById("logout-problem");
    logout.addEventListener("click", async () => {
      const guard = typeof leaveGuard === "undefined" ? null : leaveGuard;
      if (guard && !(await guard.ask())) return;
      problem.hidden = true;
      const reply = await sendRequest("/logout", {method: "POST"}, () => {
        // By hand and not through dom.js `show`: the page that the app shows
        // before it is ready loads no dom.js.
        setCollapsed(false);
        problem.textContent = NO_APP_ANSWER;
        problem.hidden = false;
      });
      if (!reply) return;
      const next = nextOf(await jsonOf(reply)) ?? "/login";
      if (guard) guard.leave(next);
      else location.assign(next);
    });
  }

  // The theme switch: the reader's choice for every page. theme.js keeps it
  // in the browser and sets it before each page draws. The button of the
  // theme the page shows is pressed.
  const themeButtons = [...document.querySelectorAll("[data-theme-choice]")];
  const shown = () => {
    const chosen = document.documentElement.dataset.theme;
    if (chosen) return chosen;
    return matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  };
  const showTheme = () => themeButtons.forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.themeChoice === shown()));
  });
  showTheme();
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", showTheme);
  themeButtons.forEach((button) => button.addEventListener("click", () => {
    window.katraTheme.choose(button.dataset.themeChoice);
    showTheme();
  }));

  try {
    setCollapsed(localStorage.getItem(key) === "true");
  } catch {
    setCollapsed(false);
  }
  toggle.addEventListener("click", () => {
    const collapsed = !workspace.classList.contains("sidebar-collapsed");
    setCollapsed(collapsed);
    try { localStorage.setItem(key, String(collapsed)); } catch { /* Keep the current page state. */ }
  });
})();
