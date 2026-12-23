from unittest.mock import patch

import pytest

from fabricgym._domain.fabric.credentials import (
    CredentialStore,
    GnmiMtlsCredential,
    PasswordCredential,
    SSHAgentCredential,
)
from fabricgym._domain.fabric.deployed import ExecutorConfig
from fabricgym._infrastructure.fabric.executor_factory import (
    ExecutorError,
    _is_local_host,
    create_executor,
)
from fabricgym._infrastructure.workloads.executor import LocalExecutor, SSHExecutor


class TestExecutorFactory:
    def test_create_docker_executor(self):
        config = ExecutorConfig.model_validate({"type": "docker", "container_id": "clab-host1"})
        executor = create_executor(config)
        assert executor is not None
        assert hasattr(executor, "execute")

    def test_create_ssh_executor(self):
        config = ExecutorConfig.model_validate(
            {"type": "ssh", "host": "192.168.1.10", "user": "admin", "interface": "eth1"}
        )
        executor = create_executor(config)
        assert executor is not None
        assert hasattr(executor, "execute")

    def test_unknown_type_raises(self):
        config = ExecutorConfig.model_validate({"type": "unknown"})
        with pytest.raises(ExecutorError, match="Unknown executor type"):
            create_executor(config)

    def test_ssh_executor_with_vrf(self):
        """`vrf` extras flow through to SSHExecutor and wrap commands.

        Lets a DeployedTopology declare host endpoints bound to a per-NIC
        Linux VRF on a shared SSH host, without per-runner code knowing
        about routing context.
        """
        config = ExecutorConfig.model_validate(
            {
                "type": "ssh",
                "host": "user@host0",
                "interface": "enp79s0f1np1",
                "vrf": "vrf-fab1",
            }
        )
        executor = create_executor(config)
        assert getattr(executor, "vrf", None) == "vrf-fab1"

    def test_create_executor_rejects_ixos_with_helpful_message(self):
        """kind: ixos shouldn't be routed through create_executor. Phase 1
        contract: callers filter by kind first, or consume via WorkloadEndpoint."""
        config = ExecutorConfig(type="ixos", host="aresone1.test.local")
        with pytest.raises(ExecutorError, match="controller owns AresONE chassis"):
            create_executor(config)

    def test_ssh_executor_without_interface_has_none_and_get_ip_refuses(self):
        """A4-sec, moved: a host with no fabric interface (a hosts-only fabric) gets
        an executor without one, and anything asking for its fabric IP fails
        loudly. Nothing ever falls back to eth0."""
        from fabricgym._infrastructure.workloads.executor import ExecutionError

        config = ExecutorConfig.model_validate({"type": "ssh", "host": "192.0.2.10"})
        ex = create_executor(config)
        assert isinstance(ex, SSHExecutor) and ex.interface is None
        with pytest.raises(ExecutionError, match="no fabric interface"):
            ex.get_ip()

    def test_local_executor_without_interface(self):
        from fabricgym._infrastructure.workloads.executor import ExecutionError

        ex = create_executor(ExecutorConfig.model_validate({"type": "ssh", "host": "127.0.0.1"}))
        assert isinstance(ex, LocalExecutor) and ex.interface is None
        with pytest.raises(ExecutionError, match="no fabric interface"):
            ex.get_ip()


class TestCreateExecutorCredentialResolution:
    def test_resolves_credential_ref_from_store(self):
        store = CredentialStore({"agent-user": SSHAgentCredential(username="agent-user")})
        config = ExecutorConfig.model_validate(
            {
                "type": "ssh",
                "host": "host0",
                "interface": "enp1s0",
                "credential_ref": "agent-user",
            }
        )
        executor = create_executor(config, credential_store=store)
        assert isinstance(executor, SSHExecutor)
        assert executor._username == "agent-user"

    def test_credential_ref_without_store_raises(self):
        config = ExecutorConfig.model_validate(
            {
                "type": "ssh",
                "host": "host0",
                "interface": "enp1s0",
                "credential_ref": "agent-user",
            }
        )
        with pytest.raises(ExecutorError, match="agent-user.*no CredentialStore"):
            create_executor(config)

    def test_credential_ref_missing_in_store_raises(self):
        store = CredentialStore({"other": SSHAgentCredential(username="o")})
        config = ExecutorConfig.model_validate(
            {
                "type": "ssh",
                "host": "host0",
                "interface": "enp1s0",
                "credential_ref": "agent-user",
            }
        )
        with pytest.raises(ExecutorError, match="agent-user.*not found.*available"):
            create_executor(config, credential_store=store)

    def test_no_credential_ref_no_store_works(self):
        """Backwards compat for clab/nic-host paths."""
        config = ExecutorConfig.model_validate({"type": "ssh", "host": "host", "interface": "eth1"})
        executor = create_executor(config)
        assert isinstance(executor, SSHExecutor)
        assert executor._username is None
        assert executor._key_path is None

    def test_password_credential_rejected_at_executor_construction(self):
        from fabricgym._utils.ssh import SSHError

        store = CredentialStore({"sw": PasswordCredential(username="admin", password="x")})
        config = ExecutorConfig.model_validate(
            {"type": "ssh", "host": "h", "interface": "eth1", "credential_ref": "sw"}
        )
        with pytest.raises(SSHError, match="PasswordCredential"):
            create_executor(config, credential_store=store)


class TestLocalHostDetection:
    """The factory must route to LocalExecutor when the SSH target IS the
    running machine — orchestrating-from-the-host-itself triggers SSH-to-self
    which is unreliable under traffic load (sshd connection-rate ceilings,
    CPU contention with the saturated NIC)."""

    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.getfqdn")
    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.gethostname")
    def test_localhost_literal_is_local(self, mock_hostname, mock_fqdn):
        mock_hostname.return_value = "any-other-box"
        mock_fqdn.return_value = "any-other-box.example.com"
        assert _is_local_host("localhost")
        assert _is_local_host("127.0.0.1")
        assert _is_local_host("::1")

    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.getfqdn")
    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.gethostname")
    def test_short_hostname_match_is_local(self, mock_hostname, mock_fqdn):
        mock_hostname.return_value = "myhost"
        mock_fqdn.return_value = "myhost.example.com"
        assert _is_local_host("myhost")

    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.getfqdn")
    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.gethostname")
    def test_fqdn_match_is_local(self, mock_hostname, mock_fqdn):
        mock_hostname.return_value = "myhost"
        mock_fqdn.return_value = "myhost.example.com"
        assert _is_local_host("myhost.example.com")

    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.getfqdn")
    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.gethostname")
    def test_base_label_match_when_one_side_qualified(self, mock_hostname, mock_fqdn):
        """``socket.gethostname()`` often returns the short label while the
        topology YAML carries an FQDN. They should still match."""
        mock_hostname.return_value = "myhost"
        mock_fqdn.return_value = "myhost"  # FQDN unresolvable
        assert _is_local_host("myhost.somewhere.else")

    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.getfqdn")
    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.gethostname")
    def test_remote_hostname_is_not_local(self, mock_hostname, mock_fqdn):
        mock_hostname.return_value = "myhost"
        mock_fqdn.return_value = "myhost.example.com"
        assert not _is_local_host("other-box.example.com")

    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.getfqdn")
    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.gethostname")
    def test_user_at_host_strips_user(self, mock_hostname, mock_fqdn):
        mock_hostname.return_value = "myhost"
        mock_fqdn.return_value = "myhost.example.com"
        assert _is_local_host("admin@myhost")

    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.getfqdn")
    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.gethostname")
    def test_factory_routes_to_local_executor_for_local_host(self, mock_hostname, mock_fqdn):
        mock_hostname.return_value = "myhost"
        mock_fqdn.return_value = "myhost.example.com"
        config = ExecutorConfig.model_validate(
            {"type": "ssh", "host": "myhost.example.com", "interface": "eth1", "vrf": "vrf-fab1"}
        )
        executor = create_executor(config)
        assert isinstance(executor, LocalExecutor)
        assert executor.vrf == "vrf-fab1"
        assert executor.interface == "eth1"

    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.getfqdn")
    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.gethostname")
    def test_factory_routes_to_ssh_executor_for_remote_host(self, mock_hostname, mock_fqdn):
        mock_hostname.return_value = "myhost"
        mock_fqdn.return_value = "myhost.example.com"
        config = ExecutorConfig.model_validate(
            {"type": "ssh", "host": "remote-box", "interface": "eth1"}
        )
        executor = create_executor(config)
        assert isinstance(executor, SSHExecutor)

    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.getfqdn")
    @patch("fabricgym._infrastructure.fabric.executor_factory.socket.gethostname")
    def test_local_executor_skips_credential_lookup(self, mock_hostname, mock_fqdn):
        """LocalExecutor doesn't need SSH creds; the factory must not error
        out demanding a CredentialStore when the target is local."""
        mock_hostname.return_value = "myhost"
        mock_fqdn.return_value = "myhost.example.com"
        config = ExecutorConfig.model_validate(
            {
                "type": "ssh",
                "host": "myhost",
                "interface": "eth1",
                "credential_ref": "agent-user",
            }
        )
        # No CredentialStore passed — would normally raise for a remote host.
        executor = create_executor(config)
        assert isinstance(executor, LocalExecutor)

    def test_gnmi_mtls_credential_rejected_at_factory(self):
        """`gnmi_mtls` creds can't drive an SSH executor; the factory must fail loud.

        Pins the executor_factory.py guard added alongside GnmiMtlsCredential so a
        future refactor that drops the isinstance check shows up here, not as a
        runtime SSHError mid-workload.
        """
        store = CredentialStore(
            {
                "lab": GnmiMtlsCredential(client_cert_path="/c.cer", client_key_path="/c.key"),
            }
        )
        config = ExecutorConfig.model_validate(
            {"type": "ssh", "host": "h", "interface": "eth1", "credential_ref": "lab"}
        )
        with pytest.raises(ExecutorError, match="gnmi_mtls credential"):
            create_executor(config, credential_store=store)
