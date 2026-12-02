---
type: security
title: Authentication and Sessions
description: How users register, sign in and sign out of Ledgerly. Covers atomic sign-up with default category seeding, handling of duplicate-email races, identical login failures with equalised timing, password hashing and strength rules, the Flask-Login setup, safe post-login redirects, POST-only logout, cookie flags and CSRF.
tags: [authentication, login, sessions, passwords, flask-login, csrf, security]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-02T12:10:24.700Z
sources:
  - id: openwiki-source-43269fda1e342a7205992d6a
    resource: repo://app/auth/__init__.py
  - id: openwiki-source-7c7b77bc276603761ef249b9
    resource: repo://app/auth/forms.py
  - id: openwiki-source-8686f7972c51dfa0f92ffe1c
    resource: repo://app/auth/routes.py
  - id: openwiki-source-b15397e6e58a02c3284e813c
    resource: repo://app/models/user.py
  - id: openwiki-source-c6c1cfb2f1aed07d865ed6c9
    resource: repo://app/services/auth_service.py
  - id: openwiki-source-bbbb757758dc109f3a4477fc
    resource: repo://config.py
  - id: openwiki-source-e88d71bc921e1d285f34c823
    resource: repo://tests/test_access_control.py
  - id: openwiki-source-38ecedb631614a845441bec9
    resource: repo://tests/test_auth.py
  - id: openwiki-source-d3c9c57e1b60bfc378d0ee28
    resource: repo://tests/test_models.py
generated: { by: "claude-code", at: "2026-12-02T12:10:24.700Z" }
---

# Authentication and Sessions

Authentication uses **Flask-Login** for sessions, **Flask-WTF** for forms and CSRF, and **Werkzeug** password hashing. The code lives in:

- `app/auth/` (blueprint, routes, forms, the `is_safe_redirect` helper)
- `app/services/auth_service.py`
- `app/models/user.py`

What a signed-in user is allowed to see is covered in [Access Control, Data Isolation and Hardening](access-control-and-hardening.md).

## Routes

The `auth` blueprint is mounted at `/auth` and is **not** a `protected_blueprint`:

| Route | Method | Notes |
|---|---|---|
| `/auth/register` | GET/POST | Signed-in users are redirected to the dashboard |
| `/auth/login` | GET/POST | Signed-in users are redirected to the dashboard; honours a safe `?next=` |
| `/auth/logout` | **POST only**, `@login_required` | CSRF-protected form in the top bar; a GET returns 405 |

`/` redirects to `/dashboard` for signed-in users and to `/auth/login` otherwise.

## Registration

`RegistrationForm` rules:

- **display name**: stripped, 2–80 characters;
- **email**: stripped and lower-cased, syntax-checked with `email-validator` (`check_deliverability=False`, so no DNS lookup), at most 255 characters;
- **password**: 8–128 characters, with at least one letter and one digit. The 128-character cap stops very long inputs from being used to burn CPU in scrypt;
- **confirm password**: must equal the password.

`validate_email` rejects an address that already exists, so the user sees the error next to the field.

`auth_service.register_user(email, display_name, password)` then:

1. checks `email_exists` again;
2. creates the `User`. `@validates("email")` strips and lowercases the email, and `set_password` hashes the password;
3. `flush()`es to get `user.id`, and calls **`seed_default_categories(user.id)` in the same transaction** (see [Transactions and Categories](../domain/transactions-and-categories.md));
4. commits. If the commit raises `IntegrityError`, it rolls back and raises `EmailAlreadyRegistered`. Two simultaneous sign-ups can both pass the existence check, so the database's unique index on `users.email` is the real guarantee, and the loser gets the same friendly error.

Sign-up is all-or-nothing: either the user and all their default categories exist, or nothing does. After a successful sign-up the user is sent to `/auth/login` with a success flash. Registering does not sign the user in automatically.

## Login

`LoginForm` lower-cases the email and caps the password at 128 characters. `auth_service.authenticate(email, password)` works like this:

- It looks up the user by normalised email, so login is case-insensitive.
- **Unknown email:** it still runs `check_password_hash` against a module-level `_DUMMY_HASH` and then returns `None`. The time spent matches a wrong-password attempt, so response timing doesn't reveal which emails are registered.
- **Known email:** it returns the user if `check_password` passes, otherwise `None`.

The route shows **one generic message** for every failure, "Invalid email or password.", and the password is never echoed back into the form. On success it calls `login_user(user)`. There is no "remember me" option, so sessions end with the browser session. It then redirects to `request.args["next"]` **only if `is_safe_redirect(next)`** accepts it, and to the dashboard otherwise.

`is_safe_redirect(target)` accepts only same-site relative paths. The target must start with `/`, must not start with `//`, must not contain `\`, and must parse with no scheme or host. That blocks `https://evil.com`, `//evil.com` and `/\evil.com`, which some browsers normalise to `//`.

## Password hashing

`User.set_password` calls `generate_password_hash(password, method=current_app.config["PASSWORD_HASH_METHOD"])`:

- **`scrypt`** (salted per password, memory-hard) in the base, development and production configs. Stored hashes start with `scrypt:`;
- `pbkdf2:sha256:1000` in **testing only**, so the suite runs quickly. It must never be used for real data.

The same password gets a different hash for each user because of the salt. `check_password` uses `check_password_hash`, which reads the method from the stored hash, so hashes made with any method still verify. `User.__repr__` shows only the id and email, never the hash.

## Session management (Flask-Login)

Configured in `app/auth/__init__.py`:

- `login_view = "auth.login"`. Anonymous requests to protected pages redirect there with `?next=<path>` and the flash "Please sign in to continue." (category `warning`).
- `session_protection = "strong"`. Flask-Login checks an identifier derived from the client (IP address and user agent), and a mismatch logs the user out rather than reusing the session.
- `user_loader` loads `User` by `int(user_id)` and returns `None` for malformed ids, so a garbage session value means "not logged in" rather than an error.

Sessions are Flask's signed cookies, keyed by `SECRET_KEY`. A tampered cookie fails verification, and the request is treated as anonymous.

## Cookies and CSRF

| Setting | Value |
|---|---|
| `SESSION_COOKIE_HTTPONLY`, `REMEMBER_COOKIE_HTTPONLY` | `True` |
| `SESSION_COOKIE_SAMESITE`, `REMEMBER_COOKIE_SAMESITE` | `Lax` |
| `SESSION_COOKIE_SECURE`, `REMEMBER_COOKIE_SECURE` | `False` in development (plain http://localhost), **`True` in production** (HTTPS required) |
| `WTF_CSRF_ENABLED` | `True` (off in the testing config; tests turn it on with the `csrf_client` fixture) |

Register, login and logout all require a valid CSRF token. Logout is a POST so that a stray link or `<img>` can't sign someone out. Authenticated responses also carry `Cache-Control: no-store`, so financial pages aren't served from cache after logout (see [Access Control, Data Isolation and Hardening](access-control-and-hardening.md)).

Config classes and environment variables are described in [Setup, Configuration and Database Operations](../operations/setup-and-configuration.md).

## Not yet implemented

- No login rate limiting or account lockout (planned for phase 6).
- No password reset, email verification or account deletion.

## Tests

- `tests/test_auth.py`:
  - the register page renders, and registration hashes the password and normalises the email;
  - duplicate emails are rejected case-insensitively, and validation messages are correct;
  - HTML in the display name is escaped;
  - successful login, case-insensitive email, and the same message for a wrong password and an unknown email;
  - safe and unsafe `next` handling, plus a parametrised `is_safe_redirect` table;
  - the password is not echoed back after a failed login;
  - logout ends the session and rejects GET;
  - CSRF is enforced on login, register and logout;
  - two users get independent sessions.
- `tests/test_access_control.py`: anonymous redirects, bouncing signed-in users away from the auth pages, cookie flags, the forged-cookie case and `no-store`.
- `tests/test_models.py`: hashing format, per-user salt, email normalisation, the duplicate-email constraint and the safe `repr`.
