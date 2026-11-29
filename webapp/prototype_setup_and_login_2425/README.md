# Prototype: the setup wizard and the login pages (#2425)

PROTOTYPE. Throwaway mock-ups, not part of Katra. Do not import, serve or test these files.

Each `.dc.html` file is one click-through frame of a design canvas. `canvas.json` gives the frame order and the decision notes. The frames carry mock-up controls in a dashed yellow bar, and a "What Katra stores" panel.

| File | Frame |
| --- | --- |
| `Log.dc.html` | 1 · The container log at the first start |
| `Main.dc.html` | 2 · The setup page with a Setup Code and the first passkey |
| `Invite.dc.html` | 3 · An administrator invites a member |
| `Join.dc.html` | 4 · The member makes a passkey |
| `Login.dc.html` | 5 · The login page, the link offer and the refusal pages |
| `Passkeys.dc.html` | 6 · Your passkeys, with the recent-login check |
| `Recovery.dc.html` | 7 · The recovery with `KATRA_RECOVERY=1` |
| `LinkCode.dc.html` | 8 · A Link Code for a lost device |
| `Oidc.dc.html` | 9 · The setup with an OIDC source |
| `Trial.dc.html` | 10 · A network change on a new host |

The decisions D1 to D7 are in the resolution comment of #2425. The page copy, setting names and log fields are placeholders.
