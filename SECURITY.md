# Security Policy

## Supported version

Security fixes are applied to the latest release and the default branch.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting feature for this repository. Do not open a public issue containing tokens, cookies, account data, Profile contents, local IP addresses, or a working exploit.

Include the affected version, impact, reproduction steps, and the smallest safe diagnostic log. Remove all personal and account information before attaching files.

## Deployment guidance

- Keep port `8000` on a trusted LAN or localhost. Do not expose it directly to the public internet.
- Do not share `data/auth.json`, databases, browser Profiles, logs, Android keystores, or signing passwords.
- Install release files only from this repository's GitHub Releases page and verify `SHA256SUMS.txt`.
- Run the project with a normal Windows user account rather than an administrator account whenever possible.
