# Security Policy

## Supported Versions

Security updates are provided for the latest released version of MangaVibe.

| Version | Supported |
|---|---|
| Latest release | :white_check_mark: |
| Older releases | :x: |
| Development builds | Best effort |

Users are strongly encouraged to keep their installations up to date.

## Reporting a Vulnerability

If you discover a security vulnerability in MangaVibe, please report it responsibly.

**Do not disclose security vulnerabilities through public GitHub issues, discussions, or pull requests.**

Instead, use one of the following methods:

- **GitHub Security Advisories:** [Report a vulnerability privately](https://github.com/ivokolarov0/manga-vibe/security/advisories/new).
- **Alternative:** Contact the repository owner privately through GitHub.

When reporting a vulnerability, please include:

- A clear description of the vulnerability.
- The affected version or commit.
- Steps to reproduce the issue.
- The potential security impact.
- Any proof of concept or relevant screenshots, if available.
- Suggested mitigations or fixes, if known.

Please avoid including real user data, passwords, authentication tokens, or other sensitive information in your report.

## What to Expect

After receiving a vulnerability report:

1. The report will be reviewed and its validity assessed.
2. Additional information may be requested to reproduce the issue.
3. The severity and potential impact will be evaluated.
4. A fix or mitigation will be developed where appropriate.
5. A security advisory or release announcement may be published once the issue is resolved.

Please allow reasonable time for investigation and remediation before making vulnerabilities public.

There is currently no guaranteed response or remediation SLA.

## Scope

The following areas are considered within the security scope:

- Authentication and account management.
- Authorization and access control.
- API endpoints and server-side functionality.
- Database access and data integrity.
- File access, uploads, and manga library management.
- Docker deployment and configuration.
- Plugin loading, execution, and permissions.
- Automatic update mechanisms.
- Cross-site scripting (XSS), injection, and other application vulnerabilities.
- Exposure of sensitive information, credentials, or user data.

### Out of Scope

The following are generally outside the scope:

- Vulnerabilities in third-party services unrelated to MangaVibe.
- Issues requiring physical access to the host machine.
- Social engineering attacks.
- Denial-of-service attacks against public infrastructure.
- Vulnerabilities in outdated versions that have already been fixed in the latest release.
- Issues caused exclusively by insecure user or server configuration.

## Deployment Security Recommendations

MangaVibe is a self-hosted application and should be deployed with appropriate security precautions.

Users should:

- **Keep it private:** Do not expose MangaVibe directly to the public internet. Use a VPN for remote access.
- **Enable authentication:** Enable the Accounts plugin when multiple users need individual access.
- **Protect manga files:** Consider mounting manga directories as read-only if file modifications are not required.
- **Review plugins:** Only install plugins from sources you trust. Plugins can execute code and should be treated as trusted software.
- **Secure backups:** Keep regular backups of application data, configuration, and manga libraries.
- **Protect credentials:** Never commit passwords, API keys, access tokens, or other secrets to the repository.
- **Keep software updated:** Install the latest available releases and security fixes.
- **Secure the host:** Restrict access to the Docker host, desktop machine, and application data directories.

## Responsible Disclosure

Please give the project maintainer a reasonable opportunity to investigate and address a reported vulnerability before publicly disclosing it.

Good-faith security research is appreciated. Researchers should avoid accessing, modifying, deleting, or exposing data belonging to other users.

We appreciate everyone who helps make MangaVibe safer.

---

**Last updated:** December 2026
