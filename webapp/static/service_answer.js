// The JSON body of an answer, or null where the answer is not JSON, such as a
// plain error page of a proxy.
const jsonOf = (answer) => answer.json().catch(() => null);

// The message of a refusal body of this service, or null. The service's
// message is a non-empty string; any other value is not the service's.
const refusalMessage = (body) => (typeof body?.message === "string" && body.message ? body.message : null);

// The message of a refused request to this service, or `fallback` where the
// answer is not the service's JSON, such as a plain error page of a proxy.
// The form page, Files, Controls and the report page read each refusal
// through it.
const messageOf = async (answer, fallback) => refusalMessage(await jsonOf(answer)) ?? fallback;
