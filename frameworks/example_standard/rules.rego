# The rules of the example standard.
#
# `requirements` holds the answer for each requirement that `framework.toml` gives a
# `subject`, by its ID:
#
# - `subjects`: the ID of each thing that the requirement applies to;
# - `found`: what the rule finds. `at` is a subject, and `state` is `problem`,
#   `review` (a person must decide) or `missing` (a fact is missing). `on` names the
#   facts that the state rests on: the ID of a fact of the input, an attribute of an
#   element, a predicate that the input does not hold, or an element alone. katra
#   writes the words of each one.
#
# Where a rule gives more than one entry for a subject, katra keeps the strongest
# state (`problem`, then `review`, then `missing`) with the facts of each entry of that
# state, and drops the weaker entries with their facts.
#
# The input gives no environment of a fact. So a rule that needs two facts together
# gives `review`, and the page shows the environment of each one.
#
# A subject with no entry in `found` shows as "No problem found". katra shows it as
# "Not read yet" where no reader was asked for a fact in `reads`.
package katra.example_standard

answer := {"requirements": requirements}

element[e.id] := e if some e in input.elements

state_of["absent"] := "problem"
state_of["unverified"] := "missing"

# --- Access ------------------------------------------------------------------

crossings := [f | some f in input.flows; f.crossing]

requirements["AC-1"] := {
	"subjects": [f.id | some f in crossings],
	"found": array.concat(
		[{"at": f.id, "state": state_of[f.authentication.state], "on": authentication(f)} |
			some f in crossings
			f.crossing
			f.crossing.decided
		],
		[{"at": f.id, "state": "missing", "on": array.concat(authentication(f), zones(f))} |
			some f in crossings
			f.crossing
			f.crossing.decided == false
			f.authentication.state != "stated"
		],
	),
}

# kinds: authentication(f: Flow)
authentication(f) := [{"element": f.id, "attribute": "authentication"}]

# kinds: zones(f: Flow)
zones(f) := [{"element": e, "attribute": "trust_zone"} | some e in [f.source, f.destination]]

from_people := [f |
	some f in input.flows
	source := element[f.source]
	source.type == "entity"
	source.kind == "human"
]

requirements["AC-2"] := {
	"subjects": [f.id | some f in from_people],
	"found": array.concat(
		[{"at": f.id, "state": state_of[f.authentication.state], "on": authentication(f)} | some f in from_people],
		[{"at": f.id, "state": "review", "on": authentication(f)} |
			some f in from_people
			f.authentication.state == "stated"
		],
	),
}

# A principal that stands for the source of none of these data flows is a subject of
# its own.
unlinked := [p |
	some p in input.principals
	count(array.concat(factors(p, "required"), factors(p, "absent"))) > 0
	count([r | some r in input.facts[p]["represented-by"]; some f in from_people; r.value == f.source]) == 0
]

requirements["AC-3"] := {
	"subjects": array.concat([f.id | some f in from_people], unlinked),
	"found": array.concat(
		[one | some f in from_people; some one in second_factor(f.id, of_flow(f, "absent"), of_flow(f, "required"))],
		[one | some p in unlinked; some one in second_factor(p, factors(p, "absent"), factors(p, "required"))],
	),
}

# kinds: factors(x: #flow|#principal, value: "required"|"absent")
factors(x, value) := [r.id | some r in input.facts[x]["mfa-requirement"]; r.value == value]

# The facts about a data flow, and about each principal that its source stands for.
# kinds: of_flow(f: Flow, value: "required"|"absent")
of_flow(f, value) := array.concat(factors(f.id, value), [id |
	some p in input.principals
	count([r | some r in input.facts[p]["represented-by"]; r.value == f.source]) > 0
	some id in factors(p, value)
])

# kinds: second_factor(at: #flow|#principal, absent: *#fact, required: *#fact)
second_factor(at, absent, required) := [{"at": at, "state": "problem", "on": absent}] if {
	count(absent) > 0
	count(required) == 0
} else := [{"at": at, "state": "review", "on": array.concat(absent, required)}] if {
	count(absent) > 0
} else := [{"at": at, "state": "missing", "on": [{"element": at, "predicate": "mfa-requirement"}]}] if {
	count(required) == 0
} else := []

requirements["AC-4"] := {
	"subjects": input.credentials,
	"found": [one |
		some c in input.credentials
		rotated := [r.id | some r in input.facts[c]["credential-rotation"]; r.value == "rotated"]
		kept := [r.id | some r in input.facts[c]["credential-rotation"]; r.value != "rotated"]
		expires := [r.id | some r in input.facts[c]["credential-expiry"]; r.value == "expires"]
		endless := [r.id | some r in input.facts[c]["credential-expiry"]; r.value != "expires"]
		count(array.concat(agreed(rotated, kept), agreed(expires, endless))) == 0
		some one in not_renewed(c, array.concat(rotated, expires), kept, endless)
	],
}

# The facts that a control is there, where no other fact says that it is not.
# kinds: agreed(there: *#fact, gone: *#fact)
agreed(there, gone) := there if {
	count(gone) == 0
} else := []

# Each of these facts can hold in another environment, so a person decides.
# kinds: not_renewed(c: #credential, there: *#fact, kept: *#fact, endless: *#fact)
not_renewed(c, there, kept, endless) := [{"at": c, "state": "review", "on": array.concat(there, array.concat(kept, endless))}] if {
	count(array.concat(there, [id | some id in kept; count(endless) > 0])) > 0
} else := [{"at": c, "state": "missing", "on": array.concat(array.concat(kept, endless), array.concat(
	[{"element": c, "predicate": "credential-rotation"} | count(kept) == 0],
	[{"element": c, "predicate": "credential-expiry"} | count(endless) == 0],
))}]

# --- Data protection ---------------------------------------------------------

sensitive_crossings := [f | some f in crossings; count(f.sensitive_assets) > 0]

requirements["DP-1"] := {
	"subjects": [f.id | some f in sensitive_crossings],
	"found": array.concat(
		[{"at": f.id, "state": state_of[f.encryption_in_transit.state], "on": transit(f)} |
			some f in sensitive_crossings
			f.crossing
			f.crossing.decided
		],
		[{"at": f.id, "state": "missing", "on": array.concat(transit(f), zones(f))} |
			some f in sensitive_crossings
			f.crossing
			f.crossing.decided == false
			f.encryption_in_transit.state != "stated"
		],
	),
}

# kinds: transit(f: Flow)
transit(f) := [
	{"element": f.id, "attribute": "encryption_in_transit"},
	{"element": f.id, "attribute": "assets"},
]

sensitive_stores := [e | some e in input.elements; e.type == "store"; count(e.sensitive_assets) > 0]

requirements["DP-2"] := {
	"subjects": [e.id | some e in sensitive_stores],
	"found": [{"at": e.id, "state": state_of[e.encryption_at_rest.state], "on": [
		{"element": e.id, "attribute": "encryption_at_rest"},
		{"element": e.id, "attribute": "assets"},
	]} | some e in sensitive_stores],
}

# --- Network -----------------------------------------------------------------

requirements["NW-1"] := {
	"subjects": [e.id | some e in sensitive_stores],
	"found": [{"at": e.id, "state": outside_state(direct), "on": array.concat(
		[{"element": e.id, "attribute": "assets"}],
		[{"element": f.id} | some f in direct],
	)} |
		some e in sensitive_stores
		direct := [f |
			some f in input.flows
			f.destination == e.id
			element[f.source].type == "entity"
		]
		count(direct) > 0
	],
}

# A person can be an employee, and no fact says so. So a person must decide, unless a
# system outside connects too.
# kinds: outside_state(direct: *Flow)
outside_state(direct) := "problem" if {
	count([source |
		some f in direct
		source := element[f.source]
		source.type == "entity"
		source.kind == "external-system"
	]) > 0
} else := "review"

# --- Operations --------------------------------------------------------------

recorded[e.id] := rows if {
	some e in input.elements
	rows := [r | some r in input.facts[e.id]["record-attribution"]]
}

actors := [e | some e in input.elements; e.type == "process"]

others := [e | some e in input.elements; e.type != "process"; count(recorded[e.id]) > 0]

requirements["OP-1"] := {
	"subjects": [e.id | some e in array.concat(actors, others)],
	"found": array.concat(
		[{"at": e.id, "state": "problem", "on": wrong} |
			some e in input.elements
			wrong := [r.id | some r in recorded[e.id]; r.value != "principal"]
			count(wrong) > 0
		],
		[{"at": e.id, "state": "missing", "on": [{"element": e.id, "predicate": "record-attribution"}]} |
			some e in actors
			count(recorded[e.id]) == 0
		],
	),
}
