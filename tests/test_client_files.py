"""The reader of a provider's Client File (ADR 0168)."""

from __future__ import annotations

import json
from typing import get_args

import pytest

from webapp.client_files import (
    CLIENT_FILE_READERS,
    GOOGLE_ISSUER,
    ClientFileRefused,
    ClientFileShape,
    ClientValues,
    read_client_file,
)

SECRET = "the-secret-of-the-file"


def test_each_shape_has_one_reader():
    assert set(CLIENT_FILE_READERS) == set(get_args(ClientFileShape))


@pytest.mark.parametrize(
    ("document", "values"),
    [
        (
            {"web": {"client_id": "web-1", "client_secret": SECRET}},
            ClientValues(GOOGLE_ISSUER, "web-1", SECRET),
        ),
        (
            {
                "realm": "staff",
                "auth-server-url": "https://sso.example.com/",
                "ssl-required": "external",
                "resource": "katra",
                "credentials": {"secret": SECRET},
                "confidential-port": 0,
            },
            ClientValues("https://sso.example.com/realms/staff", "katra", SECRET),
        ),
        (
            {
                "realm": "staff",
                "auth-server-url": "https://sso.example.com/auth",
                "resource": "katra",
                "credentials": {"secret": SECRET},
            },
            ClientValues("https://sso.example.com/auth/realms/staff", "katra", SECRET),
        ),
        (
            {
                "appId": "11111111-2222-3333-4444-555555555555",
                "password": SECRET,
                "tenant": "66666666-7777-8888-9999-000000000000",
            },
            ClientValues(
                "https://login.microsoftonline.com/"
                "66666666-7777-8888-9999-000000000000/v2.0",
                "11111111-2222-3333-4444-555555555555",
                SECRET,
            ),
        ),
    ],
    ids=["google", "keycloak", "keycloak-auth-path", "azure-cli"],
)
def test_each_shape_gives_the_issuer_the_client_id_and_the_secret(document, values):
    assert read_client_file(json.dumps(document)) == values


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[" * 200_000,
        json.dumps([{"web": {"client_id": "a", "client_secret": SECRET}}]),
        json.dumps({"installed": {"client_id": "a", "client_secret": SECRET}}),
        json.dumps({"web": {"client_id": "a"}}),
        json.dumps({"web": {"client_id": "a", "client_secret": ""}}),
        json.dumps({"web": {"client_id": 7, "client_secret": SECRET}}),
        json.dumps({"appId": "a", "password": SECRET}),
        json.dumps(
            {
                "realm": "staff",
                "auth-server-url": "https://sso.example.com",
                "resource": "katra",
                "credentials": SECRET,
            }
        ),
    ],
    ids=[
        "not-json",
        "deeply-nested",
        "a-list",
        "google-installed",
        "no-secret",
        "empty-secret",
        "a-number",
        "no-tenant",
        "credentials-not-an-object",
    ],
)
def test_a_file_of_no_shape_is_refused_without_its_secret(text):
    with pytest.raises(ClientFileRefused) as refused:
        read_client_file(text)
    assert SECRET not in str(refused.value)
    assert "The page takes three client files" in str(refused.value)


@pytest.mark.parametrize(
    "document",
    [
        {"appId": "a", "password": SECRET, "tenant": "x/../../evil"},
        {"appId": "a", "password": SECRET, "tenant": "x?y"},
        {
            "realm": "a#b",
            "auth-server-url": "https://sso.example.com",
            "resource": "katra",
            "credentials": {"secret": SECRET},
        },
    ],
)
def test_a_value_must_stay_one_segment_of_the_issuer_path(document):
    with pytest.raises(ClientFileRefused, match="path segment"):
        read_client_file(json.dumps(document))
