"""Secret fields on the credential models carry a marker a viewer masks by."""

from __future__ import annotations

import json
from pathlib import Path

from fabricgym._domain.fabric.credentials import (
    CREDENTIAL_MODELS,
    SECRET_FORMAT,
    GnmiMtlsCredential,
    PasswordCredential,
    SSHAgentCredential,
    SSHKeyCredential,
    secret_pointers,
)

REPO_ROOT = Path(__file__).resolve().parents[4]

# Closed classification: every credential field is either marked secret or
# listed here with the reason it is not. A new field fails the test until sorted.
NON_SECRET_FIELDS: dict[tuple[type, str], str] = {
    (PasswordCredential, "method"): "type selector constant",
    (PasswordCredential, "username"): "login name, not a secret",
    (SSHKeyCredential, "method"): "type selector constant",
    (SSHKeyCredential, "username"): "login name, not a secret",
    (SSHKeyCredential, "key_path"): "path to the key file, not the key itself",
    (SSHAgentCredential, "method"): "type selector constant",
    (SSHAgentCredential, "username"): "login name, not a secret",
    (SSHAgentCredential, "agent_socket"): "socket path, not a secret",
    (GnmiMtlsCredential, "method"): "type selector constant",
    (GnmiMtlsCredential, "client_cert_path"): "path to a public certificate",
    (GnmiMtlsCredential, "client_key_path"): "path to the key file, not the key itself",
    (GnmiMtlsCredential, "ca_cert_path"): "path to a public CA certificate",
}


def _is_marked(field) -> bool:
    return (field.json_schema_extra or {}).get("format") == SECRET_FORMAT


def test_every_credential_field_is_classified():
    for model in CREDENTIAL_MODELS:
        for name, field in model.model_fields.items():
            listed = (model, name) in NON_SECRET_FIELDS
            assert _is_marked(field) != listed, (
                f"{model.__name__}.{name} must be either marked secret or in NON_SECRET_FIELDS"
            )
    known = {(m, n) for m in CREDENTIAL_MODELS for n in m.model_fields}
    assert set(NON_SECRET_FIELDS) <= known, "NON_SECRET_FIELDS names a field that does not exist"


def test_secret_pointers():
    assert sorted(secret_pointers()) == ["credentials/*/passphrase", "credentials/*/password"]


def test_generated_credentials_schema_marks_secrets():
    schema = json.loads((REPO_ROOT / "fabric/schemas/credentials.json").read_text())
    defs = schema["$defs"]
    assert defs["PasswordCredential"]["properties"]["password"]["format"] == SECRET_FORMAT
    assert defs["SSHKeyCredential"]["properties"]["passphrase"]["format"] == SECRET_FORMAT


def test_credential_models_follow_the_registry():
    from fabricgym._domain.fabric.credentials import _CREDENTIAL_TYPES

    assert CREDENTIAL_MODELS == tuple(_CREDENTIAL_TYPES.values())


def test_generated_credentials_schema_takes_an_empty_store_written_as_block_yaml():
    """`credentials:` with no entry under it (YAML null) is an empty store, as `credentials init`
    writes one. The map's entries stay on the same node, so editors still complete them."""
    import jsonschema
    import yaml

    from fabricgym._domain.fabric.credentials import CredentialStore

    schema = json.loads((REPO_ROOT / "fabric/schemas/credentials.json").read_text())
    store = schema["properties"]["credentials"]
    assert store["type"] == ["object", "null"]
    assert "oneOf" in store["additionalProperties"]
    jsonschema.validate(yaml.safe_load("credentials:\n"), schema)
    assert len(CredentialStore.from_dict({"credentials": None})) == 0


def test_generated_credentials_schema_requires_each_entrys_method():
    """The loader refuses an entry with no `method` (it picks the kind), so the schema does:
    without it, an entry with only `username` passed as an ssh_agent login."""
    import jsonschema
    import pytest
    import yaml

    from fabricgym._domain.fabric.credentials import CredentialStore

    schema = json.loads((REPO_ROOT / "fabric/schemas/credentials.json").read_text())
    for definition in schema["$defs"].values():
        assert definition["required"][0] == "method"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(yaml.safe_load("credentials:\n  eos:\n    username: admin\n"), schema)
    with pytest.raises(ValueError, match="Unknown credential method"):
        CredentialStore.from_dict({"credentials": {"eos": {"username": "admin"}}})


def test_a_field_the_kind_does_not_have_is_refused_not_dropped():
    """A field left over from another method (a `password` under an ssh_key entry) was
    accepted by the schema and dropped by the loader, so the login silently went without it.
    Every kind forbids fields it does not have, in the schema and in the loader."""
    import jsonschema
    import pytest
    import yaml

    from fabricgym._domain.fabric.credentials import CredentialStore

    schema = json.loads((REPO_ROOT / "fabric/schemas/credentials.json").read_text())
    for definition in schema["$defs"].values():
        assert definition["additionalProperties"] is False
    text = "credentials:\n  eos:\n    method: ssh_key\n    username: admin\n    key_path: k\n    password: pw\n"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(yaml.safe_load(text), schema)
    with pytest.raises(ValueError, match="password"):
        CredentialStore.from_dict(yaml.safe_load(text))
