"""Tests for credential store domain model."""

import pytest
import yaml

from fabricgym._domain.fabric.credentials import (
    CredentialStore,
    PasswordCredential,
    SSHAgentCredential,
    SSHKeyCredential,
)


class TestCredentialModels:
    def test_password_credential(self):
        cred = PasswordCredential(username="admin", password="secret")
        assert cred.method == "password"
        assert cred.username == "admin"
        assert cred.password == "secret"

    def test_ssh_key_credential(self):
        cred = SSHKeyCredential(username="admin", key_path="~/.ssh/id_rsa")
        assert cred.method == "ssh_key"
        assert cred.key_path == "~/.ssh/id_rsa"
        assert cred.passphrase is None

    def test_ssh_key_with_passphrase(self):
        cred = SSHKeyCredential(username="admin", key_path="~/.ssh/id_rsa", passphrase="mypass")
        assert cred.passphrase == "mypass"

    def test_ssh_agent_credential(self):
        cred = SSHAgentCredential(username="adam")
        assert cred.method == "ssh_agent"
        assert cred.username == "adam"


class TestCredentialStore:
    def test_load_from_dict(self):
        data = {
            "credentials": {
                "sonic-admin": {
                    "method": "ssh_key",
                    "username": "admin",
                    "key_path": "~/.ssh/lab",
                },
                "host-root": {"method": "password", "username": "root", "password": "changeme"},
            }
        }
        store = CredentialStore.from_dict(data)
        assert len(store) == 2
        assert isinstance(store["sonic-admin"], SSHKeyCredential)
        assert isinstance(store["host-root"], PasswordCredential)

    def test_load_from_yaml(self, tmp_path):
        yaml_content = {
            "credentials": {
                "test-cred": {"method": "password", "username": "user", "password": "pass"}
            }
        }
        path = tmp_path / "creds.yaml"
        path.write_text(yaml.dump(yaml_content))
        store = CredentialStore.load_yaml(path)
        assert "test-cred" in store
        assert store["test-cred"].username == "user"

    def test_lookup_missing_key_raises(self):
        store = CredentialStore.from_dict({"credentials": {}})
        with pytest.raises(KeyError):
            store["nonexistent"]

    def test_unknown_method_raises(self):
        data = {"credentials": {"bad": {"method": "kerberos", "username": "admin"}}}
        with pytest.raises(ValueError, match="Unknown credential method"):
            CredentialStore.from_dict(data)

    def test_load_ssh_agent_credential(self):
        data = {"credentials": {"host-adam": {"method": "ssh_agent", "username": "adam"}}}
        store = CredentialStore.from_dict(data)
        assert isinstance(store["host-adam"], SSHAgentCredential)
        assert store["host-adam"].username == "adam"

    def test_gnmi_mtls_credential_minimal(self):
        from fabricgym._domain.fabric.credentials import GnmiMtlsCredential

        data = {
            "credentials": {
                "lab-mtls": {
                    "method": "gnmi_mtls",
                    "client_cert_path": "/etc/lab/client.cer",
                    "client_key_path": "/etc/lab/client.key",
                }
            }
        }
        store = CredentialStore.from_dict(data)
        cred = store["lab-mtls"]
        assert isinstance(cred, GnmiMtlsCredential)
        assert cred.client_cert_path == "/etc/lab/client.cer"
        assert cred.client_key_path == "/etc/lab/client.key"
        assert cred.ca_cert_path is None

    def test_gnmi_mtls_credential_with_ca(self):
        from fabricgym._domain.fabric.credentials import GnmiMtlsCredential

        data = {
            "credentials": {
                "lab-mtls": {
                    "method": "gnmi_mtls",
                    "client_cert_path": "/etc/lab/client.cer",
                    "client_key_path": "/etc/lab/client.key",
                    "ca_cert_path": "/etc/lab/ca.cer",
                }
            }
        }
        cred = CredentialStore.from_dict(data)["lab-mtls"]
        assert isinstance(cred, GnmiMtlsCredential)
        assert cred.ca_cert_path == "/etc/lab/ca.cer"

    def test_gnmi_mtls_paths_resolve_relative_to_credentials_yaml(self, tmp_path):
        """Relative paths in credentials.yaml resolve against the file's directory.

        Lets operators keep cert files alongside their lab config (e.g.
        ``../gnmi-certs/client.cer`` in a per-lab repo's
        ``fabric/credentials/``).
        """
        from fabricgym._domain.fabric.credentials import GnmiMtlsCredential

        # Layout: <tmp>/fabric/credentials/lab.yaml + <tmp>/fabric/gnmi-certs/{c.cer,c.key}
        (tmp_path / "fabric" / "credentials").mkdir(parents=True)
        (tmp_path / "fabric" / "gnmi-certs").mkdir()
        cert = tmp_path / "fabric" / "gnmi-certs" / "c.cer"
        key = tmp_path / "fabric" / "gnmi-certs" / "c.key"
        cert.write_text("CERT")
        key.write_text("KEY")
        creds_yaml = tmp_path / "fabric" / "credentials" / "lab.yaml"
        creds_yaml.write_text(
            "credentials:\n"
            "  lab-mtls:\n"
            "    method: gnmi_mtls\n"
            "    client_cert_path: ../gnmi-certs/c.cer\n"
            "    client_key_path: ../gnmi-certs/c.key\n"
        )

        store = CredentialStore.load_yaml(creds_yaml)
        cred = store["lab-mtls"]
        assert isinstance(cred, GnmiMtlsCredential)
        assert cred.client_cert_path == str(cert.resolve())
        assert cred.client_key_path == str(key.resolve())

    def test_gnmi_mtls_paths_expand_tilde(self, tmp_path, monkeypatch):
        """``~`` in a cert path expands to the operator's home directory."""
        from fabricgym._domain.fabric.credentials import GnmiMtlsCredential

        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))

        creds_yaml = tmp_path / "creds.yaml"
        creds_yaml.write_text(
            "credentials:\n"
            "  lab-mtls:\n"
            "    method: gnmi_mtls\n"
            "    client_cert_path: ~/certs/client.cer\n"
            "    client_key_path: ~/certs/client.key\n"
        )
        store = CredentialStore.load_yaml(creds_yaml)
        cred = store["lab-mtls"]
        assert isinstance(cred, GnmiMtlsCredential)
        assert cred.client_cert_path == str(fake_home / "certs" / "client.cer")
        assert cred.client_key_path == str(fake_home / "certs" / "client.key")

    def test_gnmi_mtls_rejects_unknown_fields(self):
        """A typo in a path field must fail loudly at load time.

        Without ``extra='forbid'`` a misspelled ``client_crt_path``
        would silently miss the required ``client_cert_path`` field
        and surface as a misleading downstream error.
        """
        data = {
            "credentials": {
                "lab-mtls": {
                    "method": "gnmi_mtls",
                    "client_crt_path": "/c.cer",  # typo: should be client_cert_path
                    "client_key_path": "/c.key",
                }
            }
        }
        with pytest.raises(Exception, match="client_crt_path|client_cert_path"):
            CredentialStore.from_dict(data)

    def test_gnmi_mtls_absolute_paths_pass_through_unchanged(self, tmp_path):
        """Absolute paths are kept verbatim — no base_dir resolution applied."""
        from fabricgym._domain.fabric.credentials import GnmiMtlsCredential

        creds_yaml = tmp_path / "creds.yaml"
        creds_yaml.write_text(
            "credentials:\n"
            "  lab-mtls:\n"
            "    method: gnmi_mtls\n"
            "    client_cert_path: /etc/lab/client.cer\n"
            "    client_key_path: /etc/lab/client.key\n"
        )
        store = CredentialStore.load_yaml(creds_yaml)
        cred = store["lab-mtls"]
        assert isinstance(cred, GnmiMtlsCredential)
        assert cred.client_cert_path == "/etc/lab/client.cer"
        assert cred.client_key_path == "/etc/lab/client.key"
