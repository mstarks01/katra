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
