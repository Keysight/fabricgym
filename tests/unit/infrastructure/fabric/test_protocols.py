from fabricgym._infrastructure.fabric.protocols import PlatformDeployer


class TestPlatformDeployerProtocol:
    def test_protocol_has_required_methods(self):
        assert hasattr(PlatformDeployer, "deploy")
        assert hasattr(PlatformDeployer, "destroy")
        assert not hasattr(PlatformDeployer, "inspect")  # removed: nothing called it
