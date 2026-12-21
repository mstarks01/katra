// The JSON body of an answer, or null where the answer is not JSON, such as a
// plain error page of a proxy.
const jsonOf = (answer) => answer.json().catch(() => null);

// A value of an answer that is a string with text, or null.
const nonEmptyText = (value) => (typeof value === "string" && value ? value : null);

// The message of a body of this service, or null: of a refusal, of a failed
// reading or of an event of a run. The service's message is a non-empty
// string; any other value is not the service's. Every page reads a message
// through it.
const refusalMessage = (body) => nonEmptyText(body?.message);

// The message of a refused request to this service, or `fallback` where the
// answer is not the service's JSON, such as a plain error page of a proxy.
const messageOf = async (answer, fallback) => refusalMessage(await jsonOf(answer)) ?? fallback;

// The display name of the app, from the `data-brand` attribute that the server
// writes on the page's body. A page shows it as text, never as markup. A page
// with no name raises, so no message says "undefined".
const brandName = () => {
  const name = document.body.dataset.brand;
  if (!name) throw new Error("The page holds no data-brand.");
  return name;
};

// The line of a page for an answer of another shape than the service sends.
const UNEXPECTED_ANSWER = "The service did not answer as expected.";

// The line of a page where a request got no answer from the app.
const NO_APP_ANSWER = "The app did not answer. Check that it runs, then try again.";

// Sends `init` to `url`. The answer, or null where the app did not answer,
// after `unanswered` runs. The scripts of the Settings, Frameworks,
// Sign-in, Accounts, Account, Audit, own account and Sessions pages, the
// sidebar log out and each passkey POST send each request through it, or
// through a function of `saveFlow` that calls it.
const sendRequest = async (url, init, unanswered) => {
  try {
    return await fetch(url, init);
  } catch {
    unanswered();
    return null;
  }
};

// The URL that an answer of this service sends the page to, or null. The
// browser's URL parser decides, and the page opens the `href` that it gives,
// so the check and the navigation read one URL. The parser removes each tab,
// line feed and carriage return before it parses, and it reads a "\" as a
// "/". The service names a path of this site: a string that starts with "/"
// and parses, against this page's origin, to that origin. An answer that
// starts a login through an identity provider names the provider's https
// URL; `provider` allows a string that parses on its own, with no base, to an
// https URL with a host too. Chromium parses "https:// x" to the host "%20x",
// where the URL Standard refuses it, so a host with a "%" is null too. A
// string that does not parse is null. Every page reads `next` through it.
const nextOf = (body, {provider = false} = {}) => {
  const next = body?.next;
  if (typeof next !== "string") return null;
  const parsed = (text, base) => { try { return new URL(text, base); } catch { return null; } };
  const path = next.startsWith("/") ? parsed(next, location.origin) : null;
  if (path?.origin === location.origin) return path.href;
  const url = provider ? parsed(next) : null;
  return url?.protocol === "https:" && url.host !== "" && !url.host.includes("%") ? url.href : null;
};
