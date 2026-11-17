[Русский](SECURITY.md) | **English**

# ASTRA security policy

## Supported versions

Security fixes are released for the latest minor version.

| Version | Supported |
|---|---|
| 2.1.x | yes |
| 2.0.x | critical fixes only, until 2.2 is released |
| < 2.0 | no |

## Reporting a vulnerability

**Do not open a public issue** describing a vulnerability.

1. Send a private report through GitHub: the **Security → Report a
   vulnerability** tab of this repository (Private vulnerability reporting).
2. Include:
   - the version (`/api/health/` or the release tag) and how it is deployed;
   - steps to reproduce and the expected result;
   - which data or permissions are affected (your own farm, another farm,
     the whole server);
   - logs and requests **without** passwords, tokens or personal data.

Response times: acknowledgement within 3 business days, assessment and plan
within 10 business days. The fix ships as a separate `2.1.N` release noted in
[CHANGELOG.md](CHANGELOG.md); the reporter is credited unless they ask
otherwise. Reports in Russian or English are equally welcome.

## Scope

- the application (`apps/`, `config/`, templates, static files) and the Docker
  images from this repository;
- the default configuration (`docker-compose.yml`, `nginx/`, `.env.example`);
- the camera agent and the MQTT broker as configured in the repository.

Out of scope: vulnerabilities in third-party images and libraries that cannot
be exploited through ASTRA (Trivy and pip-audit track them in CI; accepted findings are
listed in `.trivyignore`), deployments with a modified security
configuration, and access by someone who already controls the Docker host.

## Threat model and protections

See [docs/en/SECURITY.md](docs/en/SECURITY.md): assets, trust boundaries,
STRIDE by component, residual risks and operating recommendations. Key and
secret handling is described in [docs/en/RUNBOOK.md](docs/en/RUNBOOK.md#10-keys-and-secrets).
