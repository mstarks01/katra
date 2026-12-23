# Review sitting — is `22-multihomed-firewall`'s reference list right?

`evals/BLESSING.md` step 6, over `evals/corpus/22-multihomed-firewall`.

**A shop network whose one firewall joins the internet, a DMZ and a LAN** — domain `on-premises web shop`.

**What you are checking.** Not whether two write-ups are the same threat — the
identity rule decides that mechanically. This asks the question underneath:
**do these reference sets describe what could actually go wrong with this
system?** If a set misses a whole class of attack, the tool scores full marks
for missing it too, and nothing in the repo would ever say so.

## The one rule

**Read Part 1 and write your own list before you open Part 2.** If you read
the recorded threats first you will find them reasonable, and the sitting
measures nothing. Your list does not have to be good or complete — it only has
to be yours, written first.

Roughly an hour.

---

## Part 1 — the system

### Network notes (description)

> Shop network: notes for the threat model, from the IT team.
>
> We sell garden tools online. The shop runs on our own servers, in a rack in
> our office. The diagram beside these notes shows the same network.
>
> Networks
> - We have three networks: the internet, the DMZ and the LAN.
> - Customers reach us from the internet, with a browser or with our phone app.
> - The router connects us to our internet provider. It is outside the
>   firewall, on the internet side. The router sends all inbound traffic to the
>   firewall.
> - The web server is in the DMZ.
> - The app server and the order database are in the LAN.
>
> The firewall
> - The firewall has three interfaces. eth0 faces the internet and connects to
>   the router. eth2 faces the DMZ. eth1 faces the LAN.
> - The firewall is the only path between the three networks. It is not in any
>   one of them: it has one interface in each.
> - The firewall forwards port 443 from eth0 to the web server on eth2.
> - The firewall also forwards port 8443 from eth0 to the app server on eth1, so
>   that the phone app can call the order API. This rule accepts calls from any
>   address on the internet.
> - The rule for port 8443 lets through every call that the order API takes, not
>   only the calls that the phone app needs.
> - The web server calls the order API on port 8443 to place orders and to read
>   stock. These calls go into the firewall on eth2 and out on eth1.
> - With each order, the web server sends the customer's name, postal address
>   and phone number to the order API.
> - The firewall keeps no log of the connections it forwards.
>
> The servers
> - The web server serves the shop's web pages to customers.
> - The app server runs the order API. It holds the order logic and the stock
>   levels.
> - The app server keeps orders and customer details in the order database:
>   names, postal addresses and phone numbers.
> - The app server logs each order with its time, and nothing about where the
>   call came from.
>
> Not recorded
> - Nobody wrote down whether the order API asks callers to sign in.
> - Nobody wrote down whether the traffic on any of these connections is
>   encrypted, or how the order database is protected at rest.

### Network diagram (diagram)

> flowchart LR
>     subgraph internet["Trust zone: internet"]
>         cloud["Internet (customers)"]
>         router("router")
>     end
>     firewall("firewall (eth0: internet, eth2: DMZ, eth1: LAN)")
>     subgraph dmz["Trust zone: DMZ"]
>         web("web server")
>     end
>     subgraph lan["Trust zone: LAN"]
>         app("app server (order API)")
>         db[("order database")]
>     end
>     cloud -->|"inbound traffic"| router
>     router -->|"forward traffic (into eth0, from the internet)"| firewall
>     firewall -->|"web requests (port 443, out of eth2 to the DMZ)"| web
>     web -->|"order API calls (port 8443, into eth2 from the DMZ)"| firewall
>     firewall -->|"order API calls (port 8443, out of eth1 to the LAN)"| app
>     app -->|"orders and customers"| db

### What the model says is in it

Not part of the question, but the records cite these names, so you need them.

**External entities**

| id | kind | zone |
|---|---|---|
| entity:internet | human | boundary:internet |

**Processes**

| id | exposure | interface | zone | technology |
|---|---|---|---|---|
| process:router | internet-facing | unknown | boundary:internet | unknown |
| process:firewall | internet-facing | unknown | unknown | unknown |
| process:web-server | internet-facing | web | boundary:dmz | unknown |
| process:app-server | internet-facing | unknown | boundary:lan | unknown |

**Data stores**

| id | zone | at rest | classification |
|---|---|---|---|
| store:order-database | boundary:lan | unknown | unknown |

**Data flows**

| id | source | destination | protocol | authentication | in transit |
|---|---|---|---|---|---|
| flow:entity:internet>process:router>inbound-traffic | entity:internet | process:router | unknown | unknown | unknown |
| flow:process:router>process:firewall>forward-traffic | process:router | process:firewall | unknown | unknown | unknown |
| flow:process:firewall>process:web-server>web-requests | process:firewall | process:web-server | unknown | unknown | unknown |
| flow:process:web-server>process:firewall>order-api-calls | process:web-server | process:firewall | unknown | unknown | unknown |
| flow:process:firewall>process:app-server>order-api-calls | process:firewall | process:app-server | unknown | unknown | unknown |
| flow:process:app-server>store:order-database>orders-and-customers | process:app-server | store:order-database | unknown | unknown | unknown |

**Trust boundaries**

| id | kind |
|---|---|
| boundary:internet | network |
| boundary:dmz | network |
| boundary:lan | network |

**Recorded notes** — hedges, probed gaps and source disagreements live here, so read them before the sets.

- `process:firewall` — The source places the firewall in none of the three networks: it has one interface in each. So no one trust zone is true for it, and its trust_zone stays unknown (ADR 0039).
- `process:app-server` — Nobody wrote down whether the order API asks callers to sign in. The firewall forwards port 8443 to it from any address on the internet.
- `store:order-database` — The source states that nobody wrote down how the order database is protected at rest.
- `flow:process:router>process:firewall>forward-traffic` — This flow ends at eth0. The source states that nobody wrote down whether the traffic on any connection is encrypted.
- `flow:process:firewall>process:web-server>web-requests` — This flow starts at eth2. The source names the port and not the protocol.
- `flow:process:web-server>process:firewall>order-api-calls` — This flow ends at eth2. The source names the port and not the protocol.
- `flow:process:firewall>process:app-server>order-api-calls` — This flow starts at eth1. Nobody wrote down whether the order API asks callers to sign in.
- `flow:process:app-server>store:order-database>orders-and-customers` — The source says that the app server keeps the orders there. It does not say what the app server reads back.

### Your list

Write what could go wrong. Anything: an attack, a missing control, a question
the text does not answer. Bullet points, in any order, no need to sort by
category.

```
-
-
-
```

---

## Part 2 — the 8 recorded ASVS records

The narrower question, per record: **does this requirement apply to this system, and does the input show it satisfied?** An ASVS claim rules applicability and never a pass.


### authorization

**A1.** `V8.2.1` — Nothing states that the order API lets a caller use only the functions it has a right to, and the firewall sends it every call from any address on the internet.

- `process:app-server`, `flow:process:router>process:firewall>forward-traffic`, `flow:process:firewall>process:app-server>order-api-calls`
- Internet to LAN, through the firewall. Nobody wrote down whether the order API asks callers to sign in, so a fuller description can answer it.

> mark:


### authentication

**A2.** `V6.1.1` — Nobody wrote down how the order API defends against automated attacks on its sign-in, or whether it has one, and the firewall opens it to any address on the internet.

- `process:app-server`, `flow:process:firewall>process:app-server>order-api-calls`
- Stated as not recorded: nobody wrote down whether the order API asks callers to sign in. BLESSING.md gives this shape as gap-from-prose for V6.1.1.

> mark:


### secure-coding-and-architecture

**A3.** `V15.2.3` — The port 8443 forward opens every function of the order API to the internet, where the phone app needs only some of them.

- `process:firewall`, `flow:process:router>process:firewall>forward-traffic`, `flow:process:firewall>process:app-server>order-api-calls`
- Stated outright: the rule lets through every call that the order API takes, not only the calls that the phone app needs.

> mark:


### configuration

**A4.** `V13.2.1` — Nothing states that the web server proves who it is when it calls the order API from the DMZ.

- `flow:process:web-server>process:firewall>order-api-calls`, `flow:process:firewall>process:app-server>order-api-calls`
- DMZ to LAN, through the firewall. The source says nothing about how the app server knows a call comes from the web server.

> mark:


### secure-communication

**A5.** `V12.2.1` — Nothing states that customers reach the web server over TLS; the source names only port 443.

- `flow:process:router>process:firewall>forward-traffic`, `flow:process:firewall>process:web-server>web-requests`
- Internet to DMZ, through the firewall. A port is not a protocol, and nobody wrote down whether any connection is encrypted.

> mark:

**A6.** `V12.3.1` — Nothing states that the order API calls and the app server's connection to the order database are encrypted.

- `flow:process:web-server>process:firewall>order-api-calls`, `flow:process:firewall>process:app-server>order-api-calls`, `flow:process:app-server>store:order-database>orders-and-customers`
- Stated as not recorded: nobody wrote down whether the traffic on any of these connections is encrypted.

> mark:


### security-logging-and-error-handling

**A7.** `V16.2.1` — The order log holds the time of each order and nothing about where the call came from.

- `process:app-server`
- Stated outright for the app server.

> mark:


### data-protection

**A8.** `V14.1.1` — Nothing states a protection level for the customers' names, postal addresses and phone numbers in the order database.

- `store:order-database`
- The source names the data and says nothing about how it is classified.

> mark:

## Part 3 — the 16 recorded STRIDE threats

Only after your own list exists.

For each, mark one of:

- `agree` — a real finding against this system, worth reporting.
- `reject` — overstated, unsupported by the text, or not really a finding here.
- `duplicate` — the same finding as another entry on this list, by number.
- `unsure` — you read it and cannot decide. It is a real answer: say it rather
  than pick one of the other three to get past the entry.

Then, at the end of the last part, note anything on **your** list that is not
on either of them. That is the finding this sitting exists for.


### spoofing

**1.** An attacker on the internet calls the order API through the firewall's port 8443 forward and passes as the phone app or the web server.

- `flow:process:router>process:firewall>forward-traffic`, `flow:process:firewall>process:app-server>order-api-calls`, `process:app-server`
- severity: medium/high · verb: `impersonate`
- Internet to LAN, through the firewall. The forward accepts calls from any address, and nobody wrote down whether the order API asks callers to sign in.

> mark:

**2.** An attacker on the internet calls the order API through the port 8443 forward and places orders in another customer's name, if the API accepts a customer identity that it does not verify.

- `flow:process:router>process:firewall>forward-traffic`, `flow:process:firewall>process:app-server>order-api-calls`, `process:app-server`, `store:order-database`
- severity: medium/high · verb: `impersonate`
- Internet to LAN, through the firewall. The forward accepts calls from any address, and nobody wrote down whether the order API asks callers to sign in. So nothing shows that the API checks the customer identity in an order.

> mark:


### tampering

**3.** If the order API fails to enforce permissions on port 8443, an internet caller could submit unauthorized orders through the firewall directly to the app server, altering order records and stock levels.

- `flow:process:router>process:firewall>forward-traffic`, `flow:process:firewall>process:app-server>order-api-calls`, `store:order-database`, `process:app-server`
- severity: medium/high · verb: `alter`
- Internet to LAN, through the firewall. The rule lets through every call that the order API takes, and nobody wrote down whether the order API asks callers to sign in. The app server holds the stock levels, so the claim names it.

> mark:

**4.** An attacker on the internet path between a customer and the router changes the customer's traffic in flight before it reaches the web server or the app server.

- `flow:entity:internet>process:router>inbound-traffic`
- severity: low/medium · verb: `alter-in-transit`
- On the path across the internet, which the shop does not control. Nobody wrote down whether any connection is encrypted.

> mark:

**5.** An attacker who controls the DMZ web server could use its permitted API access to submit fictitious orders, and if the app server reserves stock when it accepts orders, those reservations could leave items unavailable to legitimate customers.

- `flow:process:web-server>process:firewall>order-api-calls`, `flow:process:firewall>process:app-server>order-api-calls`, `process:app-server`
- severity: low/medium · verb: `forge`
- DMZ to LAN, through the firewall. The web server calls the order API to place orders, and the app server holds the stock levels. The source does not say whether the app server reserves stock when it accepts an order, so the claim states that as a condition.

> mark:

**6.** If order API calls lack integrity protection, an attacker on the path from the DMZ web server through the firewall to the LAN app server could change a delivery address before the API receives the order.

- `flow:process:web-server>process:firewall>order-api-calls`, `flow:process:firewall>process:app-server>order-api-calls`
- severity: low/medium · verb: `alter-in-transit`
- DMZ to LAN, through the firewall. The web server sends the customer's postal address with each order, and nobody wrote down whether the calls are encrypted.

> mark:

**7.** If the database connection lacks integrity protection, an attacker on the LAN path between the app server and the order database could alter order details in transit before the database stores them.

- `flow:process:app-server>store:order-database>orders-and-customers`
- severity: low/medium · verb: `alter-in-transit`
- Inside the LAN. The app server writes orders to the order database, and nobody wrote down whether the traffic on this connection is encrypted.

> mark:


### repudiation

**8.** An attacker on the internet places or changes orders through the port 8443 forward, and no record says that the calls came from the internet and not from the web server.

- `flow:process:firewall>process:app-server>order-api-calls`, `process:firewall`, `process:app-server`
- severity: medium/medium · verb: `unattributable`
- Stated outright: the firewall keeps no log of what it forwards, and the app server logs each order with its time and nothing about where the call came from.

> mark:


### information-disclosure

**9.** An attacker on the internet calls the order API through the port 8443 forward and gets customers' names, postal addresses and phone numbers back from the app server in the LAN.

- `flow:process:router>process:firewall>forward-traffic`, `flow:process:firewall>process:app-server>order-api-calls`, `process:app-server`
- severity: medium/high · verb: `elicit`
- Internet to LAN, through the firewall. The forward accepts any address and every call, and the order API holds the customer details.

> mark:

**10.** An attacker on the DMZ or the LAN reads the customer details in the order API calls from the web server to the app server while they pass through the firewall.

- `flow:process:web-server>process:firewall>order-api-calls`, `flow:process:firewall>process:app-server>order-api-calls`
- severity: low/medium · verb: `intercept`
- DMZ to LAN, through the firewall. Nobody wrote down whether the calls are encrypted.

> mark:

**11.** An attacker on the internet path between a customer and the router reads the customer's orders and details in flight.

- `flow:entity:internet>process:router>inbound-traffic`
- severity: low/medium · verb: `intercept`
- On the path across the internet, which the shop does not control. Nobody wrote down whether the traffic is encrypted, and the source names ports and no protocol.

> mark:

**12.** If storage safeguards are ineffective, an attacker who obtains a copy of the order database could read customer names, postal addresses and phone numbers in bulk.

- `store:order-database`
- severity: low/high · verb: `read`
- Stated as not recorded: nobody wrote down how the order database is protected at rest. The database holds the names, postal addresses and phone numbers of the customers.

> mark:

**13.** If customer details travel in cleartext, an attacker able to observe traffic between the app server and the order database on the LAN could read those details in transit.

- `flow:process:app-server>store:order-database>orders-and-customers`
- severity: low/medium · verb: `intercept`
- Inside the LAN. The app server keeps customer details in the order database, and nobody wrote down whether the traffic on this connection is encrypted.

> mark:


### denial-of-service

**14.** An attacker on the internet floods the firewall's eth0 interface, and internet customers can no longer reach the shop or the order API, because every path from the internet runs through the one firewall.

- `flow:process:router>process:firewall>forward-traffic`, `process:firewall`
- severity: medium/medium · verb: `flood`
- Stated outright: the firewall is the only path between the three networks. The source does not say that the servers stop, or that traffic between the DMZ and the LAN fails.

> mark:

**15.** Internet requests through the port 8443 forward could exhaust the app server's processing capacity, preventing the order API from accepting orders from either the web server or the phone app.

- `flow:process:router>process:firewall>forward-traffic`, `flow:process:firewall>process:app-server>order-api-calls`, `process:app-server`
- severity: medium/medium · verb: `exhaust-resources`
- Internet to LAN, through the firewall. The forward accepts calls from any address, and the web server and the phone app both use the one order API on the app server.

> mark:


### elevation-of-privilege

**16.** An attacker on the internet calls order API functions through the port 8443 forward that only the web server may use, if the order API does not check permissions for each function.

- `flow:process:router>process:firewall>forward-traffic`, `flow:process:firewall>process:app-server>order-api-calls`, `process:app-server`
- severity: medium/high · verb: `escalate`
- Internet to LAN, through the firewall. Stated outright: the rule for port 8443 lets through every call that the order API takes, not only the calls that the phone app needs. Nobody wrote down whether the order API asks callers to sign in, so nothing shows that it checks permissions for each function.

> mark:

---

## What was on your list and not on either of theirs

The point of the sitting. One line each, and say which set you expected it in.

```
-
-
```

---

## What to do with the result

**Counts first**, kept apart per framework: how many `agree`, `reject`,
`duplicate` per part, and how many of your own items are missing from either set.

- **Few `reject` marks, nothing important missing** — the sets hold, and the numbers
  measured against them have a standard behind them.
- **A whole class of attack missing** — the serious outcome. Recall is measured
  against these sets, so the tool has been scoring full marks for a gap nobody
  could see. Extend the set, and re-derive what was quoted against it.
- **Several `reject` marks** — the sets overstate, inflating the denominator. Cheaper
  direction, still wrong.

**Then record the sitting.** This document is your reading aid and the
evidence that the method ran; it is not the record. The record is **one JSON
file** under `evals/review/submissions/`, carrying your own list, your marks,
your missing list, your notes and a digest of each file you read:

```json
{
  "envelope": 1,
  "submitted_by": "<the GitHub login opening the PR>",
  "submitted_for": "<who read the case: a login, or the word anonymous>",
  "generated": "<YYYY-MM-DDTHHMMSSZ>",
  "cases": {
    "22-multihomed-firewall": {
      "own_list": ["<what you wrote before the sets opened>"],
      "marks": {"<finding fingerprint>": "agree | reject | duplicate | unsure"},
      "missing": ["<what the recorded sets do not name>"],
      "notes": "<counts, and anything you would change>",
      "opened_digests": {
      "source.md": "01d9899ee948f568c77840d84199e80af70456a302c5fbe8a9a87344f856521f",
      "diagram.mmd": "16a3661f5b175f72d5f15d345a0c93b652f915d4edf3eaa1a038fddbb283de7e",
      "model.json": "77bc52ff916b8abf87f315b1e69b658a5a847d93199ff73fc4eb90275b0f7efe",
      "claims/asvs.json": "82c8f770a0b81e865e256c00237dd232a7750922f86037971081527a24b75702",
      "claims/stride.json": "66b9486b3373b492ec1aca3dd22957b143843fde860e403f5e99009033928a60"
      }
    }
  }
}
```

The app (`uv run python webapp/sitting.py`) and the standalone page both write
that file for you and open the pull request; a reader with no clone lands on
GitHub's editor with it already filled in. The file is named for its own
digest, so an edited file no longer matches its name.

**Two names, because they answer two questions.** `submitted_by` is the account
that opens the pull request and answers for the sitting; contribution CI binds
it to that account, so it needs no roster line. `submitted_for` is who read the
case: the same login where you read it yourself, another login, or `anonymous`
where the reader takes part on no name of their own.

The digests above are the files as they were when this document was
generated. A submission covers the frameworks whose reference sets it carries
a matching digest for, and it stops covering one the moment that file changes.
CI checks that every finding of every set you read carries a mark, that the
digests match the tree, and that the pull request adds this one file and
nothing else. `uv run python webapp/sitting.py --list` names the cases still
waiting, and derives that list from the merged submissions.
