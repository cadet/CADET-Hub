# Decision: login through Keycloak

Status: decided, in use on the sandbox (`jupyter2.cadet-web.de`) since 2026-12-01
Context: COOP-VAMM (Inno4Vac open call), WP1 "User management and end-to-end encryption"

## Decision

CADET-Hub users log in through **Keycloak**. Keycloak is installed with the CADET-Hub Helm chart and runs next to the hub on the same cluster. JupyterHub uses it through OAuth 2.0 / OpenID Connect (`GenericOAuthenticator`). Accounts and group membership are managed in Keycloak only.

At first, Keycloak offers one way to log in: **local accounts created by invitation**, with two-factor authentication for administrators. Other ways can be added later in Keycloak without changing the hub:
- Helmholtz ID, for FZJ and academic partners;
- GitHub;
- the FZJ LDAP.

## Requirements

1. **Mixed users:** FZJ staff, academic partners, industry partners and workshop participants. Many of them have no FZJ or GitHub account.
2. **No password ownership by first login.** The previous first-use login let whoever logged in first set an account's password.
3. **Two-factor authentication**, at least for administrators.
4. **Groups:** groups determine server sizes, workshop settings and admin rights. Group leaders should be able to manage their group's members.
5. **One login for several services:** the proposal says the platform acts as an OAuth provider, so the planned GitLab for research data (WP3) should use the same accounts.
6. **Works from the DMZ:** IBT089 will move from the institute network into a DMZ in 2027, and from there the FZJ LDAP may not be reachable.
7. **Open source and self-hosted:** it must be installable by Inno4Vac partners with the same Helm chart (WP4).

## Options considered

| Option | Main advantage | Why not (as the main solution) |
|---|---|---|
| **First-use login** (previous setup) | No extra service | Accounts can be taken over before their first login; no two-factor; passwords stored in the hub (requirement 2, 3) |
| **NativeAuthenticator** (JupyterHub's own sign-up with admin approval) | Simple, part of JupyterHub | Accounts only for JupyterHub, not for GitLab (5); no group management for group leaders (4); no connection to external accounts later |
| **FZJ LDAP directly** (`LDAPAuthenticator`) | FZJ accounts, no own passwords | Only FZJ staff (1); needs IT approval; possibly not reachable from the DMZ (6) |
| **GitHub directly** (`GitHubOAuthenticator`) | No own passwords; teams as groups | Requires a GitHub account (1); groups tied to GitHub organizations |
| **Helmholtz ID directly** | FZJ and academic accounts (eduGAIN), works from the DMZ | Industry partners and workshop participants often have no account there (1); service registration takes time; groups are managed outside our control |
| **Other self-hosted identity providers** (authentik, ZITADEL, Authelia, Dex) | Lighter or more modern | Dex and Authelia do not manage accounts themselves; authentik and ZITADEL are capable but have a smaller user base in research infrastructures |
| **Keycloak** | Meets all requirements (see below) | Costs: see below |

## Why Keycloak

- **Accounts for everybody (1):** local accounts by invitation for those without an institutional account. Helmholtz ID, GitHub or LDAP can be added in Keycloak later. The hub keeps talking to Keycloak only, so its configuration does not change.
- **Security (2, 3):**
  - two-factor authentication (OTP);
  - brute-force protection and password policies;
  - no self-registration;
  - passwords are no longer stored in the hub.
- **Groups (4):** Keycloak groups become JupyterHub groups at every login. Keycloak can delegate managing a group's members to its leader (fine-grained admin permissions).
- **One login (5):** Keycloak is a standard OpenID Connect provider. GitLab and other services can use the same accounts.
- **DMZ (6):** it runs on our own cluster and needs no connection into the institute network.
- **Open source, widely used (7):** Apache 2.0 licence, a Cloud Native Computing Foundation project, and common in research and university infrastructures. It is packaged in the chart, so partners install it with the hub.
- **Documented by JupyterHub:** the official Zero to JupyterHub documentation shows Keycloak as its example of a self-hosted identity provider for `GenericOAuthenticator`, with the same settings we use (`preferred_username` as the username, Keycloak's OpenID Connect URLs): [Authentication and Authorization, section "KeyCloak"](https://z2jh.jupyter.org/en/stable/administrator/authentication.html).

## Costs and consequences

- **One more service to run:** Keycloak plus a PostgreSQL database. This means updates and backups (nightly `pg_dump`, see the chart README). It needs about 1–2 GB of memory and two CPUs while starting.
- **Two admin interfaces:** accounts and groups in Keycloak, servers in the hub's admin panel. Hub admins therefore get a restricted role without user management (`cadet-hub-admin`), so that accounts cannot be created in the wrong place.
- **Usernames are fixed:** the Keycloak username is the JupyterHub username and decides which home folder a user gets. Renaming needs a procedure (hub first, then Keycloak).
- **E-mail:** invitations and password reset by e-mail need an SMTP server; until then, administrators set temporary passwords.

## When to revisit

- When FZJ or Helmholtz offer a central identity service that covers external and industry users, including group management. Keycloak could then forward to it, or be replaced; the hub only needs new OpenID Connect URLs.
- When operating Keycloak turns out to be too much effort for the team.
