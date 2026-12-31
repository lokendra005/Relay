# Workspace access

Run the server with a private, persistent data directory. The default directory is
`~/.relay-cutover`. To override it, set `RELAY_CUTOVER_DIR` before starting the server.
Keep the directory outside the web root and limit access to the server account.

## Claim the first workspace

1. On the host, as the server account, read the single-use setup code with
   `cat "${RELAY_CUTOVER_DIR:-$HOME/.relay-cutover}/owner-setup.txt"`.
2. Open `/signin#join`. Enter the code, your name, your email and a password of
   15 to 256 characters. Save the password in a password manager.
3. The server removes the setup file and signs you into **Personal**, the workspace
   with any existing records. Restarting the server preserves your account.

The code grants ownership of the original workspace. Keep it private. To replace
an unused setup code, stop the server, remove only the setup file and restart.
Back up `identity.db` together with the rest of the data directory. Deleting the
database reopens setup and loses existing membership and workspace mappings.

## Invite a teammate

Open the workspace menu. Create a separate workspace for each team that should
have separate data. Inviting someone into **Personal** gives them access to that
workspace's existing records.

As owner, create an invitation for the teammate's email address. Share the
single-use code over a private channel. There is no automatic email. Issuing a
new code for the same email and workspace invalidates the previous one. Each
invitation expires after 24 hours.

- First-time teammates use `/signin#join` with their invited address.
- Existing users sign in and accept the invitation from the workspace menu.
- Owners can remove a member, revoking every session in that workspace for
  that person. If removed from all workspaces, the returning member needs a new
  invitation and their original password.

## Operating limits

- Public hosting requires HTTPS. Set `RELAY_PUBLIC_HOST` to the public hostname
  and allow forwarded scheme and client IP headers only from your trusted proxy.
  Keep the app's HTTP listener on loopback. HTTPS responses set Secure cookies.
- Sessions use HttpOnly, SameSite=Strict cookies, expire after eight hours or
  30 minutes idle and rotate when switching workspaces. Requests from a stale
  tab with a mismatched `X-Workspace` header fail with HTTP 409.
- Passwords use [scrypt](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)
  with a random salt and N=131072, r=8, p=1. Budget 128 MiB per password check
  with up to two simultaneous checks per process. Sign-in and registration attempts
  are limited to eight per account in ten minutes and 60 per client IP per minute.
- Intended for a single host with SQLite. Protect backups, terminate TLS at a
  trusted proxy, and exclude request bodies and cookies from logs. This release
  has no mailbox verification, self-service password reset, MFA or SSO.

Run the isolated tests with `python -m pytest -q tests/test_identity.py`.
