# Upgrading

## Upgrading from 2.0.1 to the next release

No migrations and no new settings. One change alters what token services
receive, so check it before you roll out.

### `service_token` sign-ins: the `resource` field names the server

Token requests carry the `resource` field (RFC 8707) unless the sign-in has
`send_resource: false`. Up to 2.0.1 it was the gateway's own `/mcp` address
(`MCPGW_AUDIENCE`, by default `<public URL>/mcp`). It now names the server
the token is for, by its canonical address: the confirmed server address with
lowercase scheme and host, without the default port, query, fragment or
trailing `/`. A sign-in used by several servers sends one `resource` per
server ([#63](https://github.com/alenjosesr/mcp-gateway/issues/63)).

What that means for each token service:

- **It ignores `resource`** (many in-house services and most client
  credentials setups): nothing changes.
- **It uses `resource` as the token's audience**: tokens are now issued for
  the server, which is what a server that checks the audience expects. If you
  had registered the gateway's `/mcp` address as a resource there, register
  the servers' addresses instead.
- **It refuses values it doesn't know**, or accepts only one `resource` per
  request: register the servers' addresses, split a shared sign-in into one
  per server, or keep the old value with
  `extra_fields: {resource: https://gateway.example.com/mcp}`.

To check before the rollout, run **Test** on each `service_token` sign-in on
the new version: it asks for a token with the new value, and stores nothing.
The renewals of copies still on 2.0.1 keep sending the old value until they
are replaced; the token they share in the database is the one fetched last.

## Upgrading from 1.1 to 2

Copies of 1.1 and 2 can share one database while you roll out, and you can
roll back to 1.1 without touching the database. The database changes only add
things, and a 1.1 copy that finds a newer database says so in its log and
carries on. A copy also leaves out entries it is too old to read, instead of
misreading them (ADR section 17). A few things 1.1 can't protect, so follow
the order below.

Read the [changelog](../CHANGELOG.md) first: it lists what behaves
differently in 2.

### The order

1. **Back up Postgres.** The migrations only add, but a backup is the
   rollback for anything else.
2. **Kubernetes and OpenShift with the manifests in `deploy/`:** label the
   namespaces that must reach the gateway, before you apply (see
   [below](#kubernetes-and-openshift)).
3. **Roll out the new image** to every copy, `gateway` and `control`. The
   first copy to start runs the migrations behind a database lock; the
   others wait for it. Leave the settings as they were.
4. **Wait until every copy runs 2**: every pod or container on the new
   image, none left from 1.1. Until then, see
   [During the rollout](#during-the-rollout).
5. **Then switch on what is new**, one thing at a time:
   - the metrics token, if Prometheus should scrape `/metrics` (it is off
     without one);
   - company tokens for apps (`MCPGW_OIDC_ISSUER` with `MCPGW_OIDC_PRESET`),
     then rules with groups;
   - company login for the console (`MCPGW_UI_OIDC_CLIENT_ID`,
     `MCPGW_ADMIN_GROUPS`, optionally `MCPGW_VIEWER_GROUPS`);
   - notification channels, admin keys and files in Git, and the new
     sign-in types (token files, client certificates, `private_key_jwt`).

### The migrations

Five migrations, 0004 to 0008, run at the first start. All of them are
additive: new tables, new nullable columns or columns with a default, an
index, and one wider column. Nothing is removed or rewritten.

| Migration | Adds |
|---|---|
| `0004_notifications` | Tables `notify_channel` and `notify_outbox` |
| `0005_app_client` | Table `app_client`: the company-token client IDs of each app, and unknown clients |
| `0006_ui_session_roles` | Role, login method, display name and a digest of the role settings on console sessions; `ui_session.username` widened to 200 characters. Existing sessions become the local admin's (`admin`, `password`) |
| `0007_admin_keys` | Source, permissions and servers on `api_key` (admin keys), secret references on `sign_in`, and who proposed a tool definition |
| `0008_call_log_via` | `call_log.via`, which marks Try it runs, and a partial index to find them |

Don't run Alembic's downgrades to roll back: 1.1 runs on the migrated
database as it is.

### During the rollout

While 1.1 and 2 copies run side by side, behind one load balancer any copy
may answer any request:

- **1.1 copies leave out rules with groups.** Such rules are stored with a
  format 1.1 can't read, so a 1.1 copy serves the app without them, never
  with the tool for everyone. An app key gets a group-only tool on neither
  copy. That is one reason to wait with groups until the rollout is done.
- **Never edit app rules on a 1.1 copy.** A 1.1 copy doesn't know about
  `groups` on rules. Its app page shows a rule for some groups as a rule for
  everyone, and saving the app's rules there stores it for everyone. Leave app
  rules alone until every copy runs the same release.
- **Never edit sign-ins on a 1.1 copy** once they use something new: saving
  there drops a pasted client certificate. Sign-ins that use token files,
  client certificates or `private_key_jwt` are stored with a format 1.1
  can't read, so 1.1 copies leave them out, and with them the servers that
  use them. Start using the new types after the rollout.
- **Console sessions are stored differently, so 1.1 can't read them.** A 1.1
  copy takes any session it finds as the admin, which would make a company
  viewer an admin there. So 1.1 copies find no session that 2 made, and show
  the login page instead. You may be asked to log in again when a request
  lands on a 1.1 copy; logging in there works on every copy. Sessions made by
  1.1 keep working after the upgrade.
- **Run no pipelines with `mcpgw apply` yet.** `/api/apply`, `/api/propose`
  and `/api/export` exist only on 2 copies, so a pipeline can fail when it
  reaches a 1.1 `control` copy.
- **Notifications** are queued and sent only by 2 copies. Events a 1.1 copy
  handles send nothing.
- Entries switched off by `mcpgw apply --prune` (*pruned*) look like *off* to
  a 1.1 copy, which is what they are.

### Rolling back to 1.1

Roll the image back; leave the database at 0008. Before you do, on a 2 copy:

- remove the rules with groups, if you will stay on 1.1 for longer than the
  rollback itself (1.1 copies leave them out, and saving that app's rules on
  1.1 would store them for everyone);
- expect people to log in again, and company login for the console to stop
  (1.1 has only the local admin; `mcpgw admin-link` gives a new link);
- servers whose sign-ins use the new types are left out by 1.1 until you
  change them back.

### Kubernetes and OpenShift

The manifests in `deploy/` are new in 2. Their NetworkPolicy lets gateway and
control pods be reached only from their own namespace and from namespaces
labelled `mcp-gateway/client=true`. **Label your ingress controller's
namespace, and Prometheus's if it scrapes `/metrics`, before you apply**, or
the Ingress and the scrape time out:

```sh
kubectl label namespace ingress-nginx mcp-gateway/client=true
kubectl label namespace monitoring mcp-gateway/client=true
```

On OpenShift the overlay already lets the router in. Also label any namespace
whose apps call the Services directly. The base reads the database address
from the Secret `mcp-gateway-db` as a file (`MCPGW_DATABASE_URL_FILE`), so the
password isn't in the environment. See [deploy/README.md](../deploy/README.md).

### The metrics token

`/metrics` is new in 2 and off (404) until `MCPGW_METRICS_TOKEN` or
`MCPGW_METRICS_TOKEN_FILE` is set, with at least 16 characters. Prometheus
then sends it as a bearer token. The compose setup makes one at the first
start; on Kubernetes, create the Secret `mcp-gateway-metrics` and give it to
both deployments ([deploy/README.md](../deploy/README.md#metrics-prometheus)).
A new setting means restarting the copies, so set it after the rollout.

### Company tokens and company login

Switch them on only after every copy runs 2.

- **Company tokens** need `MCPGW_OIDC_PRESET` with `MCPGW_OIDC_ISSUER`; a copy
  refuses to start with an issuer and no preset. 1.1 copies would refuse
  company tokens, and show and save group rules wrongly (above).
- **Company login for the console** needs `MCPGW_ADMIN_GROUPS`. Keep the local
  admin's password: it is the way in when the company login is down.
