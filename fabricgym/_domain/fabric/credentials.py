"""Credential store for SSH access to physical devices."""

from __future__ import annotations

from pathlib import Path
from typing import Final, Union, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field

SECRET_FORMAT: Final = "password"
"""JSON Schema `format` marking a field whose value is a secret (masked by viewers)."""


class PasswordCredential(BaseModel):
    """Username/password SSH credential.

    The SSH client offers only this password: no agent keys, no key files.
    Prefer [SSHKeyCredential][] or [SSHAgentCredential][] where the device
    accepts keys, since this one keeps the secret in the credentials file.

    Since: v1.0.0
    """

    # extra='forbid', as GnmiMtlsCredential: a field another kind has (a `password` left
    # under an ssh_key entry after its method changed) or a misspelt one fails at load,
    # rather than being dropped while the login goes on without it. The schema then says
    # additionalProperties: false, so editors flag it too.
    model_config = ConfigDict(extra="forbid")

    method: str = Field(
        default="password",
        description="Credential type selector in credentials.yaml; always 'password'.",
    )
    username: str = Field(description="Login user on the device.")
    password: str = Field(
        description="Login password, stored in plain text in the file.",
        json_schema_extra={"format": SECRET_FORMAT},
    )


class SSHKeyCredential(BaseModel):
    """Username + private-key-file SSH credential.

    The SSH client offers only this key file: no agent, no other keys, so a
    device's limit on auth attempts is not used up by the wrong keys.

    Since: v1.0.0
    """

    # extra='forbid', as GnmiMtlsCredential: a field another kind has (a `password` left
    # under an ssh_key entry after its method changed) or a misspelt one fails at load,
    # rather than being dropped while the login goes on without it. The schema then says
    # additionalProperties: false, so editors flag it too.
    model_config = ConfigDict(extra="forbid")

    method: str = Field(
        default="ssh_key",
        description="Credential type selector in credentials.yaml; always 'ssh_key'.",
    )
    username: str = Field(description="Login user on the device.")
    key_path: str = Field(
        description=(
            "Path to the private key file. `~` is expanded and a relative path resolves "
            "against the credentials file's directory when loaded from YAML."
        )
    )
    passphrase: str | None = Field(
        default=None,
        description=(
            "Passphrase for an encrypted key. Fabric and switch SSH use it; a workload "
            "executor's subprocess `ssh` cannot, so it refuses a key with a passphrase: "
            "load that key into an agent and use SSHAgentCredential there."
        ),
        json_schema_extra={"format": SECRET_FORMAT},
    )


class SSHAgentCredential(BaseModel):
    """Use a running SSH agent for authentication.

    Suitable for setups where private keys are held by an agent (1Password,
    ssh-agent, gpg-agent, etc.) and never written to disk. Paramiko discovers
    the agent via ``SSH_AUTH_SOCK`` when neither ``password`` nor ``key_filename``
    is passed to ``connect``.

    On macOS the OS-default ``SSH_AUTH_SOCK`` points at the launchd-managed
    agent which is typically empty; agents like 1Password expose their keys
    via a custom socket path. Set ``agent_socket`` to that path to override
    the env var for the duration of the connection. ``~`` is expanded.

    Since: v1.0.0
    """

    # extra='forbid', as GnmiMtlsCredential: a field another kind has (a `password` left
    # under an ssh_key entry after its method changed) or a misspelt one fails at load,
    # rather than being dropped while the login goes on without it. The schema then says
    # additionalProperties: false, so editors flag it too.
    model_config = ConfigDict(extra="forbid")

    method: str = Field(
        default="ssh_agent",
        description="Credential type selector in credentials.yaml; always 'ssh_agent'.",
    )
    username: str = Field(description="Login user on the device.")
    agent_socket: str | None = Field(
        default=None,
        description=(
            "Agent socket path to use instead of `SSH_AUTH_SOCK` for the connection; `~` "
            "is expanded. None uses the environment's agent."
        ),
    )


class GnmiMtlsCredential(BaseModel):
    """mTLS client material for gNMI.

    Referenced from a node's [GnmiConfig][] `credential_ref` when its
    `tls_mode` is 'mtls-skip-verify' or 'mtls-verify'. It cannot be used for
    SSH; executors refuse it. Unknown keys are rejected, so a misspelt path
    field fails at load.

    Since: v1.0.0
    """

    # extra='forbid' so a typo in a path field (e.g. `client_crt_path`)
    # fails loudly at credentials.yaml load time instead of silently
    # dropping to the default and breaking the resolver downstream.
    model_config = ConfigDict(extra="forbid")

    method: str = Field(
        default="gnmi_mtls",
        description="Credential type selector in credentials.yaml; always 'gnmi_mtls'.",
    )
    client_cert_path: str = Field(
        description=(
            "Path to the client certificate (PEM) presented to the gNMI server. `~` is "
            "expanded and a relative path resolves against the credentials file's directory."
        )
    )
    client_key_path: str = Field(
        description="Path to the client certificate's private key (PEM); resolved like `client_cert_path`."
    )
    ca_cert_path: str | None = Field(
        default=None,
        description=(
            "Path to the CA certificate that signed the server's certificate. Required "
            "for tls_mode 'mtls-verify'; unused by 'mtls-skip-verify'."
        ),
    )


Credential = Union[PasswordCredential, SSHKeyCredential, SSHAgentCredential, GnmiMtlsCredential]
"""Union of the supported credential types: password, SSH key, SSH agent, gNMI mTLS.

Since: v1.0.0
"""

# Type alias for SSH-capable credentials (excludes gNMI-only types)
SSHCapableCredential = Union[PasswordCredential, SSHKeyCredential, SSHAgentCredential]

_CREDENTIAL_TYPES: dict[str, type[BaseModel]] = {
    "password": PasswordCredential,
    "ssh_key": SSHKeyCredential,
    "ssh_agent": SSHAgentCredential,
    "gnmi_mtls": GnmiMtlsCredential,
}


CREDENTIAL_MODELS: Final = tuple(_CREDENTIAL_TYPES.values())
"""The credential models, in registry order (the order the credentials schema lists them).

Derived from the registry, so a new credential type is covered without a second edit.
"""


def secret_pointers() -> list[str]:
    """Return JSON-pointer-like paths of the secret fields in a credentials file.

    Derived from the `format` marker on the credential models' fields, so a new
    secret field is picked up by marking it. Paths look like
    `credentials/*/password`; `*` stands for any credential name.
    """
    names: dict[str, None] = {}
    for model in CREDENTIAL_MODELS:
        for name, field in model.model_fields.items():
            extra = field.json_schema_extra
            if isinstance(extra, dict) and extra.get("format") == SECRET_FORMAT:
                names[name] = None
    return [f"credentials/*/{name}" for name in names]


class CredentialStore:
    """Named collection of credentials loaded from YAML.

    Topologies and site files refer to credentials by name
    (`credential_ref`); this store resolves the names. Load it from a
    credentials file with `load_yaml`, or build it from a dict with
    `from_dict` (the dict has the file's shape: a top-level `credentials:`
    map of name to entry, each entry's `method` choosing its type). Look
    entries up with `store[name]` and `name in store`.

    Example:
        ```python
        from fabricgym.fabric import CredentialStore

        store = CredentialStore.from_dict(
            {"credentials": {"lab": {"method": "password", "username": "admin", "password": "x"}}}
        )
        assert "lab" in store
        ```

    Since: v1.0.0
    """

    file_kind: str = "credentials"
    """File-type marker for YAML tooling; always 'credentials'."""

    def __init__(self, credentials: dict[str, Credential]) -> None:
        self._credentials = credentials

    def __len__(self) -> int:
        return len(self._credentials)

    def __contains__(self, key: str) -> bool:
        return key in self._credentials

    def __getitem__(self, key: str) -> Credential:
        return self._credentials[key]

    def names(self) -> set[str]:
        """Return all credential names. Public alternative to reaching into
        ``_credentials`` — callers that need to cross-reference credential
        references against the store should use this."""
        return set(self._credentials)

    @classmethod
    def from_dict(cls, data: dict, base_dir: Path | None = None) -> CredentialStore:
        """Build a CredentialStore from a parsed yaml dict.

        When ``base_dir`` is provided, any path-typed credential fields
        (``client_cert_path``, ``client_key_path``, ``ca_cert_path`` on
        ``GnmiMtlsCredential``, ``key_path`` on ``SSHKeyCredential``) are
        normalized: ``~`` is expanded, and relative paths are resolved
        against ``base_dir``. This is how ``load_yaml`` lets operators
        co-locate cert files with their credentials.yaml. Direct callers
        of ``from_dict`` (e.g. unit tests) can omit ``base_dir`` to keep
        the strings verbatim.
        """
        # `credentials:` with nothing under it (YAML null) is an empty store, as
        # `credentials init` writes one: block YAML, ready for entries below it.
        raw = data.get("credentials") or {}
        credentials: dict[str, Credential] = {}
        for name, entry in raw.items():
            method = entry.get("method", "")
            cred_cls = _CREDENTIAL_TYPES.get(method)
            if cred_cls is None:
                raise ValueError(
                    f"Unknown credential method '{method}' for '{name}'. "
                    f"Supported: {list(_CREDENTIAL_TYPES.keys())}"
                )
            if base_dir is not None:
                entry = _resolve_paths(entry, base_dir)
            credentials[name] = cast(Credential, cred_cls.model_validate(entry))
        return cls(credentials)

    @classmethod
    def load_yaml(cls, path: Path) -> CredentialStore:
        """Load a credentials YAML file, resolving key and certificate paths against its directory.

        Raises:
            ValueError: If an entry's `method` is not a supported credential type.
        """
        data = yaml.safe_load(path.read_text())
        return cls.from_dict(data, base_dir=path.parent)


_PATH_FIELDS_BY_METHOD: dict[str, tuple[str, ...]] = {
    "ssh_key": ("key_path",),
    "gnmi_mtls": ("client_cert_path", "client_key_path", "ca_cert_path"),
}


def _resolve_paths(entry: dict, base_dir: Path) -> dict:
    """Return a copy of ``entry`` with file-path fields normalized.

    ``~`` is expanded; relative paths resolve against ``base_dir`` (the
    credentials.yaml directory). Absolute paths pass through unchanged.
    Missing/None entries are left alone so optional fields keep their
    default values.
    """
    method = entry.get("method", "")
    path_fields = _PATH_FIELDS_BY_METHOD.get(method, ())
    if not path_fields:
        return entry
    out = dict(entry)
    for field in path_fields:
        raw = out.get(field)
        if not isinstance(raw, str):
            continue
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = (base_dir / p).resolve()
        out[field] = str(p)
    return out
