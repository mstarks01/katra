"""No provider error text that a person can send holds a private value.

:data:`ERRORS` holds one error for each vendor, in the words that the vendor
uses, with the values that the vendor itself looks up. The tests of the files
that each eval program writes read it too (``test_accept_cost_lints.py``).
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote

import pytest

from katra.error_text import clean_error, clean_error_text
from katra.vendors import (
    BEDROCK_REGION_VAR,
    VENDORS,
    VERTEX_LOCATION_VAR,
    VERTEX_PROJECT_VAR,
    VendorName,
)
from tests.factories import secret_env

PROJECT = "acme-threat-models-4711"
NUMBER = "839201746512"
ACCOUNT = "123456789012"
ORG_UUID = "0f6c1b1e-1111-4222-8333-9a9a9a9a9a9a"


@dataclass(frozen=True)
class Said:
    """The error text of a vendor, what it must lose and what it must keep."""

    text: str
    private: tuple[str, ...]
    kept: tuple[str, ...]


ERRORS: Mapping[VendorName, Said] = {
    "vertex": Said(
        "404 NOT_FOUND. Publisher Model `projects/acme-threat-models-4711/locations/"
        "us-east5/publishers/google/models/gemini-3.8-flash` was not found."
        ' {"consumer": "projects/839201746512", "containerInfo": "839201746512",'
        ' "x": "project_number:839201746512"} Permission denied on resource project'
        " other-quota-9: grant the caller permission to use project other-quota-9."
        " Project 'other-quota-9' not found. The project other-quota-9 has been"
        ' deleted. {"project_id": "acmecorp"} Consumer \'project:acmecorp\' has been'
        " suspended. https:\\/\\/host\\/v1\\/projects\\/839201746512\\/locations"
        " Vertex AI API has not been used in project 839201746512 before or it is"
        " disabled: https://console.developers.google.com/apis/api/"
        "aiplatform.googleapis.com/overview?project=839201746512"
        " POST /v1/projects%2Facme-threat-models-4711%2Flocations%2Fus-east5"
        " projects%2F839201746512%2Flocations by"
        " sweeps@acme-threat-models-4711.iam.gserviceaccount.com and"
        " 839201746512-compute@developer.gserviceaccount.com and"
        " service-839201746512@gcp-sa-aiplatform.iam.gserviceaccount.com"
        " Authorization: Bearer ya29.a0Af_H6SMBx-secret",
        (PROJECT, NUMBER, "other-quota-9", "acmecorp", "a0Af_H6SMBx"),
        ("404 NOT_FOUND", "us-east5", "models/gemini-3.8-flash", "was not found"),
    ),
    "anthropic": Said(
        "429 rate_limit_error: This request would exceed your organization's rate"
        f" limit of 30,000 input tokens per minute (org: {ORG_UUID}, model:"
        f" claude-opus-5-5). headers: {{'anthropic-organization-id': '{ORG_UUID}'}}"
        f" exceed the rate limit for your organization ({ORG_UUID}) of 30,000",
        (ORG_UUID,),
        ("429 rate_limit_error", "30,000 input tokens", "model: claude-opus-5-5"),
    ),
    "openai": Said(
        "403 Project `proj_a1B2c3D4e5F6g7H8` does not have access to model gpt-5.6."
        " Rate limit reached for gpt-5.6 in organization org-Z9y8X7w6V5u4T3s2 on"
        " tokens per min (TPM): Limit 30000 in organization user-q1W2e3R4t5Y6."
        " {'openai-organization': 'acme-corp-x1', \"project_id\":"
        " \"proj_a1B2c3D4e5F6g7H8\", 'openai-project': 'proj_a1B2c3D4e5F6g7H8'}",
        ("a1B2c3D4e5F6g7H8", "Z9y8X7w6V5u4T3s2", "q1W2e3R4t5Y6", "acme-corp-x1"),
        ("403", "does not have access to model gpt-5.6", "Limit 30000"),
    ),
    "bedrock": Said(
        "403 AccessDeniedException: User: arn:aws:sts::123456789012:assumed-role/"
        "sweeps/run is not authorized to perform: bedrock:InvokeModel on resource:"
        " arn:aws:bedrock:us-west-2:123456789012:inference-profile/us.anthropic."
        "claude-opus-5-5 url /model/arn%3Aaws%3Abedrock%3Aus-west-2%3A123456789012"
        "%3Ainference-profile and account 123456789012"
        " x-amz-security-token: IQoJb3JpZ2luX2VjEXAMPLE",
        (ACCOUNT, "IQoJb3JpZ2luX2Vj"),
        ("403 AccessDeniedException", "us-west-2", "claude-opus-5-5"),
    ),
    "gemini": Said(
        "429 RESOURCE_EXHAUSTED for gemini-3.8-flash: Quota exceeded for consumer"
        " 'project_number:839201746512' {\\\"consumer\\\":"
        ' \\"projects/839201746512\\"}',
        (NUMBER,),
        ("429 RESOURCE_EXHAUSTED", "gemini-3.8-flash", "Quota exceeded"),
    ),
    "openrouter": Said(
        '{"error":{"message":"Provider returned error","code":429,"metadata":{"raw":'
        '"anthropic/claude-opus-5 is rate-limited upstream"}},'
        '"user_id":"user_2aBcDeFgHiJkLmNoPq"}',
        ("2aBcDeFgHiJkLmNoPq",),
        ('"code":429', "anthropic/claude-opus-5 is rate-limited upstream"),
    ),
}


def private_env() -> dict[str, str]:
    """A setting for each variable of each vendor, with a value that no other
    text holds. A credential also has the characters that a URL encodes."""
    env = {
        VERTEX_PROJECT_VAR: PROJECT,
        VERTEX_LOCATION_VAR: "us-east5",
        BEDROCK_REGION_VAR: "us-west-2",
    }
    for vendor in VENDORS.values():
        for var in vendor.all_secret_env_vars():
            env |= secret_env(var, f"key-of-{vendor.name}/a+b==")
    return env


def deployment_values(env: Mapping[str, str]) -> list[str]:
    """Each private value of ``env``, over every vendor."""
    return sorted(
        {v for vendor in VENDORS.values() for v in vendor.private_values(env).values()}
    )


def leaks(text: str, env: Mapping[str, str]) -> list[str]:
    """Each private value of :data:`ERRORS` or of ``env`` that ``text`` holds, as
    written or percent-encoded, in any letter case."""
    values = {value for said in ERRORS.values() for value in said.private}
    values |= set(deployment_values(env))
    spelled = {form for value in values for form in (value, quote(value, safe=""))}
    return sorted(form for form in spelled if form.lower() in text.lower())


def test_each_vendor_has_an_error():
    assert set(ERRORS) == set(VENDORS)


@pytest.mark.parametrize("name", sorted(ERRORS))
def test_the_error_of_a_vendor_loses_its_private_values_and_keeps_its_fault(name):
    said = ERRORS[name]
    env = private_env()

    cleaned = clean_error_text(said.text, env)

    assert leaks(said.text, env)
    assert leaks(cleaned, env) == []
    assert [words for words in said.kept if words not in cleaned] == []


@pytest.mark.parametrize("name", sorted(VENDORS))
def test_each_private_value_becomes_the_name_of_its_variable(name):
    """In each spelling that a request, a URL or a quoted message gives it."""
    env = private_env()
    for var, value in VENDORS[name].private_values(env).items():
        for spelled in (
            value,
            quote(value, safe=""),
            quote(value, safe="").lower(),
            json.dumps(value),
            repr(value.upper()),
        ):
            cleaned = clean_error_text(f"the request {spelled} failed", env)

            assert leaks(cleaned, env) == []
            assert f"${{{var}}}" in cleaned


def test_a_chained_error_loses_the_values_of_its_cause():
    """A provider library puts the text of the cause in its own message."""
    env = private_env()
    cause = ConnectionError(ERRORS["vertex"].text)

    cleaned = clean_error(RuntimeError(f"VertexAIException - {cause!r}"), env)

    assert cleaned.startswith("RuntimeError: VertexAIException - ConnectionError(")
    assert leaks(cleaned, env) == []


@pytest.mark.parametrize("name", sorted(VENDORS))
def test_a_region_survives(name):
    env = private_env()
    region = f"wrong region {env[VERTEX_LOCATION_VAR]} or {env[BEDROCK_REGION_VAR]}"

    assert clean_error_text(region, env) == region
    assert not {VERTEX_LOCATION_VAR, BEDROCK_REGION_VAR} & set(
        VENDORS[name].private_values(env)
    )


@pytest.mark.parametrize(
    "text",
    [
        "project: None, location: us-east5",
        "project_id=None",
        "Project 'None' not found",
        '{"project_id": "null"}',
        "project: 403 Permission denied",
        "Could not get project: 404 NOT_FOUND",
        "project_id: PERMISSION_DENIED",
        "the project/location pair is not valid",
        "the resource project cannot be found",
        "Project quota exceeded in organization settings",
        "your account has 12 requests left",
    ],
)
def test_the_words_that_state_a_fault_survive(text):
    assert clean_error_text(text, private_env()) == text


@pytest.mark.parametrize(
    "run",
    ["1", "a", "-", " ", "a-", "1.", "projects/", "project ", "account ", "arn:aws:"]
    + ["org-", "organization ", "a@", "user_id", "%25", "'", "project:", "\\"],
)
def test_a_long_text_takes_a_short_time(run):
    """A provider error can repeat a whole request."""
    text = run * (40_000 // len(run))
    env = private_env()

    began = time.perf_counter()
    clean_error_text(text, env)

    assert time.perf_counter() - began < 2.0


def test_a_credential_that_no_variable_holds_is_hidden():
    key = "sk-ant-" + "a1" * 20

    assert clean_error_text(f"401 invalid x-api-key {key}", {}) == (
        "401 invalid x-api-key <credential>"
    )


@pytest.mark.parametrize("name", sorted(VENDORS))
def test_each_shape_names_what_it_hides(name):
    for pattern in VENDORS[name].private_shapes:
        assert set(pattern.groupindex) <= {"account", "token"}
        assert pattern.groups == 1
