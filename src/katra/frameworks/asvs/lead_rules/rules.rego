# The Candidate rules and the precondition of ASVS.
#
# `leads` holds the leads of each rule by its rule ID, as in the rules of STRIDE: the
# elements that a lead is about, and the facts that the rule read, in the order that
# the lane reads them. katra looks for the terms of `rules.toml` and gives what it
# finds as `input.hits` and `input.precondition_hits`. So no rule here searches a text.
package katra.asvs

# What the engine gives.
answer := {"leads": leads, "shared_joins": {}, "precondition": precondition}

element[e.id] := e if some e in input.elements

# --- Terms -------------------------------------------------------------------

# Each rule with terms gives a lead on each element that they find, except this one,
# which reads its hits itself.
no_record := "security-logging-and-error-handling-write-with-no-record"

leads[rule] := found if {
	some rule, hits in input.hits
	rule != no_record
	found := [lead |
		some hit in hits
		lead := {"elements": [hit.element], "facts": [
			{"attribute": hit.attribute},
			{"value": hit.value},
			{"term": hit.term},
		]}
	]
}

# --- Structure ---------------------------------------------------------------

# The transport rule reads the words of a channel, so a flow that says gRPC and nothing
# about encryption gives no lead there.
leads["secure-communication-unverified-transit"] := [lead |
	some f in input.flows
	f.encryption_in_transit.state != "stated"
	lead := {"elements": [f.id, f.source, f.destination], "facts": [
		{"protocol": f.protocol},
		{"encryption_in_transit": f.encryption_in_transit.value},
		{"encryption_state": f.encryption_in_transit.state},
	]}
]

# A write of an asset that needs a record. The lead says whether any element of the
# model names a record, because a submitter writes "the receipt records it" and not
# "log".
leads[no_record] := [lead |
	some f in input.flows
	store := element[f.destination]
	store.type == "store"
	audited := [tag | some tag in store.assets; tag in {"business-critical-data", "financial", "health", "pii"}]
	count(audited) > 0
	lead := {"elements": [f.source, f.destination, f.id], "facts": [
		{"assets": audited},
		{"authentication": f.authentication.value},
		{"record_named_anywhere": count(input.hits[no_record]) > 0},
	]}
]

# A party outside the system submits what this flow carries, so the question is which
# side validates it.
leads["validation-and-business-logic-crossing-from-an-entity"] := [lead |
	some f in input.flows
	f.crossing
	source := element[f.source]
	source.type == "entity"
	lead := {"elements": [f.id, f.source, f.destination], "facts": [
		{"source_kind": source.kind},
		{"data_description": f.data_description},
		{"source_zone": f.crossing.source_zone},
		{"destination_zone": f.crossing.destination_zone},
		{"source_zone_assumed": f.crossing.source_assumed},
		{"destination_zone_assumed": f.crossing.destination_assumed},
		{"crossing_decided": f.crossing.decided},
	]}
]

# --- The precondition --------------------------------------------------------

# Is the target a web application or service? ASVS limits itself to these, and no
# requirement of it asks. `result` is:
#
# - `satisfied` where a process presents a web interface, or where the processes leave
#   it open and a flow speaks a web protocol;
# - `refuted` where there is a process and each one states a non-web interface;
# - `undecidable` for all else. More input settles it.
#
# The interface comes first. A backup agent that sends files over HTTPS is no web
# application, and `prompts/extract.md` teaches a model to write that pair. A flow can
# only satisfy, because the list of web protocols is not complete (ADR 0135). `refuted`
# asks for `non-web` by name, so a new kind of interface is an open question.
#
# `facts` names what can decide an open answer: each process with no stated interface,
# or, with no process, each flow that speaks no listed web protocol.
precondition := {"result": result, "facts": deciding}

processes := [e | some e in input.elements; e.type == "process"]

non_web := [p | some p in processes; p.interface_kind == "non-web"]

result := "satisfied" if {
	some p in processes
	p.interface_kind == "web"
} else := "refuted" if {
	count(processes) > 0
	count(non_web) == count(processes)
} else := "satisfied" if {
	count(speaks_web) > 0
} else := "undecidable"

# A web term beside a negation counts for nothing: "AMQP, not HTTP" and "HTTPS, not
# HTTP/2" read the same to a term.
speaks_web := {f.id |
	some f in input.flows
	f.protocol_negated == false
	some hit in input.precondition_hits
	hit.element == f.id
}

deciding := [{"element": p.id, "attribute": "interface_kind"} |
	some p in processes
	p.interface_kind == "unknown"
] if count(processes) > 0

else := [{"element": f.id, "attribute": "protocol"} |
	some f in input.flows
	count({f.id} - speaks_web) > 0
]
