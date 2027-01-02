# The Candidate rules of STRIDE.
#
# `leads` holds the leads of each rule by its rule ID, in the order that the
# lane reads them. A lead holds:
#
# - `elements`: the IDs that it is about;
# - `facts`: what the rule read, as objects of one fact each, in the order that
#   the lane reads them. Each text comes from the input or from `words` of
#   `rules.toml`, and a list of texts reads as one text with commas;
# - `joins`, for a rule on facts of the catalog: each join as a list of steps, and
#   each step as the IDs of its facts. `katra.scopes` decides whether the facts of
#   a join hold together, and `rules.toml` says how the lead shows them;
# - `shared`, for a rule whose leads on many flows rest on the same joins: the two
#   keys of these joins in `shared_joins`.
#
# A rule fires on structure, never on prose: it reads the state of a control or a
# value of a closed set. `unknown` is a question, so a rule that fires on it
# shows the value.
package katra.stride

# What the engine gives.
answer := {"leads": leads, "shared_joins": shared_joins}

element[e.id] := e if some e in input.elements

# --- What several rules share -------------------------------------------------

# kinds: unverified(f: Flow)
unverified(f) if f.authentication.state != "stated"

# kinds: whole(f: Flow)
whole(f) := [f.id, f.source, f.destination]

# kinds: inbound(e: Entity|Process|Store)
inbound(e) := [f | some f in input.flows; f.destination == e.id]

# kinds: auth(f: Flow)
auth(f) := [
	{"authentication": f.authentication.value},
	{"authentication_state": f.authentication.state},
]

# kinds: transit(f: Flow)
transit(f) := [
	{"encryption_in_transit": f.encryption_in_transit.value},
	{"encryption_state": f.encryption_in_transit.state},
]

# kinds: zones(c: FlowCrossing)
zones(c) := [
	{"source_zone": c.source_zone},
	{"destination_zone": c.destination_zone},
	{"source_zone_assumed": c.source_assumed},
	{"destination_zone_assumed": c.destination_assumed},
	{"crossing_decided": c.decided},
]

# The sources say that the receiver or the sender does not make a check. No row, or
# an `unknown` row, is a question and no lead.
# kinds: flows_that_lack(check: "origin-verification"|"signature-verification"|"content-validation"|"destination-verification")
flows_that_lack(check) := [lead |
	some f in input.flows
	rows := [r.id | some r in input.facts[f.id][check]; r.value == "absent"]
	count(rows) > 0
	lead := {"elements": whole(f), "joins": [[rows]]}
]

# --- Spoofing ----------------------------------------------------------------

leads["spoofing-unverified-boundary-auth"] := [lead |
	some f in input.flows
	f.crossing
	unverified(f)
	lead := {"elements": whole(f), "facts": array.concat(auth(f), zones(f.crossing))}
]

leads["spoofing-unverified-external-caller"] := [lead |
	some f in input.flows
	unverified(f)
	source := element[f.source]
	source.type == "entity"
	source.kind == "external-system"
	lead := {"elements": [f.id, f.source], "facts": array.concat(auth(f), [{"source_kind": source.kind}])}
]

leads["spoofing-second-factor-stated-absent"] := [object.union(lead, {"facts": auth(f)}) |
	some f in input.flows
	direct := [[rows] | rows := no_second_factor(f.id); count(rows) > 0]
	some lead in on_joins(f, direct, "second-factor")
]

# kinds: no_second_factor(x: #flow|#principal)
no_second_factor(x) := [r.id | some r in input.facts[x]["mfa-requirement"]; r.value == "absent"]

leads["spoofing-origin-stated-unverified"] := flows_that_lack("origin-verification")

leads["spoofing-standing-credential"] := on_weak_credential("standing")

# --- What the sources say about a principal ----------------------------------

# A fact about a principal reaches each flow out of the element that the sources
# say the principal is. No rule decides that two names look alike. The sources
# say who holds a credential more often than which flow carries it.
shared_joins["second-factor"][e] := joins if {
	some e in stand_ins
	joins := [[links, rows] |
		some p in input.principals
		links := stands_for(p, e)
		count(links) > 0
		rows := no_second_factor(p)
		count(rows) > 0
	]
	count(joins) > 0
}

shared_joins[why][e] := joins if {
	some why, _ in weak
	some e in stand_ins
	joins := [[links, steps[0], steps[1]] |
		some p in input.principals
		links := stands_for(p, e)
		count(links) > 0
		some steps in presented(why, p)
	]
	count(joins) > 0
}

stand_ins contains r.value if {
	some p in input.principals
	some r in input.facts[p]["represented-by"]
}

# kinds: stands_for(p: #principal, e: #element)
stands_for(p, e) := [r.id | some r in input.facts[p]["represented-by"]; r.value == e]

# The lead on a flow that rests on its own joins, or on those of its source.
# kinds: on_joins(f: Flow, direct: ***#fact, why: "second-factor"|"standing"|"shared")
on_joins(f, direct, why) := [lead |
	through := [[why, f.source] | shared_joins[why][f.source]]
	count(array.concat(direct, through)) > 0
	lead := {"elements": whole(f), "joins": direct, "shared": through}
]

# --- Credentials -------------------------------------------------------------

# kinds: on_weak_credential(why: "standing"|"shared")
on_weak_credential(why) := [lead |
	some f in input.flows
	some lead in on_joins(f, presented(why, f.id), why)
]

# The facts that make a credential weak. One that stays valid after it leaks is
# not rotated, does not expire or cannot be withdrawn.
weak.standing[c] := rows if {
	some c in presented_credentials
	rows := array.concat(
		array.concat(
			[r.id | some r in input.facts[c]["credential-rotation"]; r.value == "not-rotated"],
			[r.id | some r in input.facts[c]["credential-expiry"]; r.value == "does-not-expire"],
		),
		[r.id | some r in input.facts[c]["credential-revocation"]; r.value == "absent"],
	)
	count(rows) > 0
}

weak.shared[c] := rows if {
	some c in presented_credentials
	rows := [r.id | some r in input.facts[c]["credential-sharing"]; r.value == "shared"]
	count(rows) > 0
}

presented_credentials contains r.value if {
	some x, _ in input.facts
	some r in input.facts[x]["credential-presented"]
}

# The presentation of each weak credential by a flow or a principal, and the
# facts that make it weak, in sorted order, because a lead shows the first open
# comparisons.
# kinds: presented(why: "standing"|"shared", x: #flow|#principal)
presented(why, x) := [[shown, weak[why][c]] |
	some c in sort({r.value | some r in input.facts[x]["credential-presented"]})
	weak[why][c]
	shown := [r.id | some r in input.facts[x]["credential-presented"]; r.value == c]
]

# --- Tampering ---------------------------------------------------------------

leads["tampering-unprotected-transit-crossing"] := [lead |
	some f in input.flows
	f.crossing
	f.encryption_in_transit.state != "stated"
	lead := {"elements": whole(f), "facts": array.concat(transit(f), array.concat([{"protocol": f.protocol}], zones(f.crossing)))}
]

# The direction of a flow says who starts it, so only `operations` tells a read
# from a write. `unknown` fires, because nobody ruled out a write.
leads["tampering-unverified-write-to-store"] := [lead |
	some f in input.flows
	unverified(f)
	store := element[f.destination]
	store.type == "store"
	f.operations != "read"
	lead := {"elements": [f.id, f.destination], "facts": array.concat(auth(f), [
		{"operations": f.operations},
		{"data_classification": store.data_classification},
	])}
]

leads["tampering-signature-stated-unverified"] := flows_that_lack("signature-verification")

leads["tampering-content-stated-unvalidated"] := flows_that_lack("content-validation")

# --- Repudiation -------------------------------------------------------------

leads["repudiation-unattributable-action"] := [lead |
	some f in input.flows
	unverified(f)
	assets := element[f.destination].sensitive_assets
	count(assets) > 0
	lead := {"elements": [f.id, f.destination], "facts": array.concat(auth(f), [{"destination_assets": assets}])}
]

leads["repudiation-shared-credential"] := on_weak_credential("shared")

# The lead covers each flow into the component, because the principal that the
# record loses is at the far end of one of them.
leads["repudiation-record-names-intermediary"] := [lead |
	some e in input.elements
	rows := [r.id |
		some value in ["intermediary", "absent"]
		some r in input.facts[e.id]["record-attribution"]
		r.value == value
	]
	count(rows) > 0
	lead := {"elements": array.concat([e.id], [f.id | some f in inbound(e)]), "joins": [[rows]]}
]

# --- Information disclosure --------------------------------------------------

# The tags of the flow say best what it carries. The tags of its two ends say
# what a flow that reaches them moves.
leads["information-disclosure-unprotected-sensitive-transit"] := [lead |
	some f in input.flows
	f.encryption_in_transit.state != "stated"
	held := [f.sensitive_assets, element[f.source].sensitive_assets, element[f.destination].sensitive_assets]
	assets := {asset | some tags in held; some asset in tags}
	count(assets) > 0
	lead := {"elements": whole(f), "facts": array.concat(transit(f), [{"assets_in_transit": sort(assets)}])}
]

leads["information-disclosure-destination-stated-unverified"] := flows_that_lack("destination-verification")

leads["information-disclosure-store-at-rest-unverified"] := [lead |
	some e in input.elements
	e.type == "store"
	e.encryption_at_rest.state != "stated"
	lead := {"elements": [e.id], "facts": [
		{"encryption_at_rest": e.encryption_at_rest.value},
		{"encryption_state": e.encryption_at_rest.state},
		{"data_classification": e.data_classification},
		{"assets": e.assets},
	]}
]

# A caller with one flow that reads is a reader. A caller whose flows state
# `unknown` and never a read is a question, and one that only writes is no lead.
leads["information-disclosure-store-readers"] := [lead |
	some e in input.elements
	e.type == "store"
	count(e.sensitive_assets) > 0
	reads := {f.source | some f in inbound(e); f.operations in {"read", "read-write"}}
	readers := sort(reads)
	unknown := sort({f.source | some f in inbound(e); f.operations == "unknown"} - reads)
	callers := array.concat(readers, unknown)
	count(callers) > 0
	named := array.concat(
		[{"readers": readers} | count(readers) > 0],
		[{"callers_of_unknown_operation": unknown} | count(unknown) > 0],
	)
	lead := {"elements": array.concat([e.id], callers), "facts": array.concat(named, [{"assets": e.sensitive_assets}])}
]

# --- Denial of service -------------------------------------------------------

leads["denial-of-service-internet-exposed-process"] := [lead |
	some e in input.elements
	e.type == "process"
	e.exposure == "internet-facing"
	lead := {"elements": [e.id], "facts": [
		{"exposure": e.exposure},
		{"inbound_flows": count(inbound(e))},
		{"reachable_elements": e.reachable_elements},
	]}
]

# Two callers and not three: on a small model, one queue behind two producers is
# a chokepoint.
leads["denial-of-service-shared-dependency"] := [lead |
	some e in input.elements
	callers := {f.source | some f in inbound(e)}
	count(callers) >= 2
	lead := {"elements": array.concat([e.id], sort(callers)), "facts": [
		{"inbound_flows": count(inbound(e))},
		{"distinct_callers": count(callers)},
		{"assets": e.assets},
	]}
]

# --- Elevation of privilege --------------------------------------------------

leads["elevation-of-privilege-privilege-zone-crossing"] := [lead |
	some f in input.flows
	f.crossing
	way := direction(f.crossing)
	facts := [fact |
		some part in [way.facts, [
			{"source_zone_kind": f.crossing.source_kind},
			{"destination_zone_kind": f.crossing.destination_kind},
		], auth(f), zones(f.crossing)]
		some fact in part
	]
	lead := {"elements": [f.id, way.zone], "facts": facts}
]

# The way that a flow changes authority, and the zone that decides it. To enter a
# privilege zone is the transition, and to leave one is not. A tenant zone
# separates parties, so both ways count. The way in reads the kind of the zone
# alone, so it fires also where no source places the other end. The way out needs
# a decided crossing, because a destination in no zone can be in the same zone.
# kinds: direction(c: FlowCrossing)
direction(c) := way if {
	c.destination_kind in {"privilege", "tenant"}
	way := {"zone": c.destination_zone, "facts": [
		{"direction": "into"},
		{"zone": c.destination_zone},
		{"zone_kind": c.destination_kind},
	]}
} else := way if {
	c.decided
	c.source_kind == "tenant"
	way := {"zone": c.source_zone, "facts": [
		{"direction": "out-of"},
		{"zone": c.source_zone},
		{"zone_kind": c.source_kind},
	]}
}

leads["elevation-of-privilege-inbound-from-exposed-process"] := [lead |
	some f in input.flows
	f.crossing
	source := element[f.source]
	source.type == "process"
	source.exposure == "internet-facing"
	lead := {"elements": whole(f), "facts": array.concat([{"source_exposure": source.exposure}], array.concat(auth(f), zones(f.crossing)))}
]

# --- Through paths -----------------------------------------------------------

# A path through an element in no trust boundary, from one placed zone to
# another. Each of its two crossings is undecided, so the lead is a reason to look
# and no transition. The elevation-of-privilege lane has no such rule, because a
# path gives reach, and reach alone is not a higher privilege.
leads["spoofing-path-through-unplaced-element"] := through_paths

leads["tampering-path-through-unplaced-element"] := through_paths

leads["repudiation-path-through-unplaced-element"] := through_paths

leads["information-disclosure-path-through-unplaced-element"] := through_paths

# The pairs of zones grow as the square of the zones that one element joins, so a
# rule gives at most as many leads as a model can have elements.
through_paths := [lead |
	some p in array.slice(input.paths, 0, 150)
	lead := {"elements": [p.in_flow, p.through, p.out_flow], "facts": [
		{"from_zone": p.from_zone},
		{"to_zone": p.to_zone},
		{"through": p.through},
		{"in_flow": p.in_flow},
		{"out_flow": p.out_flow},
		{"from_zone_assumed": p.from_assumed},
		{"to_zone_assumed": p.to_assumed},
		{"crossing_decided": p.decided},
	]}
]
