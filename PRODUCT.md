# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Katra has two primary audiences with equal weight:

- **Threat analysts:** security staff who submit a system description, answer
  the questions that the analysis asks, and review and rule on each finding.
- **Developers and architects:** engineering staff who make a threat model of
  their own system, and who then give the findings to security staff for
  review.

Administrators are a second audience. They manage accounts, teams, identity
sources, sessions, framework access and the deployment settings.

## Product Purpose

Katra turns a written description of a software system into a structured
security analysis. It supports two frameworks:

- **STRIDE threat modeling:** credible attacker actions, questions that need
  more information, and rejected draft findings.
- **OWASP ASVS 5.0.0 applicability analysis:** the requirements that apply to
  the described system, and the questions that the description cannot answer.
  This is not a compliance assessment, and it never reports that a requirement
  passed.

Success is a report that an analyst can trust: each finding has evidence that
the analyst can check against the submitted text.

## Positioning

Models make the security argument, but code checks the model. Code verifies
each quote against the submitted sources, each element reference, each claim
ID and each verdict of the reviewer. No finding reaches the report without
checked evidence. A finding that depends on a fact that the input does not
state is marked `needs-info`, and is never shown as confirmed.

## Operating Context

- An organisation runs Katra on its own infrastructure, with its own OIDC
  identity provider, passkeys, and its own model vendor.
- A user submits a system description as text, files or images, selects one or
  more frameworks, and follows the progress of the job.
- The report shows the System Model (elements, data flows and trust
  boundaries), the findings of each framework, and the evidence of each
  finding.
- Analysts work through a review queue and record rulings on findings.
- Machine Accounts use the `/v1` job API with an API Key or an OIDC token.
  This API has no pages.

## Capabilities and Constraints

- The web app is a FastAPI service with server-rendered HTML templates and
  plain JavaScript in `webapp/static/`. It has no frontend framework and no
  build step.
- The pages use the STRIDE terms: element, data flow, trust boundary. Each
  term has the meaning that `GLOSSARY.md` gives it.
- The product is in early active development, and breaking changes occur.

## Brand Commitments

- The name is Katra.
- The terms of `GLOSSARY.md` are binding. A page does not replace a defined
  term with a synonym.

## Evidence on Hand

- `README.md` describes the analysis path and the report.
- `docs/adr/` holds the design decisions, and `docs/Web-App.md` is the guide
  to the web app.
- Katra has no published customers, testimonials, case studies or
  benchmarks. Do not invent them.

## Product Principles

1. Show the evidence beside the claim. An analyst must see why a finding
   exists, and where in the submitted text it comes from.
2. State an unknown as unknown. A question or a `needs-info` finding is a
   correct result, not a failure to hide.
3. Code decides what a fixed rule can decide, and a model gets only the
   judgement that remains.
4. Serve analysts and engineers with one set of pages. Neither audience gets
   a reduced view.

## Accessibility & Inclusion

The pages must meet WCAG 2.2 AA.
