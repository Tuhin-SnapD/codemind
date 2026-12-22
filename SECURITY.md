# Security policy

## Supported versions

CodeMind is developed on the `main` branch. Security fixes land on `main` and ship in the next published build. Older commits are not maintained; if you need a fix on a specific commit, say so in your report.

## Reporting a vulnerability

Please do not open a public issue for a security problem.

Report it privately through GitHub Security Advisories:

https://github.com/Tuhin-SnapD/codemind/security/advisories/new

A useful report includes the affected version or commit, what an attacker gains, and the smallest reproduction you have.

## What to expect

- Acknowledgement of the report within 7 days.
- An initial assessment (severity, affected versions) within 14 days.
- A fix or a documented mitigation, and credit in the advisory if you would like it.

## Scope

In scope: the API and worker in this repository, the GitHub App integration and webhook signature verification, the ingestion pipeline, and the container images built from this repository.

Out of scope: findings that require a compromised host or stolen credentials, vulnerabilities in third-party services and dependencies (report those upstream), and scanner output without a demonstrated impact.
