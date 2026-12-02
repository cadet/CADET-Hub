"""CADET-Hub settings on Kubernetes.

Loaded by the Zero to JupyterHub chart's jupyterhub_config.py from
/usr/local/etc/jupyterhub/jupyterhub_config.d. That file executes this one in its own namespace:
`c` is the JupyterHub config object, and `get_config` there is the chart's values helper, not
traitlets'. Names defined here end up in that namespace, hence the `cadet_` prefixes.

Reads, from the same folder (templates/configmap.yaml):
- cadet-hub.yaml: the chart's `cadetHub` values (profiles, groupMembersFromProjects, keycloak)
- projects.yaml: groups, admins and workshops, as in jupyterhub_data/projects.yaml of the Docker
  Compose setup
- page.html, admin.html: overrides of the hub's page templates (readable names in the Services
  menu; on the admin page a notice where accounts and groups are managed)
"""

import os as _cadet_os
from pathlib import Path as _CadetPath
from urllib.parse import urlencode as _cadet_urlencode

import yaml as _cadet_yaml

c = globals()["c"]  # defined by the chart's jupyterhub_config.py

_CADET_DIR = _CadetPath("/usr/local/etc/jupyterhub/jupyterhub_config.d")
cadet_settings = _cadet_yaml.safe_load((_CADET_DIR / "cadet-hub.yaml").read_text()) or {}
cadet_projects = (_cadet_yaml.safe_load((_CADET_DIR / "projects.yaml").read_text()) or {}).get(
    "projects"
) or {}
cadet_keycloak = cadet_settings.get("keycloak") or {}

c.JupyterHub.template_paths = [str(_CADET_DIR)]

## Login through Keycloak (templates/keycloak.yaml)

if cadet_keycloak.get("enabled"):
    # The browser reaches Keycloak through Apache (<publicUrl>/auth); the hub calls it directly
    # inside the cluster. Keycloak answers both (KC_HOSTNAME_BACKCHANNEL_DYNAMIC).
    _cadet_base = cadet_keycloak["publicUrl"].rstrip("/")
    _cadet_realm = cadet_keycloak.get("realm", "cadet-hub")
    _cadet_public = f"{_cadet_base}/auth/realms/{_cadet_realm}/protocol/openid-connect"
    _cadet_internal = (
        f"http://cadet-hub-keycloak:8080/auth/realms/{_cadet_realm}/protocol/openid-connect"
    )
    c.GenericOAuthenticator.client_id = "jupyterhub"
    c.GenericOAuthenticator.client_secret = _cadet_os.environ["CADET_HUB_KEYCLOAK_CLIENT_SECRET"]
    c.GenericOAuthenticator.oauth_callback_url = f"{_cadet_base}/hub/oauth_callback"
    c.GenericOAuthenticator.authorize_url = f"{_cadet_public}/auth"
    c.GenericOAuthenticator.token_url = f"{_cadet_internal}/token"
    c.GenericOAuthenticator.userdata_url = f"{_cadet_internal}/userinfo"
    c.GenericOAuthenticator.logout_redirect_url = f"{_cadet_public}/logout?" + _cadet_urlencode(
        {"client_id": "jupyterhub", "post_logout_redirect_uri": f"{_cadet_base}/hub/login"}
    )
    c.GenericOAuthenticator.scope = ["openid", "profile", "email"]
    # Same usernames as on the old hub, so home folders can be migrated by name
    c.GenericOAuthenticator.username_claim = "preferred_username"
    c.GenericOAuthenticator.login_service = cadet_keycloak.get("loginService", "CADET-Hub account")
    # Group membership comes from Keycloak (group names = project names in projects.yaml)
    c.GenericOAuthenticator.manage_groups = True
    c.GenericOAuthenticator.auth_state_groups_key = "oauth_user.groups"
    # Accounts exist only by invitation (no self-registration in the realm)
    c.GenericOAuthenticator.allow_all = True

    # Accounts are created and deleted in Keycloak only. The Keycloak group `admin` therefore gets
    # a restricted role: admin panel and other users' servers, but no creating, deleting or
    # changing users and groups. Full JupyterHub admin rights only for members of the
    # (normally empty) group `hub-superadmin`; users not in it lose them at their next login.
    c.GenericOAuthenticator.admin_groups = {cadet_keycloak.get("fullAdminGroup", "hub-superadmin")}
    c.JupyterHub.load_roles.append(
        {
            "name": "cadet-hub-admin",
            "description": "CADET-Hub administrators: servers and admin panel, no user management",
            "scopes": [
                "admin-ui",
                "list:users",
                "read:users",
                "read:users:activity",
                "admin:servers",
                "access:servers",
                "list:groups",
                "read:groups",
                "read:hub",
            ],
            "groups": ["admin"],
        }
    )

    # User management (files/invite/, templates/user-management.yaml): one service with the tabs
    # Groups, Invite, Pending invitations, Manage accounts, in its own pod. The hub only knows its API
    # token; the Keycloak access for managing users stays in that pod.
    cadet_users = cadet_settings.get("userManagement") or {}
    if cadet_users.get("enabled"):
        c.JupyterHub.services.append(
            {
                "name": "user-management",
                "url": "http://cadet-hub-users:8000",
                "api_token": _cadet_os.environ["CADET_HUB_USERS_API_TOKEN"],
                "oauth_no_confirm": True,
            }
        )
        # Reads users (groups, last activity) and removes hub users when an account is locked or
        # deleted; the page itself checks who may do what
        c.JupyterHub.load_roles.append(
            {
                "name": "cadet-hub-user-management-service",
                "scopes": ["list:users", "read:users", "admin:users"],
                "services": ["user-management"],
            }
        )
        # Who may open it: admins and group leaders; which groups each of them manages is checked
        # by the page
        _cadet_managers = {"admin"} if cadet_users.get("adminsManageAll", True) else set()
        for _cadet_groups in (cadet_users.get("groupLeaders") or {}).values():
            _cadet_managers.update(_cadet_groups or [])
        if _cadet_managers:
            c.JupyterHub.load_roles.append(
                {
                    "name": "cadet-hub-group-manager",
                    "description": "Admins and group leaders: the user management page",
                    "scopes": ["access:services!service=user-management"],
                    "groups": sorted(_cadet_managers),
                }
            )

    # Maintenance page (files/invite/maintenance.py, templates/maintenance.yaml), admins only
    _cadet_maintenance = cadet_users.get("enabled") and (
        cadet_settings.get("maintenance") or {}
    ).get("enabled")
    if _cadet_maintenance:
        c.JupyterHub.services.append(
            {
                "name": "maintenance",
                "url": "http://cadet-hub-maintenance:8000",
                "api_token": _cadet_os.environ["CADET_HUB_MAINTENANCE_API_TOKEN"],
                "oauth_no_confirm": True,
            }
        )
        # Reads the admin's groups, lists running servers and stops them
        c.JupyterHub.load_roles.append(
            {
                "name": "cadet-hub-maintenance-service",
                "scopes": ["list:users", "read:users", "read:servers", "admin:servers"],
                "services": ["maintenance"],
            }
        )
        c.JupyterHub.load_roles.append(
            {
                "name": "cadet-hub-maintenance-access",
                "description": "Admins: the maintenance page",
                "scopes": ["access:services!service=maintenance"],
                "groups": ["admin"],
            }
        )

    # Notice on the hub's admin page (files/admin.html): accounts and groups are managed elsewhere
    _cadet_users_url = "/services/user-management/" if cadet_users.get("enabled") else ""
    c.JupyterHub.template_vars.update(
        {
            "cadet_admin_notice": True,
            "cadet_users_url": _cadet_users_url,
            "cadet_invite_url": f"{_cadet_users_url}invite" if _cadet_users_url else "",
            "cadet_keycloak_url": f"{_cadet_base}/auth/admin/{_cadet_realm}/console/",
            # Banner with countdown on every hub page (files/page.html)
            "cadet_maintenance_status_url": "/services/maintenance/status.json"
            if _cadet_maintenance
            else "",
        }
    )

# Members from projects.yaml only without Keycloak; with Keycloak, Keycloak's groups apply.
cadet_members_from_projects = cadet_settings.get(
    "groupMembersFromProjects", True
) and not cadet_keycloak.get("enabled")

## Groups, admins, collaboration accounts

# With Keycloak, JupyterHub refuses load_groups ("Group management has been offloaded to the
# authenticator"): groups are then created and filled at login from the token's group claim.
if cadet_members_from_projects:
    c.JupyterHub.load_groups = {"collaborative": {"users": []}}
    c.Authenticator.admin_users.update((cadet_projects.get("admin") or {}).get("members") or [])

# Workshop settings per group (optional `workshop` entry of a project)
cadet_workshops = {}
for cadet_project_name, cadet_project in cadet_projects.items():
    cadet_members = cadet_project.get("members") or []
    if "workshop" in cadet_project:
        cadet_workshops[cadet_project_name] = cadet_project["workshop"]
        print(f"CADET-Hub: group {cadet_project_name} is a workshop group")
    if not cadet_members_from_projects:
        continue
    c.Authenticator.allowed_users.update(cadet_members)
    c.JupyterHub.load_groups[cadet_project_name] = {"users": list(cadet_members)}
    if cadet_project_name.endswith(("collab", "collaboration")):
        # Shared account for real-time collaboration. Phase 2 replaces these with JupyterHub 5
        # server sharing (no shared passwords).
        cadet_collab_user = f"{cadet_project_name}-user"
        c.Authenticator.allowed_users.add(cadet_collab_user)
        c.JupyterHub.load_groups["collaborative"]["users"].append(cadet_collab_user)
        c.JupyterHub.load_roles.append(
            {
                "name": f"rtc-{cadet_project_name}",
                "scopes": [
                    "admin-ui",
                    f"admin:servers!user={cadet_collab_user}",
                    f"list:users!user={cadet_collab_user}",
                    f"access:servers!user={cadet_collab_user}",
                ],
                "groups": [cadet_project_name],
            }
        )


def cadet_workshop_of(user):
    """Name and settings of the user's workshop group, or (None, None)."""
    names = sorted({group.name for group in user.groups} & cadet_workshops.keys())
    if not names:
        return None, None
    return names[0], cadet_workshops[names[0]]


## Server sizes


def cadet_profile(slug, display_name, description="", default=False, **override):
    """A KubeSpawner profile; settings that are None are left at the chart's singleuser values."""
    return {
        "slug": slug,
        "display_name": display_name,
        "description": description,
        "default": default,
        "kubespawner_override": {k: v for k, v in override.items() if v not in (None, {}, [])},
    }


def cadet_profile_from_values(profile):
    cpu = profile.get("cpu") or {}
    memory = profile.get("memory") or {}
    return cadet_profile(
        profile["slug"],
        profile.get("displayName", profile["slug"]),
        profile.get("description", ""),
        profile.get("default", False),
        cpu_guarantee=cpu.get("guarantee"),
        cpu_limit=cpu.get("limit"),
        mem_guarantee=memory.get("guarantee"),
        mem_limit=memory.get("limit"),
        node_selector=profile.get("nodeSelector"),
        tolerations=profile.get("tolerations"),
        image=profile.get("image"),
        start_timeout=profile.get("startTimeout"),
    )


## Quotas for large sizes and idle stop per size
#
# Each server pod gets the labels cadet-hub/size (profile slug) and cadet-hub/quota-group (the
# group it counts against, or "none"). The quota counts pods with these labels that are starting or
# running, from KubeSpawner's pod list (no extra Kubernetes calls).

cadet_profile_values = {p["slug"]: p for p in cadet_settings.get("profiles") or []}


class CadetSizeFull(Exception):
    """Refuses a server start; JupyterHub shows jupyterhub_message on the start page."""

    def __init__(self, message):
        super().__init__(message)
        self.jupyterhub_message = message


def cadet_size_users(spawner, slug):
    """{quota group: [usernames]} of servers of size `slug` that are starting or running, except
    this server's own pod."""
    own = f"{spawner.namespace}/{spawner.pod_name}"
    users = {}
    for key, pod in list(spawner.pod_reflector.pods.items()):
        metadata = pod.get("metadata") or {}
        labels = metadata.get("labels") or {}
        if key == own or "deletionTimestamp" in metadata or labels.get("cadet-hub/size") != slug:
            continue
        if (pod.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
            continue
        name = (metadata.get("annotations") or {}).get("hub.jupyter.org/username", "?")
        users.setdefault(labels.get("cadet-hub/quota-group", "none"), []).append(name)
    return users


def cadet_quota_groups(spawner, profile):
    """The user's groups that give them this size, in the order of maxPerGroup."""
    groups = {group.name for group in spawner.user.groups}
    if profile.get("groups"):
        groups &= set(profile["groups"])
    limits = profile.get("maxPerGroup") or {}
    return [g for g in limits if g in groups] + sorted(groups - limits.keys())


def cadet_quota_choice(spawner, profile, users):
    """(group, used, limit) the server counts against: the first of the user's groups that still
    has room. group None: a group without limit gives the size. limit 0 when all are full."""
    limits = profile.get("maxPerGroup") or {}
    best = None
    for group in cadet_quota_groups(spawner, profile):
        if group not in limits:
            return None, 0, None
        used = len(users.get(group, []))
        if used < limits[group]:
            return group, used, limits[group]
        best = best or (group, used, 0)
    return best or (None, 0, None)


def cadet_size_hint(spawner, profile):
    """Text added to the size's description on the start page: room left, idle stop."""
    parts = []
    if profile.get("maxPerGroup"):
        group, used, limit = cadet_quota_choice(
            spawner, profile, cadet_size_users(spawner, profile["slug"])
        )
        if group and limit:
            parts.append(f"{group}: {limit - used} of {limit} free")
        elif group:
            parts.append(f"{group}: all {profile['maxPerGroup'][group]} in use, try later")
    if profile.get("idleMinutes"):
        hours = profile["idleMinutes"] / 60
        parts.append(f"stops after {hours:g} h without activity")
    return f" ({'; '.join(parts)})" if parts else ""


def cadet_apply_size(spawner):
    """Check the quota of the chosen size, label the pod, set the idle stop. In pre_spawn_hook."""
    profiles = cadet_profile_list(spawner)
    if not profiles:
        return
    slug = (spawner.user_options or {}).get("profile") or next(
        (p["slug"] for p in profiles if p["default"]), profiles[0]["slug"]
    )
    profile = cadet_profile_values.get(slug)
    if not profile:
        return  # workshop server
    group = None
    if profile.get("maxPerGroup"):
        users = cadet_size_users(spawner, slug)
        group, used, limit = cadet_quota_choice(spawner, profile, users)
        if group and not limit:
            names = ", ".join(sorted(users.get(group, [])))
            raise CadetSizeFull(
                f"All {profile['maxPerGroup'][group]} servers of size "
                f"\"{profile.get('displayName', slug)}\" for group {group} are in use ({names}). "
                "Choose a smaller size, or try again later."
            )
        spawner.log.info(f"{spawner.user.name}: size {slug}, group {group} ({used + 1}/{limit})")
    spawner.extra_labels = {
        **spawner.extra_labels,
        "cadet-hub/size": slug,
        "cadet-hub/quota-group": group or "none",
    }
    idle = profile.get("idleMinutes")
    if idle:
        # Inside the server: kernels not running code for `idle` minutes are stopped (also with
        # the browser open), so are idle terminals; 10 minutes after the last one, the server stops
        # itself. A kernel that is computing is never stopped. The hub-wide culler (cull.timeout)
        # still applies to all sizes.
        seconds = int(idle * 60)
        spawner.args = [
            *spawner.args,
            f"--MappingKernelManager.cull_idle_timeout={seconds}",
            "--MappingKernelManager.cull_interval=300",
            "--MappingKernelManager.cull_connected=True",
            f"--TerminalManager.cull_inactive_timeout={seconds}",
            "--TerminalManager.cull_interval=300",
            "--ServerApp.shutdown_no_activity_timeout=600",
        ]


def cadet_profile_list(spawner):
    """Workshop participants get the workshop's server; everybody else the profiles of their groups.

    KubeSpawner applies the chosen profile when the server starts, after pre_spawn_hook, so the
    workshop limits and image must be set here and not in the hook.
    """
    workshop_name, workshop = cadet_workshop_of(spawner.user)
    if workshop:
        return [
            cadet_profile(
                f"workshop-{workshop_name}",
                f"Workshop {workshop_name}",
                default=True,
                cpu_guarantee=workshop.get("cpu_guarantee"),
                cpu_limit=workshop.get("cpu_limit"),
                mem_guarantee=workshop.get("mem_guarantee"),
                mem_limit=workshop.get("mem_limit"),
                image=workshop.get("image"),
            )
        ]
    groups = {group.name for group in spawner.user.groups}
    return [
        cadet_profile_from_values(profile)
        for profile in cadet_settings.get("profiles") or []
        if not profile.get("groups") or groups & set(profile["groups"])
    ]


def cadet_profile_list_with_hints(spawner):
    """The start page's list: as cadet_profile_list, with room left and idle stop in the text."""
    profiles = cadet_profile_list(spawner)
    for p in profiles:
        if p["slug"] in cadet_profile_values:
            p["description"] += cadet_size_hint(spawner, cadet_profile_values[p["slug"]])
    return profiles


c.KubeSpawner.profile_list = cadet_profile_list_with_hints

# Deleting a user in the hub (admin panel or API) keeps their home folder (KubeSpawner deletes it
# by default). Delete it deliberately with `kubectl -n cadet-hub get pvc`, then `kubectl -n cadet-hub delete pvc <NAME>` (names: `claim-` plus the username with `-` for dots, often with a short code) if needed.
c.KubeSpawner.delete_pvc = bool(cadet_settings.get("deleteHomeWithUser", False))


## Workshops and collaboration, applied when a server starts


def cadet_apply_workshop(spawner, group_name, workshop):
    """Set up the server of a workshop participant.

    The teaching and solution branches are cloned (`workshop-pull` in the JupyterLab image) and
    the material folder is copied (`workshop-material`) on the first start, and the Launcher shows
    an "Update workshop files" card (`workshop-update`). Limits and image: cadet_profile_list.
    """
    spawner.log.info(f"Workshop {group_name} for user {spawner.user.name}")
    if "repository" in workshop:
        spawner.environment = {
            **spawner.environment,
            "WORKSHOP_REPOSITORY": workshop["repository"],
            "WORKSHOP_BRANCH": workshop.get("branch", ""),
            "WORKSHOP_FOLDER": workshop.get("folder", ""),
            "WORKSHOP_SOLUTION_BRANCH": workshop.get("solution_branch", ""),
            "WORKSHOP_SOLUTION_FOLDER": workshop.get("solution_folder", ""),
            "JUPYTER_APP_LAUNCHER_PATH": "/opt/workshop-launcher",
        }
    if "material" in workshop or "material_claim" in workshop:
        # Mounted read-only outside the home folder; `workshop-material` copies it into the home
        # folder on the first start. A host folder only works on single-node clusters; on several
        # nodes use a PersistentVolumeClaim (ReadOnlyMany or ReadWriteMany) on shared storage.
        source = "/opt/workshop-material"
        if "material_claim" in workshop:
            volume = {
                "persistentVolumeClaim": {"claimName": workshop["material_claim"], "readOnly": True}
            }
        else:
            volume = {"hostPath": {"path": workshop["material"], "type": "Directory"}}
        spawner.volumes = [*spawner.volumes, {"name": "workshop-material", **volume}]
        spawner.volume_mounts = [
            *spawner.volume_mounts,
            {"name": "workshop-material", "mountPath": source, "readOnly": True},
        ]
        spawner.environment = {
            **spawner.environment,
            "WORKSHOP_MATERIAL_SOURCE": source,
            "WORKSHOP_MATERIAL_FOLDER": workshop.get("material_folder", ""),
        }


def cadet_pre_spawn_hook(spawner):
    cadet_apply_size(spawner)
    group_names = {group.name for group in spawner.user.groups}
    if "collaborative" in group_names:
        spawner.log.info(f"Enabling RTC for user {spawner.user.name}")
        spawner.args = [*spawner.args, "--LabApp.collaborative=True"]

    workshop_name, workshop = cadet_workshop_of(spawner.user)
    if workshop:
        if len(group_names & cadet_workshops.keys()) > 1:
            spawner.log.warning(
                f"User {spawner.user.name} is in several workshop groups; using {workshop_name}"
            )
        cadet_apply_workshop(spawner, workshop_name, workshop)


c.KubeSpawner.pre_spawn_hook = cadet_pre_spawn_hook
