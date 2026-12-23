import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
from tests.platform_helpers import ROLE_DEFAULTS


class TestKindMapping:
    def test_resolve_image(self):
        km = KindMapping(
            image_template="docker-sonic-vs:{nos_version}", config_method="exec", telemetry="none"
        )
        assert km.resolve_image("202305") == "docker-sonic-vs:202305"

    def test_no_image_template(self):
        km = KindMapping(config_method="ssh", telemetry="none")
        assert km.resolve_image("202305") is None


class TestAddressingConfig:
    def test_addressing_rejects_mgmt_base(self):
        with pytest.raises(ValidationError, match="mgmt_base"):
            AddressingConfig.model_validate(
                {
                    "source": "allocate",
                    "fabric_base": "10.0.0.0/16",
                    "host_base": "10.1.0.0/16",
                    "mgmt_base": "172.20.0.0/16",
                }
            )

    def test_allocate_needs_only_fabric_and_host_pools(self):
        cfg = AddressingConfig.model_validate(
            {"source": "allocate", "fabric_base": "10.0.0.0/16", "host_base": "10.1.0.0/16"}
        )
        assert cfg.source == "allocate"


class TestPlatformMapping:
    def test_lookup_kind(self):
        pm = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="containerlab",
            addressing=AddressingConfig(
                source="allocate",
                fabric_base="10.0.0.0/16",
                host_base="10.1.0.0/16",
                fabric_prefix=31,
                host_prefix=24,
            ),
            kind_mappings={
                "sonic": KindMapping(
                    image_template="docker-sonic-vs:{nos_version}",
                    config_method="exec",
                    telemetry="none",
                    boot_delay=60,
                    resources={"shm_size": "4gb"},
                ),
                "linux": KindMapping(
                    image_template="nicolaka/netshoot:latest",
                    config_method="exec",
                    telemetry="none",
                ),
            },
        )
        sonic = pm.kind_mappings["sonic"]
        assert sonic.resolve_image("202305") == "docker-sonic-vs:202305"
        assert sonic.boot_delay == 60
        assert sonic.resources == {"shm_size": "4gb"}

    def test_from_yaml_dict(self):
        data = {
            "name": "containerlab",
            "addressing": {
                "source": "allocate",
                "fabric_base": "10.0.0.0/16",
                "host_base": "10.1.0.0/16",
                "fabric_prefix": 31,
                "host_prefix": 24,
            },
            "role_defaults": {
                "spine": {"nos": "sonic"},
                "leaf": {"nos": "sonic"},
                "host": {"nos": "linux"},
            },
            "kind_mappings": {
                "sonic": {
                    "image_template": "docker-sonic-vs:{nos_version}",
                    "config_method": "exec",
                    "telemetry": "none",
                }
            },
        }
        pm = PlatformMapping.model_validate(data)
        assert pm.name == "containerlab"


_MINIMAL = {
    "name": "lab-variant",
    "addressing": {"source": "adopt"},
    "kind_mappings": {"linux": {"config_method": "ssh", "telemetry": "none"}},
}


class TestRoleDefaultsRequired:
    def test_missing_role_defaults_names_the_key_and_shows_the_block(self):
        with pytest.raises(ValidationError) as exc_info:
            PlatformMapping.model_validate(_MINIMAL)
        msg = str(exc_info.value)
        assert "platform 'lab-variant' has no role_defaults: block" in msg
        assert "spine: {nos: sonic" in msg  # the shape to copy
        assert "fabricgym fabric list platforms" in msg

    def test_every_logical_role_is_required(self):
        data = {**_MINIMAL, "role_defaults": {"spine": {"nos": "linux"}, "leaf": {"nos": "linux"}}}
        with pytest.raises(ValidationError, match=r"role_defaults\.host"):
            PlatformMapping.model_validate(data)

    def test_unknown_role_is_rejected(self):
        rd = {"spine": {}, "leaf": {}, "host": {}, "rail": {"nos": "linux"}}
        with pytest.raises(ValidationError, match="rail"):
            PlatformMapping.model_validate({**_MINIMAL, "role_defaults": rd})

    def test_verbatim_config_is_rejected(self):
        rd = {
            "spine": {"config": {"mode": "verbatim", "source": "x.conf"}},
            "leaf": {},
            "host": {},
        }
        with pytest.raises(ValidationError, match="role_defaults.spine: config: is per-node"):
            PlatformMapping.model_validate({**_MINIMAL, "role_defaults": rd})

    def test_schema_marks_role_defaults_required(self):
        assert "role_defaults" in PlatformMapping.model_json_schema()["required"]
