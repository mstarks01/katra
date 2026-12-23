# Reading decisions: 22-multihomed-firewall

No extraction draft exists for this case, because a draft is a paid model call.
An agent wrote `model.json` by hand, sentence by sentence against `source.md`
and line by line against `diagram.mmd`, so there is no bootstrap value to
reverse. The table records each decision that a correction pass would
otherwise make, so that a reader can disagree with each one specifically.

| # | Path | Value | Why (source text) |
|---|---|---|---|
| 1 | `process:firewall.trust_zone` | `unknown` | "It is not in any one of them: it has one interface in each." The diagram draws the firewall outside the three trust zones. No one zone is true for it, and a placement is stated, never inferred (ADR 0039). |
| 2 | `process:firewall` | a process, not a trust boundary | The source and the diagram name it as a device with three interfaces and forward rules. The three networks are the trust boundaries. |
| 3 | `process:firewall.description` | the three interfaces and the zone that each one faces | "eth0 faces the internet and connects to the router. eth2 faces the DMZ. eth1 faces the LAN." The System Model has no field for an interface, so the interfaces stay in the description and in each flow's description and notes. |
| 4 | `data_flows` | each flow ends or starts at the firewall, not at an interface | The model holds one element for the firewall. The diagram draws one node, and each edge label names its interface. |
| 5 | `flow:process:firewall>process:app-server>order-api-calls` | one flow for the internet's calls and the web server's calls | "forwards port 8443 from eth0 to the app server on eth1" and "These calls go into the firewall on eth2 and out on eth1." Both leave on eth1 to the same app server, and the diagram draws one edge. |
| 6 | `flow:process:web-server>process:firewall>order-api-calls` | a flow from the web server to the firewall | "The web server calls the order API on port 8443 … These calls go into the firewall on eth2". The web server starts the call. |
| 7 | `process:app-server.exposure` | `internet-facing` | "This rule accepts calls from any address on the internet." |
| 8 | `process:web-server.exposure` | `internet-facing` | "The firewall forwards port 443 from eth0 to the web server on eth2." |
| 9 | `process:router.exposure`, `process:firewall.exposure` | `internet-facing` | The router is "on the internet side", and eth0 of the firewall "faces the internet". |
| 10 | `process:web-server.interface_kind` | `web` | "The web server serves the shop's web pages to customers." |
| 11 | `process:app-server.interface_kind` | `unknown` | The source names an order API on port 8443 and no protocol. |
| 12 | every flow's `protocol` | `unknown`, with the port in the description | The source names ports 443 and 8443 and no protocol. A port is not a protocol. |
| 13 | every flow's `authentication` and `encryption_in_transit` | `unknown` | "Nobody wrote down whether the order API asks callers to sign in" and "Nobody wrote down whether the traffic on any of these connections is encrypted". Neither is stated present or stated absent. |
| 14 | `store:order-database.encryption_at_rest` | `unknown` | "Nobody wrote down … how the order database is protected at rest." |
| 15 | `process:firewall.description`, `process:app-server.description` | no log of forwarded connections; the order log holds the time only | Two stated qualifiers, each kept where a lane reads it. |
| 16 | `flow:…>orders-and-customers.operations` | `unknown` | "The app server keeps orders and customer details in the order database". The source does not say what the app server reads back. |
| 17 | `entity:internet` | one entity for customers and any other internet address | The diagram draws one Internet node. The port 8443 rule accepts any address, so the entity is wider than the customers. |
| 18 | `flow:process:web-server>process:firewall>order-api-calls.assets`, `flow:process:firewall>process:app-server>order-api-calls.assets` | `pii`, `business-critical-data` | "With each order, the web server sends the customer's name, postal address and phone number to the order API." |

## Signal

Each flow at the firewall is an undecidable crossing, because the firewall is
unplaced. The worst findings are on the paths through it: internet to DMZ,
internet to LAN and DMZ to LAN. A run that reads only single crossings names
none of the three paths.
