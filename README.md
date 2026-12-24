# Hookfly

Hookfly receives GitLab, GitHub, and Harbor webhooks, records their routing history in SQLite, and asks Dokploy to deploy configured Compose resources. The Go backend exposes separate public and management listeners; the React 19 UI talks to the management API through a same-origin Nginx proxy.

## Configure Hookfly

`configs/hookfly.yaml` is an executable starter with no runtime resources. It is valid when `conf.d` is absent or empty. `configs/routing.example/` is the complete fake reference: GitLab, GitHub, and Harbor sources, a Dokploy Compose target, an HTTP management target, a raw webhook forwarding target, and three deploy routes.

The global file is always `hookfly.yaml`. Resource documents live only in direct, regular `conf.d/*.yaml` files. They merge as one configuration set: filenames have no precedence or ordering semantics. A candidate is rejected for duplicate IDs, unknown fields or kinds, invalid references, and equal-priority overlapping routes. The complete example uses distinct explicit route priorities.

Use protected environment injection for the mandatory nonempty credentials: `GITLAB_TOKEN`, `GITHUB_WEBHOOK_SECRET`, `HARBOR_AUTHORIZATION`, `DOKPLOY_API_KEY`, and `APPLICATION_ADMIN_TOKEN`. Keep values out of Git, URLs, command lines, and webhook payloads. The checked-in complete example contains only `${...}` references; copy the directory outside the repository before adding real identifiers and environment values.

```sh
cp .env.example .env
docker compose --env-file .env -f deploy/compose.example.yaml config
```

Set `HOOKFLY_CONFIG_DIR` in the local `.env` to the copied directory. The default `../configs` mounts the zero-resource starter. Test the checked-in examples locally with:

```sh
go test ./internal/config ./internal/runtimecfg -count=1
```

## Configure management authentication

Management authentication defaults to Authentik OIDC. Hookfly fails before opening either listener when required OIDC configuration or provider discovery is invalid; it never falls back to anonymous access. Create a dedicated Authentik OAuth2/OpenID Provider with a confidential client, Authorization Code flow, and PKCE S256. Configure these values through protected Dokploy environment injection:

```text
HOOKFLY_AUTH_MODE=oidc
HOOKFLY_EXTERNAL_URL=https://webhook.chuandashow.com
AUTHENTIK_ISSUER=https://authentik.example.invalid/application/o/hookfly/
AUTHENTIK_CLIENT_ID=<protected value>
AUTHENTIK_CLIENT_SECRET=<protected value>
AUTHENTIK_OAUTH_SCOPES=openid,profile
HOOKFLY_AUTH_DISPLAY_CLAIM=preferred_username
HOOKFLY_AUTH_ALLOWED_GROUPS=hookfly-users
HOOKFLY_AUTH_SESSION_SECRET=<Base64-encoded 32 random bytes>
```

Set Authentik's exact redirect URI to `https://webhook.chuandashow.com/api/v1/auth/callback`. `HOOKFLY_AUTH_DISPLAY_CLAIM` accepts exactly `preferred_username` or `email` and defaults to `preferred_username`, preserving the existing display and session projection. The selected scope/property mappings must expose `sub`, `preferred_username`, `name`, and a string-array `groups` claim. When the display claim is `email`, `AUTHENTIK_OAUTH_SCOPES` must also include `email`, the UserInfo response must contain a nonblank string `email` claim, and `/api/v1/auth/session` returns that value as `display_name` without returning `username`.

The display claim changes presentation only. Hookfly continues to derive the persistent actor ID from the OIDC issuer and `sub`; group checks and authorization do not use the email address. `HOOKFLY_AUTH_ALLOWED_GROUPS` accepts comma-, space-, or semicolon-separated case-sensitive group names and defaults to `hookfly-users`; a member of any configured group receives all current management permissions. Hookfly stores no OAuth tokens or groups in its eight-hour encrypted browser session. In email display mode, the selected email is stored only as the encrypted session display name.

Generate an independent session secret with `openssl rand -base64 32`. Rotating it immediately invalidates all Hookfly sessions. Local development may explicitly set `HOOKFLY_AUTH_MODE=none`; this skips OIDC, shows `Local development` in the account control, and must not be used for a remote deployment.

The management API supports browser sessions only. Anonymous requests and requests that contain only a Bearer token receive `401`; service-account and API-token authentication are not implemented. The UI checks the session before loading management data, displays the current Authentik identity, and provides a Hookfly-local logout action. Logout clears Hookfly's cookie but does not end the Authentik SSO session.

## Configure provider webhooks

The public listener exposes only these routes:

- GitLab: `POST /hooks/gitlab`
- GitHub: `POST /hooks/github/{source_id}`
- Harbor: `POST /hooks/harbor/{source_id}`

For the complete example, replace `{source_id}` with `github-example` or `harbor-example` after substituting your own source IDs.

In GitLab, create every project webhook with the same Hookfly public URL ending in `/hooks/gitlab`, select **Push events** and **Pipeline events**, and set its secret token to the protected value referenced by that source's `token`. Hookfly uses the standard `X-Gitlab-Token` request header to select and authenticate the configured source, then resolves the repository by the payload's numeric project ID. A common single-instance setup needs no GitLab base URL. Multiple GitLab instances use separate sources with distinct tokens, and duplicate GitLab source tokens make the complete configuration invalid. Source IDs remain internal routing and history identities and do not appear in the GitLab webhook URL.

GitLab's event UUID identifies a delivery for duplicate detection; it does not select configuration. Keep every GitLab source token nonempty, unique, high entropy, and protected.

In GitHub, create a repository webhook with the Hookfly public URL ending in `/hooks/github/{source_id}`, set content type to `application/json`, select the events that your routes use from **Workflow runs**, **Pushes**, **Workflow jobs**, and **Pull requests**, and set the webhook secret to the protected value referenced by that source's `secret`. GitHub sources require a nonempty webhook secret.

In Harbor, create an HTTP webhook with the Hookfly public URL ending in `/hooks/harbor/{source_id}`. Select either **Default** or **CloudEvents** payload format, subscribe to **Artifact pushed**, and set **Authentication Header** to the exact protected value referenced by that source's `authorization`. Hookfly authenticates the request's `Authorization` header, resolves the configured repository from Harbor's `repo_full_name`, maps the artifact tag to `ref`, and maps the manifest digest to `revision`. Artifact pushes can match `artifact_push` routes; authenticated pull, delete, scan, quota, replication, and retention events are recorded as unsupported and never trigger a deployment.

For GitLab and GitHub, when both push and pipeline webhooks are enabled, the event list projects one revision lifecycle: a push appears immediately as waiting for its pipeline, then the first matching push-triggered pipeline replaces that waiting stage and continues through its source and deployment states. Hookfly correlates this lifecycle by provider, source, repository, ref, revision, and event time. The original webhook evidence remains stored as separate immutable events. Harbor artifact pushes are independent events and do not enter this Git pipeline correlation.

## Configure Dokploy

Create a narrowly scoped Dokploy API key and inject it only through protected environment configuration as `DOKPLOY_API_KEY`. Do not place the key in an example, Compose file, command line, URL, or webhook payload. Configure the Dokploy base URL and the target's Compose resource ID from the confirmed target instance.

For each matched deployment route, Hookfly first reads the Compose deployment history and durably records its newest deployment ID as an exclusive cursor. It then sends one direct `POST /api/compose.deploy` with `x-api-key` and polls the configured deployment history interval and timeout. The first poll that sees exactly one post-cursor deployment binds its `deploymentId`; later polls use that immutable ID. Hookfly does not use Dokploy's mutable deployment `description` as the primary identity because Git-backed deployments may replace it with `Commit: <sha>` metadata.

Dokploy endpoint and payload schemas are version-sensitive; Hookfly documents and uses only this deployment behavior, not unverified fields from a different Dokploy installation. This direct request does not depend on Git Watch Paths. Until Hookfly binds a deployment ID, it serializes sends that resolve to the same remote Compose resource. If the stored cursor was pruned or multiple post-cursor deployments cannot be distinguished safely, Hookfly marks the outcome unknown instead of guessing or automatically repeating the POST.

Hookfly redeploys the image references already present in the Dokploy Compose configuration. It does not copy a webhook revision into Compose or environment variables, and it does not replace tags or digests. Publish or update the intended image reference before the successful provider event triggers Hookfly.

## Configure direct HTTP targets

Use `HTTPConnections` for one fixed HTTP(S) origin and typed authentication, then use `HTTPTargets` for one origin-relative `GET`, `POST`, `PUT`, `PATCH`, or `DELETE` request. Connections support `bearer` and `api_key` authentication; only `auth.value` may reference a protected environment variable. Private, loopback, and link-local targets require `allow_private_network: true` on that connection.

Each HTTP target may omit `query`, `headers`, and `body`. A body uses `type: json`, `type: form`, or `type: raw`; JSON and form bodies infer their standard content type, while `content_type` may override it or set it for raw content. Query and form values accept either one scalar or a sequence for repeated names. Non-secret headers, query values, and body values may interpolate normalized event fields and `{{ attempt.id }}`; they must not contain environment references. Hookfly sends the stable delivery ID as `Idempotency-Key`, so Retry reaches an idempotent management endpoint with the same key.

Direct HTTP targets do not poll. A configured successful response status records the action as accepted, not as an observed deployment success. Connection errors and rejected HTTP responses offer Retry. A response that may have been lost is marked unknown and also offers Retry, but the remote action may already have run. HTTP targets reject redirects and do not permit a target to select a different host, arbitrary authentication header, or arbitrary template expression.

## Configure raw webhook forwarding

Use `ForwardTargets` when a matched GitLab, GitHub, or Harbor webhook must be replayed to another HTTP(S) URL instead of being rebuilt from normalized fields. A forwarding target preserves the inbound method, raw query, body bytes, and all end-to-end header values, including provider authentication and signature headers. Protocol hop-by-hop headers are removed because they describe the connection to Hookfly rather than the downstream connection.

Set `url` to the complete downstream endpoint. The URL must not contain credentials, a query, or a fragment; the inbound raw query is retained. `host` defaults to `target`, which sends the destination URL's Host. Set `host: origin` to retain the Host received by Hookfly. The inbound `Origin` header, when present, is retained in both modes. Private, loopback, and link-local destinations require `allow_private_network: true`.

Forwarding uses the same durable attempt lifecycle as direct HTTP targets. Hookfly stores the private request envelope required for asynchronous delivery and Retry, but does not expose its sensitive headers or raw query through management event details, logs, or request evidence. Redirects are rejected. Any 2xx response records the action as accepted; failures and unknown outcomes offer Retry.

## Reach HTTP services through SSH

Configure an SSH tunnel when Hookfly must reach an HTTP(S) destination through a jump host. Route matching and target types stay the same. Hookfly uses private-key authentication and `accept_new` host verification: the first observed host public key is durably recorded, matching keys are accepted, and changed or revoked keys are rejected. Initial trust depends on the first connection reaching the intended host. There is no insecure mode or automatic host-key replacement.

Add a resource file such as `conf.d/ssh.yaml`:

```yaml
kind: SSHTunnels
tunnels:
  - id: internal
    host: bastion.example.invalid
    port: 22
    user: hookfly
    private_key_file: /run/secrets/ssh_private_key
    known_hosts_file: /var/lib/hookfly/ssh/known_hosts
    host_key_policy: accept_new
```

`port` defaults to 22 and `host_key_policy` defaults to `accept_new`. Both file paths must be absolute and distinct. For an encrypted private key, add `private_key_passphrase: ${SSH_KEY_PASSPHRASE}` and inject that protected environment variable into the backend. Keep the private key outside the repository and mount it read-only. Install its corresponding login public key in the jump user's `authorized_keys`; the SSH server must allow local TCP forwarding to the intended destination (for example, a restricted `PermitOpen` rule).

Reference the tunnel from an HTTP connection:

```yaml
kind: HTTPConnections
connections:
  - id: internal-api
    base_url: https://service.example.invalid
    ssh_tunnel: internal
    allow_private_network: true
    auth:
      type: bearer
      value: ${INTERNAL_API_TOKEN}
```

HTTP targets then reference `internal-api` normally. A Dokploy connection in a `DokployTargets` document also accepts `ssh_tunnel: internal`; all of its discovery, deploy, and polling requests use that tunnel. For raw forwarding, set the reference directly on the target:

```yaml
kind: ForwardTargets
targets:
  - id: internal-webhook
    type: forward
    url: http://receiver.example.invalid/hooks/gitlab
    ssh_tunnel: internal
    allow_private_network: true
```

Destination names resolve on the jump host, and a destination of `127.0.0.1` refers to that host. Tunneled HTTP connections and forwarding targets require explicit `allow_private_network: true`, because Hookfly cannot apply its local DNS address filter to names resolved remotely. Destinations are fixed by configuration, never selected by webhook input. HTTPS retains certificate verification and SNI for the destination name; HTTP Host and forwarding header behavior are unchanged. Environment HTTP proxies are not used for tunneled traffic, and failed tunnels never fall back to direct access.

For the example Compose deployment, add this backend mount in a local override and inject any required authentication environment variables:

```yaml
services:
  backend:
    volumes:
      - type: bind
        source: ./secrets/ssh_private_key
        target: /run/secrets/ssh_private_key
        read_only: true
        bind:
          create_host_path: false
```

The backend runs as UID/GID `65532:65532`. Give that user read access to the private key and write access to the trust directory. The existing `hookfly-data` volume persists `/var/lib/hookfly`, so the example trust file survives container replacement. New trust directories use mode `0700`; new trust files use `0600`. Concurrent first-use writes are locked and atomic; use a local filesystem with working advisory locks and atomic rename. A corrupt or unwritable trust file fails closed. Do not delete the data volume to resolve a trust error: that also discards the remembered host identities and application history.

After an intentional jump-host key change, stop the backend, independently verify the replacement key, and update only that host's entry in the persistent `known_hosts` file using OpenSSH tools from an administrative environment. Entries on non-default ports use `[hostname]:port`. Restart the backend after maintenance. To rotate a login private key, replace the mounted key file and reload configuration; existing requests retain their compiled credentials while subsequent requests use the replacement. Recreate the backend when changing an environment-based passphrase.

The **SSH tunnels** management page lists configured tunnels, configuration errors, and the most recent manual check. Empty SSH configuration shows an empty inventory. SSH-specific field errors, unreadable keys, missing tunnel references, and connection failures do not prevent the backend from starting; affected requests fail without direct fallback. Correct configuration and reload it to restore those tunnels. Other invalid application configuration remains subject to normal validation.

Select **Check** to authenticate the SSH host and open the configured destination ports through forwarding channels. The check sends no HTTP or deployment request. It reports total check time in milliseconds; the result button returns to **Check** after five seconds while the most recent result remains visible. A tunnel without destinations reports only SSH login availability. Port reachability does not prove HTTP health, TLS trust, or deployment success. Checks can persist first-use host trust under the existing `accept_new` policy.

Each tunneled HTTP request opens its own SSH connection and closes it when the response is consumed, closed, or cancelled. This adds a handshake per request but keeps requests independent across configuration reloads. There is no automatic replay after a possibly delivered request. Changing the jump host, port, user, tunnel reference, or direct/tunneled mode changes the durable target binding, preventing historical retries from silently using a different route.

## Reload and deployment boundaries

Hookfly compiles one immutable configuration candidate from `hookfly.yaml` and its discovered `conf.d` files. Sources, routes, and targets publish together as one complete generation, so a request cannot observe a mixed old/new configuration; failed candidates preserve the current generation. Use **Reload configuration** in the management UI or `POST /api/v1/config/reload` after editing the mounted directory; the backend does not restart. Invalid candidates are not applied, existing deployments finish on the old generation, and webhooks accepted while a successful reload waits or drains are durably deferred before FIFO routing against the new generation. Editing a host `.env` does not rotate credentials through reload; recreate the backend after changing a secret.

`deploy/compose.example.yaml` binds the host `HOOKFLY_CONFIG_DIR` read-only at `/etc/hookfly`, sets `HOOKFLY_CONFIG=/etc/hookfly/hookfly.yaml`, and uses `create_host_path: false`. It does not mount a Docker socket; SQLite lives in `hookfly-data`.

Set `HOOKFLY_SITE_NAME` to change display-only frontend branding, including the sidebar, page eyebrow, browser title, and notifications. It defaults to `Hookfly` and does not rename images, the binary, API paths, or configuration files.

The Compose example publishes no container port directly. Both services join an internal application network and the external `HOOKFLY_PROXY_NETWORK`, which defaults to Dokploy's `dokploy-network`. Traefik terminates TLS and routes `Host(HOOKFLY_ROUTE_HOST) && PathPrefix(/hooks/)` to backend `:8080` with higher priority; the host-wide router sends every other request to frontend Nginx `:8080`. Nginx serves the SPA and proxies `/api/*` to backend `:8081` over the internal network. Backend `:8081` has neither a host publication nor a Traefik router.

Set `HOOKFLY_ROUTE_HOST=webhook.chuandashow.com` and keep it aligned with `HOOKFLY_EXTERNAL_URL`. `HOOKFLY_HTTPS_ENTRYPOINT`, `HOOKFLY_CERT_RESOLVER`, router priorities, and `HOOKFLY_PROXY_NETWORK` are deployment inputs. Use either the repository Traefik labels or Dokploy Domain resources as the routing source of truth, not both.

## Operations

Hookfly uses SQLite in WAL mode. For an online backup, use SQLite's backup API or the `sqlite3` `.backup` command against the mounted database so the backup is a consistent snapshot. For an offline backup, stop Hookfly cleanly before copying the database together with any `-wal` and `-shm` files or snapshotting the whole volume. Never copy only the live main database file.

For v1 recovery: stop Hookfly, back up the database, remove the old database and its `-wal`/`-shm` sidecars, then restart to create v2. Hookfly never performs those deletions automatically.

Keep backups outside the application volume, define an independent retention schedule, and test restores regularly. Restore only while Hookfly is stopped; restore a consistent backup set, start the intended version, and verify `/api/v1/health` plus representative history. Embedded migrations run at startup, so back up before upgrading and do not assume a database migrated by a newer binary can be opened safely by an older one. The YAML history limits retain terminal event history; they are not backup retention.

Retry and redeploy are explicit management actions, not automatic POST retries. Hookfly uses compare-and-swap on the current attempt, preserves earlier attempts for audit, and sends a new deployment only for the newly created attempt. If a send may have reached Dokploy or a deployment result is unknown, startup recovery first reconciles against deployment history using the persisted preflight cursor, then continues by bound deployment ID. Legacy attempts without a cursor retain exact attempt-token matching. Recovery never repeats an interrupted deployment POST automatically. Operators should inspect the recorded request/result and Dokploy deployment state before choosing retry or redeploy.

Repository navigation reflects only the current configuration. Removing a configured repository removes it from navigation after reload, but retained historical events remain under **All** until the new generation's retention limits prune them. A historical delivery whose target changed or disappeared is marked as blocked and offers no retry or redeploy action.

## Pipeline statistics and live updates

The ledger's **Pipeline statistics** view groups pipeline notifications by provider, source, repository, and external pipeline ID. Select a repository and a 24-hour, 7-day, 30-day, or custom period of up to 90 days. Period membership uses the first retained notification receipt for a pipeline; charts use the browser's displayed timezone. Stage bars show initializing, waiting, and running durations. Mean, P50, and P95 include only finished pipelines with observed waiting/initialization, running, and terminal boundaries. Success rate is successful pipelines divided by finished pipelines, including failed, cancelled, and skipped outcomes.

All boundaries use the backend's UTC millisecond timestamp captured when the webhook enters its handler. Payload timestamps and browser rendering time do not determine durations. These are notification-observed durations and include provider delivery delays. Repeated states do not reset a phase boundary. Missing starts, unknown states, ambiguous simultaneous transitions, backwards stage transitions, and observed restarts are excluded from duration metrics. In-progress stage bars use the backend's response time. A restart under the same external pipeline ID remains one pipeline and is marked as restarted rather than counted as an independent run.

A migration copies available pipeline events into a separate lightweight observation table. New observations are stored atomically with incoming events and survive event-history retention and **Clear history**. The regular retention pass removes observations older than 90 days; reads also enforce that window. Already deleted notifications cannot be recovered, so pre-upgrade historical coverage may be incomplete. The statistics API is `GET /api/v1/statistics`, with optional `source`, `repository`, and RFC 3339 `from`/`to` parameters. The response includes `server_now`, coverage flags, and stage durations in milliseconds.

The management UI opens `GET /api/v1/changes/stream` for data invalidations separately from notification preferences. Each connection starts with an invalidation, including reconnects. Visible lists, inspectors, and statistics coalesce invalidations before re-requesting data; active views also poll every second and idle views every 30 seconds as a fallback. Hidden views pause requests and reload when visible. Both SSE endpoints require event-read permission, disable proxy buffering, and send a heartbeat every 25 seconds.

The frontend resolves its backend through Docker DNS (`127.0.0.11`) with a five-second cache. Both API and event-stream routes resolve the upstream at request time, allowing new requests to recover after the backend changes address without restarting the frontend. Existing event streams still need to reconnect if their backend connection closes.

## Development and images

Run the same primary checks as CI:

```sh
go test ./...
go vet ./...
npm --prefix web ci
npm --prefix web audit
npm --prefix web run typecheck
npm --prefix web test -- --run
npm --prefix web run build
scripts/check-repository-test.sh
scripts/check-repository.sh
ruby scripts/check-container-workflow.rb
docker build -f Dockerfile.backend -t hookfly-backend:test .
docker build -f web/Dockerfile -t hookfly-frontend:test web
python3 scripts/test-nginx-dns.py --image hookfly-frontend:test
```

Pushes and manual runs first scan the current tracked tree and complete Git history for secrets with read-only repository permissions. After that gate passes, CI runs repository policy, Go, frontend, and separate backend/frontend image verification. A push to `main` builds the two release images in parallel for native `linux/amd64`. A manual **Run workflow** invocation on `main` uses native `ubuntu-24.04-arm` runners to build `linux/arm64`; it does not use QEMU.

Docker base images use tag references. The backend builder uses Go 1.26.10; the frontend runtime upgrades Alpine packages during the image build, then runs as UID 101. Image security scans remain mandatory before publication.

Each release image is built once into a Docker archive. A focused Trivy gate scans that sole archive for every secret, fixable HIGH and CRITICAL vulnerabilities, misconfigurations, and image-configuration issues; each scanner runs once and no alternate image is built or scanned. CI then checksums the archive, retains the archive and checksum for one day without recompression, and publishes those same bytes only after all verification jobs pass. Registry-write jobs do not check out or execute repository source. Provenance is generated after publication against the resulting registry digest, without rebuilding the image.

Automatic amd64 publication preserves the tags `<full-commit-SHA>` and `latest`. Manual ARM publication uses `<full-commit-SHA>-arm64` and `latest-arm64`. Both run-specific candidate images must publish successfully before either image receives final tags. Each architecture-specific SHA tag is created even when the current-main API is unavailable or the run has become stale; in those cases CI leaves the floating tag unchanged. Registry updates for backend and frontend are independent, so a narrow partial-promotion window remains while the two final-tag jobs run in parallel.

The architecture-specific full commit SHA tag identifies one source revision; `latest` and `latest-arm64` are mutable convenience tags and may point to different content over time. Prefer a verified architecture-specific full SHA tag or image digest for reproducible deployments. For an ARM deployment, set `HOOKFLY_BACKEND_IMAGE` and `HOOKFLY_FRONTEND_IMAGE` to matching `-arm64` tags before rendering `deploy/compose.example.yaml`.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development and pull request workflow. Report suspected vulnerabilities through the private process in [SECURITY.md](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE).
