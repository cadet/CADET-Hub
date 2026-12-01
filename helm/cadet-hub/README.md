# cadet-hub Helm chart

CADET-Hub on Kubernetes. The chart wraps [Zero to JupyterHub](https://z2jh.jupyter.org) (z2jh) and adds the CADET-Hub configuration:

- groups, admins and workshops in the format of `jupyterhub_data/projects.yaml`
- server sizes per group: users choose a size when starting their server and only see the sizes of their groups
- workshop participants get the workshop's limits and image, the cloned workshop branches and the material folder, as on the Docker Compose setup

> **Status: in development** (branch `feature/helm-chart`). The Docker Compose setup in the repository root is still the production setup. Login through Keycloak (OAuth 2.0), several nodes and a job queue for heavy jobs follow.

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

## Configuration

### Login

The chart does not install without `jupyterhub.hub.config.JupyterHub.authenticator_class`. The `dummy` authenticator is only accepted with a password, and is for local tests only.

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
- The hub does not restart by itself when `cadetHub` values change.
