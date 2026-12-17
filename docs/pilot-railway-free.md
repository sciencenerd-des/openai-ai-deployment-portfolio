# Private pilot on Railway Free (synthetic only)

A separate operator-controlled **Railway Free** Docker service is a candidate
for the single-worker pilot. This is not the public Render demo and does not
enable a model or payments. It uses Railway HTTPS at the edge, BharatDoc's
invite-only sign-in, and the existing private SQLite history directory.

A Railway-generated domain is **publicly reachable at the network level**:
visitors can reach the sign-in screen, privacy notice, and health endpoint, but
must be individually invited to use protected features. This is not network
isolation. If policy requires the hostname itself to be unreachable to the
internet, use an approved owner-managed Linux host, persistent disk, and
private VPN or restricted HTTPS through SSH forwarding. Do not create a
Railway public domain in that case.

[Railway Free](https://docs.railway.com/pricing/free-plan) documents $0
subscription, no card, one 0.5 GB volume, and a monthly resource credit. It
sleeps and may stop at quota, so do not promise availability. The documentation
treats trial-volume retention differently: confirm this is the **Free plan**,
not an expiring Trial volume, before relying on persistence. Keep no card,
paid plan, or Railway Agent usage; if a required feature prompts for an
upgrade, stop. [Render Free](https://render.com/docs/free) cannot attach a
persistent disk. A database URL from an external provider does not replace
the app's SQLite file without a storage adapter.

## Operator handoff

1. Sign in to the owner's Railway account, confirm a Free workspace and
   available volume quota. Create a separate service with **no public domain**,
   no preview environments, and one replica. Authorize only this repository.
   Use the standard root Dockerfile from a reviewed commit containing the
   sign-in, history, and Excel export changes. Disable
   [GitHub autodeploys](https://docs.railway.com/deployments/github-autodeploys)
   and deploy only reviewed passing commits manually. Do not import or change
   the public Render service.
2. Add the service's only [persistent volume](https://docs.railway.com/volumes/reference)
   at exactly `/data`. Stage the following variables at the **service** level
   (not workspace-wide). Keep this data set and the credentials separate
   from any other service or environment.

   | Variable | Value |
   | --- | --- |
   | `PORT` | `8000` |
   | `USE_MOCK` | `1` |
   | `BDI_PILOT_AUTH` | `1` |
   | `BDI_HISTORY_DB` | `/data/private/audit.sqlite3` |
   | `BDI_HISTORY_RETENTION_DAYS` | `7` |
   | `BDI_PILOT_USERS_JSON` | Sealed secret, populated with individually generated hashes; see [pilot access](pilot-access.md) |
   | `BDI_PILOT_ORIGIN` | Exact assigned HTTPS origin, no trailing slash |
   | `OPENAI_API_KEY` / `BDI_QA_OPENAI_API_KEY` | Unset |

3. Use a Docker [start command override](https://docs.railway.com/deployments/start-command)
   to guard against accidentally starting without sign-in, mock mode, or a
   real mount. This only applies to the pilot container:

   ```sh
   /bin/sh -ec '
     [ "${USE_MOCK:-}" = 1 ]
     [ "${BDI_PILOT_AUTH:-}" = 1 ]
     [ -n "${BDI_PILOT_USERS_JSON:-}" ]
     [ "${BDI_PILOT_ORIGIN#https://}" != "$BDI_PILOT_ORIGIN" ]
     [ "${BDI_HISTORY_DB:-}" = /data/private/audit.sqlite3 ]
     [ -z "${OPENAI_API_KEY:-}${BDI_QA_OPENAI_API_KEY:-}" ]
     cut -d" " -f5 /proc/self/mountinfo | grep -qx /data
     umask 077
     if [ ! -e /data/private ]; then mkdir -m 0700 /data/private; fi
     exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
   '
   ```

   The startup guard requires the actual kernel mount rather than merely
   an environment variable. The app independently validates DB ownership and
   permissions (private directory 0700, database 0600). Do not bypass those
   checks to make a deploy work. If the volume cannot be checked or opened
   under the service UID, leave the endpoint offline.
4. With those guards staged, generate the service's
   [Railway HTTPS domain](https://docs.railway.com/networking/domains/working-with-domains)
   with target port 8000; set the exact origin and apply the configuration.
   Before distributing the URL, verify its real certificate, that HTTP
   cannot serve protected data, and that there are no other public
   domains/origins or unauthenticated tunnel routes.

## Accept the deployment only after these checks

- With no cookie, `/` redirects to sign-in and `/api/history`,
  `/api/analyze` and `/api/reconcile/sample` reject access. Assert
  `/api/health` reports mock. Do not allow caller-supplied alternate origins.
- While signed out, both Excel export endpoints must reject requests. After
  sign-in, download the synthetic invoice and GSTR-2B sample workbooks and
  open both before sharing the pilot. Verify that neither download saves a
  history record.
- Sign in with two synthetic identities; verify the Secure/HttpOnly session
  cookie and save exactly one synthetic audit summary under the first. The
  second sees an empty history and cannot delete the first user's record.
- Restart or redeploy the service with the **same mounted volume and same
  sealed credential hashes**. Old sessions should expire; re-authenticate
  as the first user and verify the same record persists. Delete it, restart
  once more, and verify it stays deleted.
- Confirm free plan and quota behavior after the first restart. If this
  environment cannot pass the checks, disconnect/remove public ingress and
  leave it synthetic only. Do not upgrade or turn on model calls.
- After reviewing provider region, logs, backups, retention and approval,
  make a separate decision about real data. In-app expiry/deletion does
  not control host backups. Free compute/network timeouts and credential
  regeneration are expected; this is not firm-wide identity or formal
  audit-log storage. No client invoices, payment, or live OCR in this setup.
