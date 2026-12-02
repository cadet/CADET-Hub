# cadet-hub Helm chart

CADET-Hub on Kubernetes. The chart wraps [Zero to JupyterHub](https://z2jh.jupyter.org) (z2jh) and adds the CADET-Hub configuration:

- groups, admins and workshops in the format of `jupyterhub_data/projects.yaml`
- server sizes per group: users choose a size when starting their server and only see the sizes of their groups
- workshop participants get the workshop's limits and image, the cloned workshop branches and the material folder, as on the Docker Compose setup

> **Status: in development** (branch `feature/helm-chart`). The Docker Compose setup in the repository root is still the production setup. Login through Keycloak (OAuth 2.0), several nodes and a job queue for heavy jobs follow.

## Overview

Dashed parts are planned. The pictures are in [`docs/`](../../docs/); keep them up to date when the chart changes. (The version with the FZJ servers is in the wiki of CADET-Project-Management, page *CADET-Hub on Kubernetes*.)

### How requests get in

![How requests get in: the browser through a reverse proxy to the hub's proxy and Keycloak; own machines in the institute network straight to the job service](../../docs/cadet-hub-paths.svg)

Two ways in, both to the cluster:

- **Through a reverse proxy** (e.g. Apache; from anywhere): it holds the TLS certificate for the hub's address and is the only part reachable from outside the institute network. It doesn't check anything; it only sorts by path:
  - **`/auth`** goes to Keycloak (NodePort 30083): authentication, only used by the browser.
  - **Everything else** goes to the hub's proxy (NodePort 30082): the user interface, i.e. hub pages (`/hub`), the JupyterLab servers (`/user/<name>`) and the service pages (`/services/user-management`, `/services/maintenance`).
- **Jobs from own machines (planned): straight to the cluster, institute network only.** The client connects to the job service's own port (30084) with https and an API token (created once on `/hub/token`, with expiry, only valid for the job service); the job service checks it with the hub. It doesn't go through the reverse proxy, so the job API can't be reached from the internet, and Keycloak isn't involved. Jobs from JupyterLab reach the job service inside the cluster.

### Two levels of resource allocation

![Level 1: servers placed where there is room; Level 2: jobs in a queue; both share the cluster](../../docs/cadet-hub-levels.svg)

- **Level 1, servers:** a user's whole JupyterLab environment. Sizes per group, a quota per group for large sizes, large servers stop sooner when idle. See [Server sizes](#server-sizes).
- **Level 2, jobs (planned):** a script with its input folder, sent from JupyterLab or an own machine (`cadet-hub-jobs submit`), waits in its group's queue, runs, and returns its output folder. Which groups, their quotas, the maximum runtime and how long results are kept are set in the values.
- **Independent:** either level can be switched off without the other. They only share the cluster's capacity; servers come first, jobs may borrow capacity servers leave idle.

### Terms

| Term | Meaning |
|---|---|
| **Pod** | The smallest thing Kubernetes runs: one or a few containers on one machine. Disposable: a restart replaces it with a new one. |
| **Volume** | Storage attached to a pod. It survives the pod: home folders (`claim-<user>`), the Keycloak database, job data. |
| **Node** | One machine in the cluster. A pod runs on one node and doesn't move while it runs; its next start may be on another node. |
| **Namespace** | A named area of the cluster that groups pods, permissions and quotas (`cadet-hub`, later `cadet-hub-jobs`). |
| **Guarantee / limit** | Resources reserved for a pod / the most it may use when the node has room. |
| **Label** | A tag on a pod, e.g. `cadet-hub/size` and `cadet-hub/quota-group`, which the hub counts for quotas. |
| **Server** | A user's JupyterLab environment: one pod, running until stopped. |
| **Job** | A pod that runs one task to its end, then stops. |
| **Queue (Kueue)** | Add-on that lets a job start when its group's quota has room; otherwise the job waits. |

## Layout

| Path | Content |
|---|---|
| `values.yaml` | `cadetHub`: CADET-Hub settings. `jupyterhub`: passed to z2jh unchanged ([reference](https://z2jh.jupyter.org/en/stable/resources/reference.html)) |
| `files/cadet_hub_config.py` | Groups, workshops, server sizes; loaded by the hub from `jupyterhub_config.d` |
| `templates/configmap.yaml` | Puts the config file, the `cadetHub` values and `projects.yaml` into the hub |
| `examples/values-local.yaml` | Values for a local test cluster |

## Try it on a local test cluster

Needs Docker, [k3d](https://k3d.io) and [Helm](https://helm.sh).

```bash
# Cluster with the hub's port on localhost:8082
k3d cluster create cadet-hub -p "8082:30082@server:0"

# JupyterLab image from this repository
docker compose build jupyterlab
k3d image import jupyterlab_img -c cadet-hub

# Install
helm dependency update helm/cadet-hub
helm upgrade --install cadet-hub helm/cadet-hub -n cadet-hub --create-namespace \
  -f helm/cadet-hub/examples/values-local.yaml
kubectl -n cadet-hub get pods -w
```

Open http://localhost:8082 and log in as `admin`, `alice` (group `cadet`: two server sizes) or `participant` (workshop group: no choice, workshop folders cloned) with the password `local-test-only`.

Remove everything with `k3d cluster delete cadet-hub`.

## Deploying changes

On the machine with cluster access, in the clone of this repository. Keep the site's values file outside the repository, e.g. `~/site/values.yaml`:

```bash
git pull && git log --oneline -1                      # the commit you expect
helm upgrade cadet-hub helm/cadet-hub -n cadet-hub -f ~/site/values.yaml --wait
kubectl -n cadet-hub rollout restart deployment/hub    # see the table below
kubectl -n cadet-hub rollout status deployment/hub
kubectl -n cadet-hub get pods
```

- **Check first, without changing anything:** add `--dry-run=server` to `helm upgrade`. The cluster checks every resource.
- **If the upgrade fails,** the running installation is kept. `helm history cadet-hub -n cadet-hub` lists the revisions, and `helm rollback cadet-hub <revision> -n cadet-hub` goes back to one.

What needs a restart after `helm upgrade`:

| Changed | Restart |
|---|---|
| `cadetHub` values, `files/cadet_hub_config.py`, `files/page.html`, `files/admin.html` (ConfigMap `cadet-hub-config`) | `kubectl -n cadet-hub rollout restart deployment/hub`, or *Services → Maintenance → Restart the hub*: the hub doesn't notice ConfigMap changes |
| `jupyterhub.*` values | nothing: the jupyterhub chart restarts the hub where needed |
| User management and maintenance (`files/invite/`, `cadetHub.userManagement`, `cadetHub.maintenance`) | nothing: their pods restart automatically |
| A Secret changed by hand (e.g. `invite-client-secret`) | the pod that uses it, e.g. `kubectl -n cadet-hub rollout restart deployment/cadet-hub-users` |
| Keycloak realm settings in the values (groups, clients, SMTP) | no effect on an existing realm: they're only imported at the first installation. Change them in the admin console |

When in doubt, restarting the hub is harmless. Users' running servers keep running; only the hub's pages are unavailable for a few seconds.

## Configuration

### Login

The chart does not install without `jupyterhub.hub.config.JupyterHub.authenticator_class`. The `dummy` authenticator is only accepted with a password, and is for local tests only.

### Login through Keycloak

Why Keycloak and not another login solution: [docs/decisions/login-keycloak.md](../../docs/decisions/login-keycloak.md).

With `cadetHub.keycloak.enabled`, the chart also installs Keycloak and its PostgreSQL database.

- **Accounts are invite-only.** There is no self-registration: an administrator creates each account in Keycloak.
- **Groups come from Keycloak.** Group membership is taken from Keycloak; the `members` lists in `projects` are ignored. Workshop settings and server sizes still come from the values.

```yaml
cadetHub:
  keycloak:
    enabled: true
    publicUrl: https://jupyter2.cadet-web.de
jupyterhub:
  hub:
    config:
      JupyterHub:
        authenticator_class: generic-oauth
```

- **Address:** Keycloak is at `<publicUrl>/auth`. Apache forwards that path to the NodePort `cadetHub.keycloak.nodePort` (30083). The hub talks to Keycloak directly inside the cluster.
- **Realm import:** on the first start, Keycloak imports the realm `cadet-hub`. It contains the groups (`admin` plus the project names), the client `jupyterhub` with the group claim, brute-force protection and a password policy (at least 12 characters). An existing realm is never overwritten; later changes are made in the admin console.
- **Secrets:** the client secret, the database password and the temporary Keycloak administrator's password are generated once, in the Secret `cadet-hub-keycloak`. The Secret is kept on `helm uninstall`.
- **Usernames:** must be the same as on the old hub (e.g. `h.lanzrath`), so that home folders can be migrated by name.

Apache, in the HTTPS virtual host (`*:443`):

```apache
RequestHeader set X-Forwarded-Proto "https"   # without it, Keycloak answers "HTTPS required"

<Location "/">
    ProxyPreserveHost on
    ProxyPass http://<node>:30082/
    ProxyPassReverse http://<node>:30082/
</Location>
# Must come after <Location "/">: ProxyPass in <Location> blocks beats ProxyPass outside them,
# and of two matching <Location> blocks the later one wins.
<Location "/auth">
    ProxyPass http://<node>:30083/auth
    ProxyPassReverse http://<node>:30083/auth
</Location>
# Admin console and master realm only from the institute network
<LocationMatch "^/auth/(admin|realms/master)">
    Require ip 134.94.0.0/16
</LocationMatch>
```

The admin console is at `<publicUrl>/auth/admin`.

First steps after the install:

1. Get the temporary administrator password:
   ```bash
   kubectl get secret cadet-hub-keycloak -o jsonpath='{.data.admin-password}' | base64 -d; echo
   ```
2. Log in at `<publicUrl>/auth/admin` as `admin` (from the institute network).
3. In the `master` realm, create a personal administrator with two-factor authentication, then delete the temporary `admin`.
4. In the realm `cadet-hub`, add users:
   - *Users → Create user*: set the username and e-mail, and join the groups.
   - *Credentials*: set a temporary password.
   - For administrators, also add the required action *Configure OTP*.

   The user changes the password at the first login.

### Administration with Keycloak: where to do what

| Task | Where |
|---|---|
| Create an account, reset a password, change groups, lock or delete an account | Keycloak (`<publicUrl>/auth/admin`, realm `cadet-hub`) |
| Start and stop servers, see who is active, open a user's server | Hub admin panel (`<publicUrl>/hub/admin`) |
| Delete a home folder | Deliberately, on the cluster: `kubectl -n cadet-hub get pvc`, then `kubectl -n cadet-hub delete pvc <NAME>` (names: `claim-` plus the username with `-` for dots, often with a short code) |

Members of the Keycloak group `admin` get the JupyterHub role `cadet-hub-admin`:
- **Allowed:** the admin panel, starting, stopping and opening other users' servers, viewing users and groups.
- **Not allowed:** creating, deleting or changing users. The panel may still show those buttons, but the hub refuses the action.

Full JupyterHub admin rights only go to the Keycloak group `hub-superadmin` (`cadetHub.keycloak.fullAdminGroup`). Keep it empty, except in emergencies; the rights are taken away again at the next login after leaving the group.

Deleting a user in the hub keeps their home folder (`cadetHub.deleteHomeWithUser: false`).

### User management

With Keycloak, the chart adds a user management page at `<publicUrl>/services/user-management/` (`cadetHub.userManagement`). In the hub, it's under *Services → User management*. It has four tabs:

| Tab | What | Group leaders | Admins |
|---|---|---|---|
| **Groups** | One group at a time, picked in a dropdown (only shown when one manages several): members with status (active, invited, locked), last activity on the hub. Add people who already have an account (username or e-mail); remove people from a group | their groups | all project groups |
| **Invite** | Paste or upload a list of people (e-mail, name), choose a group, check the preview, send. Each person gets an e-mail from Keycloak to verify the address and set a password, and is then logged in to the hub. People who already have an account are only added to the group | ✓ | ✓ |
| **Pending invitations** | Who hasn't finished their invitation yet, with *Send again* | ✓ | ✓ |
| **Manage accounts** | Manage accounts (with a filter). Lock / unlock, delete (type the username to confirm) | | ✓ |

**Usernames:** the Invite tab suggests one from the whole e-mail address, with `@` as a dot and without the domain ending (`hannah@lanzrath.de` → `hannah.lanzrath`, `h.lanzrath@fz-juelich.de` → `h.lanzrath.fz-juelich`). The suggestion can be edited.

**Lock, unlock, delete:**
- **Lock:** Keycloak login off and Keycloak sessions ended; the hub user is removed, which stops the server and ends hub sessions. Nothing else is deleted.
- **Unlock** turns the login back on. The hub user is created again at the next login, with the same home folder.
- **Delete** removes the Keycloak account and the hub user.
- **Home folders are never deleted by the page.** *Manage accounts* and the delete confirmation show the commands to delete one by hand, and warn that it can't be undone.

**Never managed here:** the groups `admin` and `hub-superadmin`, accounts in those groups, and one's own account. Use Keycloak for those.

Who manages which group:

```yaml
cadetHub:
  userManagement:
    adminsManageAll: true             # members of `admin`: every group in `projects`
    groupLeaders:                     # group -> groups whose members manage it
      chromclass: [chromclass-teachers]
```

**How it runs:**
- **Own pod** (`cadet-hub-users`), with its own Keycloak client (`cadet-hub-invite`).
- **What Keycloak allows that client:** managing users. The page only does what's described above.
- **On the hub's API**, it may read users and remove hub users (`admin:users`).
- **The hub** only holds the page's API token, not the Keycloak access.

**Hub admin page:** a notice at the top of the hub's admin page (`files/admin.html`) explains that *Add Users*, *Delete User*, editing users and the group pages don't work there. It links to User management and the Keycloak console. JupyterHub's own error messages for those buttons can't be changed.

**Prerequisite:** Keycloak can send e-mail. On a new installation set `cadetHub.keycloak.smtp`, and create the password Secret before installing:

```bash
kubectl -n cadet-hub create secret generic cadet-hub-smtp --from-literal=password='...'
```

On an existing installation, set it in the admin console under *Realm settings → Email*.

**Existing realm** (installed before user management): the realm import doesn't run again, so set these up once in the admin console, realm `cadet-hub`:
1. *Clients → Create client*, Client ID `cadet-hub-invite`. *Client authentication* on; *Standard flow* and *Direct access grants* off; *Service accounts roles* on.
2. Tab *Service accounts roles → Assign role → Filter by clients*: `realm-management` `manage-users`, `view-users`, `query-users`, `query-groups`.
3. Tab *Credentials*: copy the client secret into the chart's Secret, then restart the page:
   ```bash
   read -rs -p 'Client secret: ' S; echo
   kubectl -n cadet-hub patch secret cadet-hub-keycloak --type merge -p "{\"stringData\":{\"invite-client-secret\":\"$S\"}}"
   unset S
   kubectl -n cadet-hub rollout restart deployment/cadet-hub-users
   ```
4. *Clients → jupyterhub → Valid redirect URIs*: add `<publicUrl>/hub/`. This is the "Back to CADET-Hub" link after setting the password.

### Maintenance page

At `<publicUrl>/services/maintenance/`, in the hub under *Services → Maintenance*, for the Keycloak group `admin` only (`cadetHub.maintenance.enabled`, needs user management).

| Action | Effect on users | Typical reason |
|---|---|---|
| **Restart the hub** | running JupyterLab sessions keep running; only the hub pages are unavailable for about a minute | configuration change (instead of `kubectl rollout restart deployment/hub`) |
| **Stop all servers** | unsaved work is lost; at the next start servers use the current image | new JupyterLab image, freeing resources |
| **Both** | servers first, then the hub | |

- **When:** in N minutes (a number field, 0 = now, up to 7 days), or at a time. Until then, **every hub page shows a banner with a countdown** and the message (a standard text per action, or your own). Admins can cancel a planned restart; a log shows who did what.
- **Inside JupyterLab:** the JupyterLab image contains a small extension (`jupyterlab/cadet-maintenance-notice`) that checks every 30 seconds and shows a **JupyterLab notification**:
  - a badge in JupyterLab's top bar with a countdown ("⚠ Maintenance in 9 min"), red in the last minute; clicking it shows the message;
  - a dialog with the message when the plan first appears, and another one in the last minute ("please save your work now");
  - notifications at the bottom right (and the bell in the status bar);
  - all of it disappears when the plan is cancelled.

  It needs an image built after 2026-12-02; servers started from an older image don't show it.
- **Planned restarts are kept in the page's memory.** If its pod restarts, they're dropped.
- **Rights:** the page's pod has exactly one Kubernetes right, patching the Deployment `hub` (Role `cadet-hub-maintenance`). On the hub's API, it may list and stop servers.

### Backup of the Keycloak database

Accounts, groups and realm settings exist only in Keycloak's database.
- **What runs:** every night (`cadetHub.keycloak.backup.schedule`, default 02:30), the CronJob `cadet-hub-keycloak-backup` writes a `pg_dump` into the volume `cadet-hub-keycloak-backup`.
- **Retention:** 14 days (`keepDays`).
- **The volume is kept on `helm uninstall`.**
- **Limit:** it's on the same machine as the database. It protects against a damaged database and mistakes, not against losing the disk. Copy the files elsewhere regularly for that (see below).

Run a backup now and look at the result:

```bash
kubectl -n cadet-hub create job --from=cronjob/cadet-hub-keycloak-backup keycloak-backup-manual
kubectl -n cadet-hub logs -f job/keycloak-backup-manual
```

**Restore** (replaces all accounts and groups with the state of the backup). The database pod sees the backups read-only at `/backup`:

```bash
# 1. Which backups exist?
kubectl -n cadet-hub exec cadet-hub-keycloak-db-0 -- ls -lh /backup

# 2. Stop Keycloak
kubectl -n cadet-hub scale deployment/cadet-hub-keycloak --replicas=0

# 3. Restore one of the listed files
kubectl -n cadet-hub exec cadet-hub-keycloak-db-0 -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" pg_restore -h localhost -U keycloak -d keycloak \
     --clean --if-exists --no-owner /backup/keycloak-<date>_<time>.dump'

# 4. Start Keycloak again
kubectl -n cadet-hub scale deployment/cadet-hub-keycloak --replicas=1
```

**Copy a backup elsewhere:**

```bash
kubectl -n cadet-hub cp cadet-hub-keycloak-db-0:/backup/keycloak-<date>_<time>.dump ./keycloak-<date>_<time>.dump
```

### Groups and workshops

Either in the values (`cadetHub.projects`, same format as `projects.yaml`) or from an existing file:

```bash
helm upgrade --install cadet-hub helm/cadet-hub ... --set-file cadetHub.projectsYaml=jupyterhub_data/projects.yaml
```

Workshop entries work as described in the main README, with these differences:

- `material` (a host folder) only works on a single-node cluster. With several nodes, put the material on shared storage and give the name of a PersistentVolumeClaim as `material_claim`.
- `image` must be pullable by the cluster (e.g. `ghcr.io/cadet/cadet-hub-lab:<tag>`).
- `mem_guarantee` and `cpu_guarantee` (optional) reserve resources per participant.

After changing `cadetHub` values, run `helm upgrade` and restart the hub: `kubectl rollout restart deployment/hub`.

### Server sizes

`cadetHub.profiles`: each entry has `slug`, `displayName`, `description`, `default`, `groups` (empty: everybody), `cpu` and `memory` (`guarantee`, `limit`), and optionally `nodeSelector`, `tolerations` and `image`.

- `guarantee` is reserved on the node.
- `limit` is the most the server may use when the node has room.
- `maxPerGroup` (optional), e.g. `{cadet: 3, ibg-1: 2}`: at most this many servers of this size per group at the same time, starting or running. A user in several groups counts against the first listed group with room; a group in `groups` but not in `maxPerGroup` has no limit. When all are in use, the start is refused with a message naming who uses them; the start page shows how many are free.
- `idleMinutes` (optional): the server stops itself after this many minutes without activity, instead of after the hub-wide `jupyterhub.cull.timeout`. Inside the server, kernels that haven't run code for that long are stopped (also with the browser open), and so are idle terminals; ten minutes later the server exits. A kernel that is computing is never stopped.
- `startTimeout` (optional): seconds a start may wait for room on a node (default 300). Until then the start page shows Kubernetes' message, e.g. `Insufficient cpu`.

Which pod has which size: the labels `cadet-hub/size` and `cadet-hub/quota-group`:

```bash
kubectl -n cadet-hub get pods -l cadet-hub/size -L cadet-hub/size,cadet-hub/quota-group,hub.jupyter.org/username
```

To keep large servers on dedicated machines, label and taint those nodes and set `nodeSelector` and `tolerations` in the profile:

```bash
kubectl label node <node> cadet-hub/highmem=true
kubectl taint node <node> cadet-hub/highmem=true:NoSchedule
```

### Network access

By default users' servers may reach the internet but not private networks or other pods (z2jh `singleuser.networkPolicy`). Allow more with `jupyterhub.singleuser.networkPolicy.egress`.

### Behind Apache

`jupyterhub.proxy.service` is a NodePort (30082), so Apache on the host can terminate TLS and forward to `http://localhost:30082`, as it does for the Compose setup. Websockets must be forwarded too.

## Known limitations

- The ConfigMap name is fixed (`cadet-hub-config`): install one release per namespace.
- The hub does not restart by itself when `cadetHub` values change (see "Deploying changes").
