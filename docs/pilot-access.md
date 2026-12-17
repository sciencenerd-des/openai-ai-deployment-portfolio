# Private BharatDoc pilot

The hosted public demo stays in mock mode. Keep `USE_MOCK=1` and leave the
OpenAI key unset there. The optional gate is for a **separate HTTPS, single
instance/single worker** workbench. It is not a production identity, workspace,
billing or customer document storage system.

## Set up a synthetic-data pilot

1. On an operator-controlled terminal with the existing dev dependencies
   installed, run `python -m app.pilot_access USERNAME` once per invite.
   Choose distinct, random passwords (at least 16 characters). The command
   prompts without echo and returns a JSON object containing a salted scrypt hash.
   Provide credentials only through a private, secure channel. Don't commit
   them or use them on the public demo.
2. Combine the returned objects as one map (one name per key) in the **secret
   environment variable** `BDI_PILOT_USERS_JSON`. For example, the shape is
   `{"reviewer":"<generated salt>:<generated hash>"}`; the literal placeholder
   will not start the app.
3. Set `BDI_PILOT_AUTH=1` and set `BDI_PILOT_ORIGIN` to the exact HTTPS origin
   shown in browsers, without a trailing slash (for example
   `https://pilot.example.com`). Keep `USE_MOCK=1`. Misconfigured opted-in
   instances refuse to start. TLS must terminate at the hosting service or a
   trusted reverse proxy, with no alternate public route to the backend.
4. Verify anonymously that `/` redirects to `/signin`, `/api/analyze` and
   `/api/reconcile/sample` require sign-in, and `/privacy` and `/api/health`
   are public. Sign in using a test account, run a synthetic sample, and sign
   out. Confirm the previously protected API returns 401 again. The sign-in
   cookie is Secure and is not intended for plaintext HTTP.
5. Keep request limits enabled. Behind a shared trusted proxy, only configure
   client-IP handling after checking the platform's forwarding behavior;
   otherwise invitees may share a rate-limit bucket.

Sign-in uses server-side opaque sessions, a host-only Secure/HttpOnly cookie,
same-origin checks for writes and login throttling. Sessions can expire
earlier if the free host sleeps or restarts; they do not persist across workers
or servers. Remove or replace a user's hash and restart the pilot to revoke
access, which also signs out other users. Do not add workers or scale the
instance without a shared identity/session and rate-limit service.

## Gate before any real client data

- Confirm the pilot operator's actual identity/contact, data rights and approved
  processing scope, host and model retention settings, support and incident
  process, and a data handling agreement where required. Update the notice to
  match the actual deployment; `/privacy` is a factual prototype notice, not a
  legal readiness claim. Do not collect data until these are reviewed.
- Audit access and host logs; do not enable verbose request/response logging.
  The extraction code disables Agents SDK tracing and uses Responses
  `store=False`; it does not guarantee zero provider retention. See the
  [OpenAI data controls](https://developers.openai.com/api/docs/guides/your-data).
- If proceeding after review, enable live mode only on the private instance,
  use its own project key and budget controls, and verify access and retention
  again before opening the pilot to clients. Never re-use the public demo URL.
- For a multi-customer product, add managed identity/MFA, tenant isolation,
  account lifecycle and durable audit events, and separately design any report
  history or retention workflow. Do not use this test workspace as a formal filing or audit-log system.

## Optional private audit history

Off unless `BDI_HISTORY_DB` is set. A workspace starts only with pilot sign-in
enabled and a **single Linux worker**. Use an operator-owned private durable
volume if an approved pilot needs persistence across restarts. Do not enable it
on the public demo, or on a shared mount. No free persistent volume is assumed
and no hosted storage is configured by this change.

- Create an absolute, non-symlink directory owned by the application process
  with mode `0700`; put `audit.sqlite3` inside it and set `BDI_HISTORY_DB` to
  that absolute path. The app creates a new database as `0600` and refuses a
  shared directory, symlink, hard link or incorrectly owned/permitted file.
- Set `BDI_HISTORY_RETENTION_DAYS` to 1 through 30 (default 7). A signed-in
  reviewer explicitly saves a summary, then can list their own summaries and
  delete any of them. The server accepts only typed amounts, currency,
  document/source modes and allowlisted finding codes and severities. It does
  not accept uploads, arbitrary text, party identifiers, invoice numbers or
  line-item data. A saved summary is not signed proof that an audit occurred.
- Expired summaries are hidden immediately, purged on start and then every
  minute while running. SQLite secure deletion is enabled; this does not purge
  underlying filesystem snapshots, provider backups or operator-managed copies.
  Verify the host's backup and access controls before using any client data.
- Workspaces are keyed to the **provisioned credential generation**, not just
  the username. Reissuing a password creates an empty workspace and prevents
  access to old records; the old summaries expire on schedule. Delete summaries
  before offboarding where needed. This is not shared firm storage, teammate
  access, managed encryption, or durable identity. Use an encrypted volume and
  separate approved tenant storage before moving beyond a restricted pilot.
