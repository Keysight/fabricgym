from fabricgym._domain.fabric.bound import BoundTopology


def _empty_bound(**overrides):
    base = {
        "name": "t",
        "template": "clos",
        "params": {"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
        "platform": "physical",
        "nodes": [],
        "links": [],
    }
    base.update(overrides)
    return BoundTopology(**base)


class TestBoundCredentialsField:
    def test_default_null(self):
        b = _empty_bound()
        assert b.credentials is None

    def test_populated(self):
        b = _empty_bound(credentials="physical-lab")
        assert b.credentials == "physical-lab"

    def test_round_trip(self):
        b = _empty_bound(credentials="physical-lab")
        reborn = BoundTopology.model_validate(b.model_dump(mode="json"))
        assert reborn == b


class TestBoundContentHash:
    def test_returns_hex_digest(self):
        b = _empty_bound()
        h = b.content_hash()
        assert isinstance(h, str)
        assert len(h) == 64
        assert all(c in "0123456789abcdef" for c in h)

    def test_stable_across_round_trip(self):
        b = _empty_bound(credentials="physical-lab")
        h1 = b.content_hash()
        reborn = BoundTopology.model_validate(b.model_dump(mode="json"))
        h2 = reborn.content_hash()
        assert h1 == h2

    def test_changes_on_field_edit(self):
        a = _empty_bound(credentials="physical-lab")
        b = _empty_bound(credentials="other-lab")
        assert a.content_hash() != b.content_hash()

    def test_same_for_equivalent_objects(self):
        a = _empty_bound()
        b = _empty_bound()
        assert a.content_hash() == b.content_hash()


class TestBoundAddressingSource:
    """The site's `addressing.mode`, recorded at build (see addressing.md#sources)."""

    # content_hash() of `_empty_bound()` before the field existed: an unset
    # field must stay out of the dump, or every deployed/bound pair goes stale.
    PINNED_EMPTY_HASH = "3ffaa3d32f31105c6225a0134585ca2b61113d9af5f54d6a94d6996613ae714c"

    def test_unset_keeps_the_pre_field_hash(self):
        b = _empty_bound()
        assert b.addressing_source is None
        assert b.content_hash() == self.PINNED_EMPTY_HASH

    def test_set_changes_the_hash(self):
        assert _empty_bound(addressing_source="none").content_hash() != self.PINNED_EMPTY_HASH
        assert (
            _empty_bound(addressing_source="none").content_hash()
            != _empty_bound(addressing_source="adopt").content_hash()
        )

    def test_rejects_an_unknown_source(self):
        import pydantic
        import pytest

        with pytest.raises(pydantic.ValidationError):
            _empty_bound(addressing_source="dhcp")


class TestBoundNodeTelemetryHash:
    """`BoundNode.telemetry` None (built before declarations) keeps the old hash."""

    @staticmethod
    def _node(**kw):
        from fabricgym._domain.fabric.bound import BoundNode
        from fabricgym._domain.fabric.graph import NodeRole

        base = {
            "name": "sw1",
            "role": NodeRole.LEAF,
            "tier": 0,
            "profile": "p",
            "kind": "sonic",
            "nos_version": "1",
            "interfaces": [],
        }
        base.update(kw)
        return BoundNode(**base)

    def test_none_matches_pre_field_hash(self):
        import hashlib

        b = _empty_bound(nodes=[self._node(), self._node(name="sw2")])
        payload = b.model_dump_json(
            by_alias=True,
            exclude_none=False,
            exclude={
                "plugins": True,
                "site_dir": True,
                "ssh_host": True,
                "addressing_source": True,
                # A bound from before telemetry also predates counter_poll.
                "nodes": {0: {"telemetry", "counter_poll"}, 1: {"telemetry", "counter_poll"}},
            },
        )
        assert b.content_hash() == hashlib.sha256(payload.encode()).hexdigest()
        assert '"telemetry"' not in payload

    def test_declared_none_changes_hash(self):
        unset = _empty_bound(nodes=[self._node()])
        empty = _empty_bound(nodes=[self._node(telemetry=[])])
        listed = _empty_bound(nodes=[self._node(telemetry=["gnmi"])])
        hashes = {unset.content_hash(), empty.content_hash(), listed.content_hash()}
        assert len(hashes) == 3


class TestBoundNodeCounterPollHash:
    """`BoundNode.counter_poll` None (built before the field) keeps the old hash."""

    def test_none_hashes_as_a_node_without_the_key(self):
        import hashlib
        import json

        b = _empty_bound(nodes=[TestBoundNodeTelemetryHash._node()])
        # The payload a bound from before counter_poll hashed: its nodes had no
        # counter_poll key at all.
        dumped = json.loads(
            b.model_dump_json(
                by_alias=True,
                exclude={
                    "plugins": True,
                    "site_dir": True,
                    "ssh_host": True,
                    "addressing_source": True,
                },
            )
        )
        for node in dumped["nodes"]:
            del node["telemetry"]
            del node["counter_poll"]
        payload = b.model_dump_json(
            by_alias=True,
            exclude_none=False,
            exclude={
                "plugins": True,
                "site_dir": True,
                "ssh_host": True,
                "addressing_source": True,
                "nodes": {0: {"telemetry", "counter_poll"}},
            },
        )
        assert '"counter_poll"' not in payload
        assert json.loads(payload) == dumped
        assert b.content_hash() == hashlib.sha256(payload.encode()).hexdigest()

    def test_set_changes_hash(self):
        from fabricgym._domain.fabric.spec import CounterPollConfig

        unset = _empty_bound(nodes=[TestBoundNodeTelemetryHash._node()])
        polled = _empty_bound(
            nodes=[TestBoundNodeTelemetryHash._node(counter_poll=CounterPollConfig(port_ms=1000))]
        )
        assert unset.content_hash() != polled.content_hash()
