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
// service names a path of this site: a string that starts with one "/" and
// not with "//" or "/\", which a browser reads as another host. An answer
// that starts a login through an identity provider names the provider's
// https URL; `provider` allows that shape too. Every page reads `next`
// through it.
const nextOf = (body, {provider = false} = {}) => {
  const next = body?.next;
  if (typeof next !== "string") return null;
  if (/^\/(?![/\\])/.test(next)) return next;
  return provider && /^https:\/\/[^/\\]/i.test(next) ? next : null;
};
