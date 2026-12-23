# Security policy

## Reporting a vulnerability

Please do not report a vulnerability in a public issue, pull request or
discussion.

Report it privately through GitHub:
[Report a vulnerability](https://github.com/keysight/fabricgym/security/advisories/new)
(the repository's **Security** tab, then **Report a vulnerability**). Only
the maintainers can see the report.

If you cannot use GitHub, e-mail
[productsecurity@keysight.com](mailto:productsecurity@keysight.com),
Keysight's product security team, who pass it to the maintainers.

Please include what is affected (version from `fabricgym --version`,
command, configuration), how to reproduce it, and what an attacker could
do with it. Remove real credentials, hostnames and addresses from anything
you send.

We will acknowledge your report and, once we understand the problem,
work out with you when to make it public.

## Supported versions

| Version | Supported |
|---|---|
| Latest 1.x release | Yes |
| Older releases | No; upgrade to the latest release |

Fixes are released as a new version; there are no backports.

## What FabricGym does that matters for security

FabricGym is a lab tool that drives real infrastructure, with the
privileges that needs. Run it only on machines and networks you control,
and treat its inputs as you would a deployment script.

- **Privileged containers and sudo.** Deploying a containerlab fabric runs
  containers with `--privileged`, host networking and the host PID
  namespace, and mounts the Docker socket. Some workloads and impairments
  run commands under `sudo` on the hosts they use. Anyone who can supply a
  fabric file or a run plan to FabricGym can run code with those
  privileges.
- **SSH to switches and hosts.** Physical deploys and workloads open SSH
  sessions to network devices and servers, using credentials from your
  installation.
- **Credential files.** Credentials are read in plain text from YAML files
  under `fabric/credentials/` in the workspace. This repository's
  `.gitignore` keeps them out of git; keep them readable only by you in
  your own workspace too. The credentials schema
  marks secret fields so that viewers can mask them; nothing encrypts
  them. Logs and reports you share can contain hostnames and addresses.
- **Device configuration changes.** Deploying to a physical fabric
  changes the configuration of network devices, and impairments
  deliberately degrade links and hardware. Point it only at equipment set
  aside for testing.
- **Telemetry stack.** The Prometheus, exporter and gNMI services it starts
  are meant for a lab network; they are not hardened for exposure to an
  untrusted one.

In scope: a way for input FabricGym is meant to accept (a fabric file, a
run plan, a plugin's declared data, a run directory being read back) to do
more than it should, credential exposure in output FabricGym writes, and
anything that reaches beyond the lab FabricGym was pointed at.

Out of scope: the consequences of running FabricGym, as documented, against
equipment or with credentials you did not mean to use, and vulnerabilities
in third-party plugins (report those to the plugin's authors).
