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
  // A POST of `body` as JSON. A refusal throws its message and its reason,
  // and a request that gets no answer throws NO_APP_ANSWER.
  async function post(path, body) {
    const reply = await sendRequest(path, {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body || {})}, () => { throw new Error(NO_APP_ANSWER); });
    const data = (await jsonOf(reply)) || {};
    if (!reply.ok) {
      const refused = new Error(refusalMessage(data) ?? "The request failed.");
      refused.reason = data.reason;
      throw refused;
    }
    return data;
  }
  const object = (value) => typeof value === "object" && value !== null && !Array.isArray(value);
  const base64url = (value) => typeof value === "string" && /^[A-Za-z0-9_-]+$/.test(value);
  // The WebAuthn options of an answer, or a throw of the page's line. The
  // browser call needs a `challenge` as a base64url string. A registration
  // (`kind` "create") also needs an `rp` object, a `user` whose `id` is a
  // base64url string and whose `name` and `displayName` are strings, and a
  // list of `pubKeyCredParams`. The list of credentials
  // (`excludeCredentials` or `allowCredentials`) is absent or a list of
  // objects whose `id` is a base64url string. Every WebAuthn call reads its
  // options through it.
  function expected(options, kind) {
    const listed = object(options)
      ? options[kind === "create" ? "excludeCredentials" : "allowCredentials"] : null;
    const shaped = object(options) && base64url(options.challenge)
      && (listed === undefined
        || (Array.isArray(listed) && listed.every((c) => object(c) && base64url(c.id))))
      && (kind !== "create" || (object(options.rp) && object(options.user)
        && base64url(options.user.id) && typeof options.user.name === "string"
        && typeof options.user.displayName === "string" && Array.isArray(options.pubKeyCredParams)));
    if (!shaped) throw new Error(UNEXPECTED_ANSWER);
    return options;
  }
  // `created` and `asserted` leave `options` as the server sent them, so a
  // page can call them again after a cancel.
  // A device that holds a passkey of the account refuses a registration with
  // an `InvalidStateError`; `created` throws one message in its place, and
  // `next` names the step that the page offers.
  async function created(options, next = "Use another device.") {
    expected(options, "create");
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
    expected(options, "get");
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
  // this page again: `leave` opens the provider's URL.
  async function confirm(leave) {
    const options = await post("/account/confirm/options");
    if (options.provider) {
      const started = await post("/account/confirm/oidc", {page: location.pathname});
      const next = nextOf(started, {provider: true});
      if (next === null) throw new Error(UNEXPECTED_ANSWER);
      leave(next);
      return new Promise(() => {});
    }
    const allowed = (expected(options, "get").allowCredentials || []).map((c) => c.id);
    const credential = await asserted(options);
    if (!allowed.includes(credential.id)) {
      throw new Error(`This passkey is of another account, so ${brandName()} kept your session.`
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
