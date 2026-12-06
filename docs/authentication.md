# Authentication and users

InfraChat is multi-user. Accounts live in an **LDAP directory**: the `docker-compose.yml` starts a light LDAP server ([lldap](https://github.com/lldap/lldap)) next to InfraChat, and you can point InfraChat to your own LDAP server instead.

There are **no internal permissions**: if you can sign in, you can do everything (use the tools, change the configuration, manage users, read the audit trail). What is private is your **chat history**: every user only sees their own chats.

![The sign-in page](assets/screenshots/login.png)

## First start

1. Put three secrets in `.env` (generate them with `openssl rand -hex 24`). Docker Compose refuses to start without them:

   ```ini
   INFRACHAT_LDAP_BIND_PASSWORD=...   # password of the directory admin (InfraChat's service account)
   LLDAP_JWT_SECRET=...
   LLDAP_KEY_SEED=...
   ```

2. `docker compose up -d`, then open InfraChat. You see the sign-in page.
3. Choose **Create account** and register. You are signed in at once. Everyone who reaches the page can do the same while **self-registration** is open: close it from *Configuration > Authentication* when the people you expect have an account.

![Creating an account](assets/screenshots/register.png)

> **Upgrading?** The chats you saved before authentication existed are given to **the first person who signs in or registers**.

## Using it

- **Sign in / sign out**: the sidebar shows who you are; the power button signs you out. A session stays open while you use it and expires after **12 hours of inactivity** by default; change it in *Configuration > Authentication* (*Session length*, in minutes, `INFRACHAT_SESSION_MINUTES`, 1 to 129600; `INFRACHAT_SESSION_HOURS` from older versions is still honoured). The change applies to existing sessions as they are used.
- **Profile**: click your name to change your full name and email, and your **password** (current password required; your other sessions are signed out).
- **Users**: the *Users* page lists every account with an online/offline indicator, and lets you add a user, edit name and email, reset someone's password (their sessions are signed out) and delete an account. You cannot delete yourself, and the **service account** (the directory admin used by InfraChat) is protected.

![The users page](assets/screenshots/users.png)

Usernames are 2 to 32 characters (letters, digits, `.`, `-`, `_`), stored in lower case. Passwords need at least 8 characters.

## Settings

*Configuration > Authentication* holds the directory settings. They are **tested against the directory before they are saved** and rolled back if the test fails, so a typo cannot lock everybody out.

![Authentication settings](assets/screenshots/config-auth.png)

| Setting | Variable | Default |
| --- | --- | --- |
| Require sign-in | `INFRACHAT_AUTH` (`off` disables it) | on when an LDAP URL is set |
| LDAP URL | `INFRACHAT_LDAP_URL` | `ldap://lldap:3890` in the compose file |
| Base DN | `INFRACHAT_LDAP_BASE_DN` | `dc=infrachat,dc=local` |
| Users DN | `INFRACHAT_LDAP_USERS_DN` | `ou=people,<base DN>` |
| Service account | `INFRACHAT_LDAP_BIND_DN`, `INFRACHAT_LDAP_BIND_PASSWORD` | `uid=admin,<users DN>` |
| Directory type | `INFRACHAT_LDAP_FLAVOR` | `lldap` (or `generic`) |
| lldap web URL | `INFRACHAT_LLDAP_URL` | `http://lldap:17170` |
| Self-registration | `INFRACHAT_ALLOW_REGISTRATION` | `1` |
| Session length (minutes of inactivity) | `INFRACHAT_SESSION_MINUTES` | `720` (12 h) |

## Using your own LDAP server

Set the URL (`ldap://` or `ldaps://`), base DN, users DN, and a service account that can search the users, **create** them and **change passwords** (needed for registration, the Users page and password changes). Choose *generic LDAP* as directory type. Users are `inetOrgPerson` entries with `uid`, `cn`, `sn`, `givenName`, `mail`. If you do not want InfraChat to create accounts, close self-registration and do not use *Add a user*.

With the bundled lldap, editing and deleting users goes through its web API (`INFRACHAT_LLDAP_URL`), because lldap does not support those operations over LDAP.

## What protects the sign-in

- The session cookie is `HttpOnly` and `SameSite=Lax`, and `Secure` when you use HTTPS (or `INFRACHAT_COOKIE_SECURE=1`). Only a hash of the session token is stored.
- Five failed attempts for the same user and address lock that address out for five minutes. Failed and blocked attempts are in the [audit trail](audit.md).
- An empty password is never accepted (LDAP would treat it as an anonymous bind).
- Usernames and filters are validated and escaped before reaching LDAP.
- Registration is limited to ten accounts per hour per address.
- Behind a reverse proxy, set `INFRACHAT_TRUST_PROXY=1` so the audit trail records the real client address and the cookie gets the `Secure` flag; do that only if the proxy sets `X-Forwarded-For` and `X-Forwarded-Proto` itself.

## The lldap web UI

The bundled lldap has its own administration page (groups, attributes, password reset). The compose file publishes it on **port 17171** of the host, on `127.0.0.1` only: open <http://localhost:17171> and sign in as `admin` with `INFRACHAT_LDAP_BIND_PASSWORD`. Change the port with `LLDAP_UI_PORT` (17170 is avoided on purpose: other lldap instances often use it) and allow other machines with `LLDAP_UI_BIND=0.0.0.0`. You do not need it for day-to-day use: InfraChat's *Users* page covers the common tasks.

## If you are locked out

Set `INFRACHAT_AUTH=off` in `.env` and restart InfraChat (`docker compose up -d`). **Anyone who can reach the page then has full access**, so fix the directory and remove the line right away. The sign-in settings can also be edited directly in `.env`.

The service account password lives in two places that must match: `INFRACHAT_LDAP_BIND_PASSWORD` in `.env` and the lldap admin password (lldap only reads `LLDAP_LDAP_USER_PASS` the first time it creates its database; change it later from the lldap web UI).
