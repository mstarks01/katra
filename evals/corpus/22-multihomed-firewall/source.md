Shop network: notes for the threat model, from the IT team.

We sell garden tools online. The shop runs on our own servers, in a rack in
our office. The diagram beside these notes shows the same network.

Networks
- We have three networks: the internet, the DMZ and the LAN.
- Customers reach us from the internet, with a browser or with our phone app.
- The router connects us to our internet provider. It is outside the
  firewall, on the internet side. The router sends all inbound traffic to the
  firewall.
- The web server is in the DMZ.
- The app server and the order database are in the LAN.

The firewall
- The firewall has three interfaces. eth0 faces the internet and connects to
  the router. eth2 faces the DMZ. eth1 faces the LAN.
- The firewall is the only path between the three networks. It is not in any
  one of them: it has one interface in each.
- The firewall forwards port 443 from eth0 to the web server on eth2.
- The firewall also forwards port 8443 from eth0 to the app server on eth1, so
  that the phone app can call the order API. This rule accepts calls from any
  address on the internet.
- The rule for port 8443 lets through every call that the order API takes, not
  only the calls that the phone app needs.
- The web server calls the order API on port 8443 to place orders and to read
  stock. These calls go into the firewall on eth2 and out on eth1.
- With each order, the web server sends the customer's name, postal address
  and phone number to the order API.
- The firewall keeps no log of the connections it forwards.

The servers
- The web server serves the shop's web pages to customers.
- The app server runs the order API. It holds the order logic and the stock
  levels.
- The app server keeps orders and customer details in the order database:
  names, postal addresses and phone numbers.
- The app server logs each order with its time, and nothing about where the
  call came from.

Not recorded
- Nobody wrote down whether the order API asks callers to sign in.
- Nobody wrote down whether the traffic on any of these connections is
  encrypted, or how the order database is protected at rest.
