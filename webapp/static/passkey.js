// The passkey steps of a page (ADR 0151): the WebAuthn options that the
// server sends become the browser's call, and the browser's answer goes back
// as JSON. The login, the setup, the Invitation and the Link Code pages and
// each page with a recent-login write read them.
const passkeys = (() => {
  const bytes = (text) => Uint8Array.from(
    atob(text.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((text.length + 3) % 4)),
    (c) => c.charCodeAt(0));
  const text64 = (buffer) => btoa(String.fromCharCode(...new Uint8Array(buffer)))
    .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  // A POST of `body` as JSON. A refusal throws its message and its reason.
  async function post(path, body) {
    const reply = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body || {})});
    const data = await reply.json().catch(() => ({}));
    if (!reply.ok) {
      const refused = new Error(data.message || "The request failed.");
      refused.reason = data.reason;
      throw refused;
    }
    return data;
  }
  // `created` and `asserted` leave `options` as the server sent them, so a
  // page can call them again after a cancel.
  // A device that holds a passkey of the account refuses a registration with
  // an `InvalidStateError`; `created` throws one message in its place, and
  // `next` names the step that the page offers.
  async function created(options, next = "Use another device.") {
    const publicKey = {...options, challenge: bytes(options.challenge),
      user: {...options.user, id: bytes(options.user.id)},
      excludeCredentials: (options.excludeCredentials || []).map((c) => ({...c, id: bytes(c.id)}))};
    let made;
    try { made = await navigator.credentials.create({publicKey}); }
    catch (error) {
      if (error.name !== "InvalidStateError") throw error;
      throw new Error(`This device already has a passkey of this account. ${next}`);
    }
    return {id: made.id, rawId: text64(made.rawId), type: made.type,
      response: {clientDataJSON: text64(made.response.clientDataJSON),
        attestationObject: text64(made.response.attestationObject),
        transports: made.response.getTransports ? made.response.getTransports() : []},
      clientExtensionResults: {}};
  }
  async function asserted(options) {
    const publicKey = {...options, challenge: bytes(options.challenge),
      allowCredentials: (options.allowCredentials || []).map((c) => ({...c, id: bytes(c.id)}))};
    const got = await navigator.credentials.get({publicKey});
    return {id: got.id, rawId: text64(got.rawId), type: got.type,
      response: {clientDataJSON: text64(got.response.clientDataJSON),
        authenticatorData: text64(got.response.authenticatorData),
        signature: text64(got.response.signature),
        userHandle: got.response.userHandle ? text64(got.response.userHandle) : null},
      clientExtensionResults: {}};
  }
  // A passkey login: a new session, whose login counts as recent (ADR 0139).
  async function logIn() {
    const options = await post("/login/options");
    return post("/login", {credential: await asserted(options)});
  }
  // A confirm of a recent login (ADR 0139): a passkey login that the server
  // allows only for the passkeys of this session's account. A passkey of
  // another account throws before the login, so this session stays. A
  // session of an OIDC source goes through its provider, which then opens
  // this page again.
  async function confirm() {
    const options = await post("/account/confirm/options");
    if (options.provider) {
      const started = await post("/account/confirm/oidc", {page: location.pathname});
      location.assign(started.next);
      return new Promise(() => {});
    }
    const allowed = options.allowCredentials.map((c) => c.id);
    const credential = await asserted(options);
    if (!allowed.includes(credential.id)) {
      throw new Error("This passkey is of another account, so Katra kept your session."
        + " Confirm with a passkey of this account.");
    }
    return post("/login", {credential});
  }
  // A new passkey on the caller's account. The answer names its ID.
  async function add() {
    const options = await post("/account/passkeys/options");
    return post("/account/passkeys", {credential: await created(options)});
  }
  return {post, created, logIn, confirm, add};
})();
