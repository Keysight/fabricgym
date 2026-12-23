# Network Operating Systems Seam

A NOS plugin teaches FabricGym a switch operating system: the node kinds it
serves, the driver that deploys to and reads from its switches, the
platform kind mappings and default profiles it contributes, and its gNMI
telemetry. Core holds no list of NOS kinds of its own; SONiC and NX-OS
register through this group from core's own wheel, built as an outside
plugin would be.

## Writing One {#writing}

The definition's fields, the driver interface, how duplicate claims are
refused, the files a NOS ships and how to test it without a switch are in
[Writing a NOS Plugin](../contributing/nos-adapters.md).
