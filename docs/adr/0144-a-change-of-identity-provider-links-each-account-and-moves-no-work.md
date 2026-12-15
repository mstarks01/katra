# 144. A change of identity provider links each account and moves no work

- **Status**: accepted
- **Date**: 2026-11-27
- **Effort**: [#2414](https://github.com/mstarks01/katra/issues/2414), on the
  multi-user accounts map [#2404](https://github.com/mstarks01/katra/issues/2404)
- **Relates to**: [ADR 0137](0137-an-identity-source-admits-people-by-invitation-or-by-group.md),
  [ADR 0140](0140-authlib-runs-the-protocol-steps-and-katra-checks-the-tokens.md),
  [ADR 0141](0141-the-public-origin-decides-the-network-posture.md),
  [ADR 0143](0143-an-accounts-work-outlives-each-administrative-change.md),
  [ADR 0151](0151-a-person-logs-in-with-a-passkey-and-a-program-with-an-api-key.md)
- **Amended by**: [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md),
  [#2514](https://github.com/mstarks01/katra/issues/2514), by a ruling of the maintainer

## Context

An install can move its people from one **Identity Source** to another, such as
from one company provider to a new one. A provider can also keep its people
and change only its issuer URL. Each **Account** holds an owner ID, and each
object key starts with it (ADR 0065), so a change of provider must not change
the owner ID. An email match alone never links a new **Principal** to an
account, because a person can often set an email claim in some provider.

## Decision

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> The first release has one identity source for people. It builds only the
> check of a new source below and the Link Code for a lost passkey (ADR 0151).
> The link to a new source, the link page for an unknown identity, the file of
> Link Codes and the rules for a removal of a source wait for a later release.

**A change of provider links a new Principal to each existing account.** The
person keeps the account, its owner ID, its **Role**, its **Limit Override**
and its **Legal Hold**. The move of ADR 0143 serves only to give one person's
work to a different person.

**The service accepts two proofs for a link.** The first is a login with both
identities in one session. The second is a **Link Code**, which an
administrator makes for one account after a recent login (ADR 0139). The code
is 256 bits from the operating system's secure random source. The service
shows the code once, stores a digest, and lets it expire after 7 days, a
revoke or a disable of its account. The service refuses a link
of an identity that already belongs to another account. Each link writes an
audit record and gives a notice to the person.

> **Amended by [#2514](https://github.com/mstarks01/katra/issues/2514).** A change of the role of the
> account that made a Link Code, its disable and its delete revoke the code, as
> the amendment of [ADR 0137](0137-an-identity-source-admits-people-by-invitation-or-by-group.md) states.
> The write of a Link Code refuses a maker that cannot make it now, by the
> rule of the #2766 amendment of that ADR.

**A person links the new source by themselves while both sources are on.**
The administrator turns on the new source beside the old one, and both stay on
until an administrator turns the old one off. At each login, when another
source for people is on and the account has no Principal on it, the page
offers a link to that source, and the person can skip it. An administrator
page lists each account with no Principal on a chosen source, and one action
makes a Link Code for each of them. The service gives these codes to the
administrator once, as a file of account names and links. While the
**Passkey** source is on beside an OIDC source, each administrator page shows
a banner (ADR 0151).

**A mapped account stays bound to its source until an administrator removes
that source.** An account that a group mapping binds logs in only through that
source (ADR 0137). A link to another source with a mapping moves the binding
to that source (ADR 0147), and a link to a source with no mapping keeps the
binding. At the removal of the binding source, the account becomes unbound and
keeps its last role, until a login through a source with a mapping binds it
again. The removal form states this before the removal.

**An unknown identity on an open source gets a link page first.** The page
offers a login through another way in, which links the identity to that
account, the entry of a Link Code, and a new account. An invitation-only
source admits an unknown identity only with an Invitation or a Link Code. The page holds the identity only in the login record of ADR 0140, and
the service stores nothing about the person until a choice completes.

**A removal or a disable of a source warns and does not refuse.** The form
lists the accounts that have no other Principal and offers the file of Link
Codes. Only the last-administrator guard of ADR 0143 refuses the change. The
accounts and their work stay.

**A Principal belongs to its source, and a source keeps its issuer URL.** The
source and the `sub` claim identify a Principal. Nobody can edit the issuer URL
of a source. A provider with a new issuer URL is a new source, and each person
links it by themselves while both sources are on, or with a Link Code. A `sub`
value is unique only inside one issuer, so a login through a new issuer never
reaches an account through a Principal of the old issuer.

**A new OIDC source is a Pending Change with no time limit.** The save loads
the discovery document and checks the exact issuer, PKCE with `S256` and the
signing keys. When the document names a pushed authorization request endpoint
(RFC 9126), the save also sends one such request, which checks the client ID,
the client secret and the redirect URI together. The source then stays off
until an administrator logs in through it. That test login starts from an
administrator's session, and it makes an `administrator` account for the
provider identity, as an administrator **Invitation** does. When the identity
already has an account, the login only confirms the source. The setup and the
Settings page show the source as off until the test login, with a button that
starts it. A failed check or a failed test login changes nothing else.

> **Amended by [ADR 0154](0154-the-first-release-builds-one-source-one-instance-and-no-live-network-change.md).**
> The test login confirms the source and makes no account. On a source with a
> group mapping, the mapping gives the role at the first login. On an
> invitation-only source, the administrator sends an **Invitation** with the
> `administrator` role to their own identity.

## Considered options

- **A move of the work to a new account for each person.** Rejected: it changes
  each owner ID, copies each object in the install, adds a move to the history
  of work that did not change hands, and leaves the role, the override and the
  hold on the old account.
- **An administrator types the new issuer and `sub`, for one account or in a
  file.** Rejected: many providers make `sub` an opaque value, and one wrong
  row gives a person the wrong account with no proof from that person.
- **A match on a claim that the administrator trusts, such as an employee
  number.** Rejected: a person can sometimes edit such a claim in one of the
  two providers, which is the takeover path of an email match.
- **Two mappings that both set the role of one account.** Rejected: the role
  changes at each login when the two mappings disagree.
- **A change window that marks the new source as the replacement and ends on a
  set date.** Rejected: the old source then needs an automatic turn-off, which
  the guard of ADR 0143 can refuse when no administrator is present. A banner
  puts the same decision in front of an administrator.
- **A refusal to remove the old source while an account has no link.**
  Rejected: an account of a leaver never gets a link, so each such account
  would need a disable or a delete first.
- **An edit of the issuer URL that keeps each Principal, kept by one
  administrator login through the new issuer.** Rejected: the login proves
  that one `sub` matches, not that each `sub` names the same person. A
  provider that gives an old `sub` value to another person then gives that
  person an existing account, with its `administrator` role.
- **A new source that turns on at the save.** Rejected: a wrong redirect URI
  or a missing claim then shows only at the first member's login. Entra ID and
  Google name no pushed authorization request endpoint, so on them the save
  cannot check the client secret or the redirect URI.
- **A token request with a fake authorization code to check the client
  secret.** Rejected: only Keycloak shows that it checks the client before the
  code, so on other providers an `invalid_grant` answer does not prove a right
  secret, and Okta writes a security event for each bad secret (research
  [#2427](https://github.com/mstarks01/katra/issues/2427)).
- **A time limit on a new source.** Rejected: a new source replaces no working
  setting, so while it waits, each other login works as before.

## Consequences

A company whose old provider stops on a fixed date cannot use the login with
both identities, so each person gets a Link Code. A stolen Link Code gives the
account to the thief, as a stolen **Invitation** does. While two sources are on,
a person whom one directory removes can still log in through the other source,
until an administrator turns that source off or disables the account. A
provider that changes only its hostname makes each person link again. When the
old hostname stops before each person links, each remaining person needs a
Link Code.
