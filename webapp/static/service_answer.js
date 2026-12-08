// The JSON body of an answer, or null where the answer is not JSON, such as a
// plain error page of a proxy.
const jsonOf = (answer) => answer.json().catch(() => null);

// The message of a body of this service, or null: of a refusal, of a failed
// reading or of an event of a run. The service's message is a non-empty
// string; any other value is not the service's. Every page reads a message
// through it.
const refusalMessage = (body) => (typeof body?.message === "string" && body.message ? body.message : null);

// The message of a refused request to this service, or `fallback` where the
// answer is not the service's JSON, such as a plain error page of a proxy.
const messageOf = async (answer, fallback) => refusalMessage(await jsonOf(answer)) ?? fallback;

// The line of a page for an answer of another shape than the service sends.
const UNEXPECTED_ANSWER = "The service did not answer as expected.";

// The place that an answer of this service sends the page to, or null. The
// browser's URL parser decides, as `location.assign` parses the same string:
// the parser removes each tab, line feed and carriage return before it
// parses, and it reads a "\" as a "/". The service names a path of this site:
// a string that starts with "/" and parses to this page's origin. An answer
// that starts a login through an identity provider names the provider's
// https URL; `provider` allows a string that parses on its own, with no base,
// to an https URL with a host too. A string that does not parse is null.
// Chromium parses "https:// x" to the host "%20x", where the URL Standard
// refuses it, so a host with a "%" is null too. Every page reads `next`
// through it.
const nextOf = (body, {provider = false} = {}) => {
  const next = body?.next;
  if (typeof next !== "string") return null;
  const parsed = (text, base) => { try { return new URL(text, base); } catch { return null; } };
  if (next.startsWith("/") && parsed(next, location.origin)?.origin === location.origin) return next;
  const url = provider ? parsed(next) : null;
  return url?.protocol === "https:" && url.host !== "" && !url.host.includes("%") ? next : null;
};
