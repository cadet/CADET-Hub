"""CADET-Hub user management: one page with tabs, a JupyterHub service in its own pod.

https://<hub>/services/user-management/ (templates/user-management.yaml). Tabs:
- Groups: members of the groups one manages (status, last activity on the hub); add people who
  already have an account, remove people from a group
- Invite / Pending invitations: app.py
- Manage accounts (admins only): all accounts with a filter; lock, unlock, delete

Who manages which groups: admins every project group (adminsManageAll), group leaders the groups
listed for them (groupLeaders); see CadetHandler.rights in app.py.

Lock: Keycloak login off, Keycloak sessions ended, the hub user removed (this stops the server and
ends hub sessions). Unlock turns the login back on; the hub user is created again at the next
login, with the same home folder. Delete: Keycloak account and hub user removed.

Home folders are never deleted here (cadetHub.deleteHomeWithUser: false); the delete page shows how
to delete one by hand. Accounts in the admin groups (protectedGroups) and one's own account cannot be
locked or deleted here, and the admin groups cannot be edited here: use Keycloak for those.
"""

import json
import logging
import os
import re
import signal
from urllib.parse import quote

from app import EMAIL_RE, TEMPLATES as INVITE_TEMPLATES
from app import (
    CadetHandler,
    FormHandler,
    Keycloak,
    PendingHandler,
    PreviewHandler,
    ResendHandler,
    SendHandler,
)
from jupyterhub.services.auth import HubOAuthCallbackHandler
from jupyterhub.utils import url_path_join
from tornado import ioloop, template, web
from tornado.httpserver import HTTPServer

log = logging.getLogger("cadet-users")


TEMPLATES = {
    **INVITE_TEMPLATES,
    "base.html": """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>User management · CADET-Hub</title>
<style>{% raw style %}
.info { border: 1px solid var(--line); border-left: 4px solid var(--warn); border-radius: 6px; padding: .6rem .9rem; margin: 1rem 0; }
.danger-box { border: 2px solid var(--bad); border-radius: 6px; padding: .6rem .9rem; margin: 1rem 0; background: color-mix(in srgb, var(--bad) 8%, var(--bg)); }
.danger-box strong.title { color: var(--bad); }
pre { white-space: pre-wrap; word-break: break-all; overflow-x: auto; background: color-mix(in srgb, var(--fg) 6%, var(--bg)); padding: .5rem; border-radius: 4px; font-size: 13px; }
.inline { display: inline; } button.danger { background: var(--bad); } button.plain { background: transparent; color: var(--accent); border: 1px solid var(--line); }
nav.tabs { max-width: 64rem; margin: 0 auto; padding: 0 16px; display: flex; gap: .25rem; flex-wrap: wrap; border-bottom: 1px solid var(--line); }
nav.tabs a { padding: .5rem .8rem; color: var(--fg); text-decoration: none; border-bottom: 2px solid transparent; }
nav.tabs a.active { border-bottom-color: var(--accent); color: var(--accent); font-weight: 600; }
input[type=search] { color: var(--fg); background: var(--bg); border: 1px solid var(--line); border-radius: 6px; padding: .4rem; width: 20rem; max-width: 100%; }
</style></head><body>
<header><strong>CADET-Hub · User management</strong><a href="/hub/home">Back to the hub</a><span class="who">{{ user }}</span></header>
<nav class="tabs">{% for key, label, href in [("groups", "Groups", ""), ("invite", "Invite", "invite"), ("pending", "Pending invitations", "pending")] + ([("people", "Manage accounts", "people")] if is_admin else []) %}<a href="{{ prefix }}{{ href }}" class="{{ 'active' if tab == key else '' }}">{{ label }}</a>{% end %}</nav>
<main>{% if message %}<p class="{{ message_cls }}">{{ message }}</p>{% end %}{% block main %}{% end %}</main>
<script>
// Live filter: rows (tr[data-row]) not containing the typed text are hidden; group headings and
// tables without matches stay visible, so it is clear where nothing matched.
document.querySelectorAll("input[data-filter]").forEach(function (input) {
  input.addEventListener("input", function () {
    var q = input.value.trim().toLowerCase();
    document.querySelectorAll("tr[data-row]").forEach(function (row) {
      row.hidden = q !== "" && row.textContent.toLowerCase().indexOf(q) === -1;
    });
  });
});
</script></body></html>""",
    "groups.html": """{% extends "base.html" %}{% block main %}
<h1>Groups</h1>
{% if is_admin %}<div class="info"><strong>Servers:</strong> to start, stop or open someone's server (their JupyterLab environment), use the <a href="/hub/admin">hub's admin page</a>.</div>{% else %}<p class="muted">To stop or restart someone's server, ask a CADET-Hub administrator.</p>{% end %}
{% if not groups %}<p class="bad">You do not manage any group. Ask a CADET-Hub administrator.</p>{% else %}
{% if len(groups) > 1 %}<form method="get" action="{{ prefix }}groups" class="group-pick">
<label class="field" for="pick">Group</label>
<select id="pick" name="group" onchange="this.form.submit()">{% for g in groups %}<option{% if g == group %} selected{% end %}>{{ g }}</option>{% end %}</select>
<noscript><button class="small" type="submit">Show</button></noscript>
<span class="muted">{{ len(groups) }} groups you manage</span></form>{% end %}
<h2><code>{{ group }}</code> <span class="muted">({{ len(members) }} member{{ "s" if len(members) != 1 else "" }})</span></h2>
{% if members %}<p><input type="search" data-filter placeholder="Filter members: username, name or e-mail" aria-label="Filter members"></p>
<div class="scroll"><table>
<tr><th>Username</th><th>Name</th><th>E-mail</th><th>Status</th><th>Last active on the hub</th><th></th></tr>
{% for m in members %}<tr data-row>
<td><code>{{ m["username"] }}</code></td><td>{{ m.get("firstName", "") }} {{ m.get("lastName", "") }}</td><td>{{ m.get("email", "") }}</td>
<td class="{{ m['status_cls'] }}">{{ m["status"] }}</td><td>{{ m["last_activity"] }}</td>
<td><form class="inline" method="post" action="{{ prefix }}group/remove">{% raw xsrf_form_html() %}<input type="hidden" name="group" value="{{ group }}"><input type="hidden" name="username" value="{{ m['username'] }}"><button class="small plain" type="submit">Remove from group</button></form></td>
</tr>{% end %}</table></div>{% else %}<p class="muted">No members.</p>{% end %}
<form method="post" action="{{ prefix }}group/add">{% raw xsrf_form_html() %}<input type="hidden" name="group" value="{{ group }}">
<label class="field" for="add">Add people who already have an account to <code>{{ group }}</code> (usernames or e-mail addresses, separated by commas or lines)</label>
<textarea id="add" name="people" style="min-height:3rem"></textarea>
<p><button class="small" type="submit">Add to {{ group }}</button> <span class="muted">No account yet? Use <a href="{{ prefix }}invite">Invite</a>.</span></p></form>
<p class="muted">Removing someone from a group takes effect at their next login (or when an admin stops their server). The account itself stays.</p>
{% end %}
{% end %}""",
    "people.html": """{% extends "base.html" %}{% block main %}
<h1>Manage accounts</h1>
<p><input type="search" data-filter placeholder="Filter: username, name, e-mail or group" aria-label="Filter accounts"></p>
{% if truncated or q %}<form method="get" action="{{ prefix }}people"><input type="search" name="q" value="{{ q }}" placeholder="Search all accounts in Keycloak"> <button class="small" type="submit">Search</button>{% if q %} <a href="{{ prefix }}people">Show all</a>{% end %}</form>{% end %}
{% if is_admin %}<div class="info"><strong>Servers:</strong> to start, stop or open someone's server (their JupyterLab environment), use the <a href="/hub/admin">hub's admin page</a>.</div>{% else %}<p class="muted">To stop or restart someone's server, ask a CADET-Hub administrator.</p>{% end %}

{% if not people %}<p class="muted">{{ "No accounts match." if q else "No accounts yet." }}</p>{% else %}
<p class="muted">{{ len(people) }} account{{ "s" if len(people) != 1 else "" }}{% if truncated %} (only the first ones; use the search above to find others){% end %}.</p>
<div class="scroll"><table>
<tr><th>Username</th><th>Name</th><th>E-mail</th><th>Groups</th><th>Status</th><th>Last active on the hub</th><th></th></tr>
{% for p in people %}<tr data-row>
<td><code>{{ p["username"] }}</code></td><td>{{ p.get("firstName", "") }} {{ p.get("lastName", "") }}</td><td>{{ p.get("email", "") }}</td>
<td>{{ ", ".join(p["groups"]) }}</td><td class="{{ p['status_cls'] }}">{{ p["status"] }}</td><td>{{ p["last_activity"] }}</td>
<td>{% if p["protected"] %}<span class="muted">{{ p["protected"] }}</span>{% else %}
<form class="inline" method="post" action="{{ prefix }}{{ 'unlock' if p['locked'] else 'lock' }}">{% raw xsrf_form_html() %}<input type="hidden" name="username" value="{{ p['username'] }}"><input type="hidden" name="q" value="{{ q }}"><button class="small plain" type="submit">{{ "Unlock" if p["locked"] else "Lock" }}</button></form>
<a href="{{ prefix }}delete?username={{ url_escape(p['username']) }}">Delete…</a>{% end %}</td>
</tr>{% end %}</table></div>{% end %}
<div class="info"><strong>Lock</strong> turns the login off and stops the person's server; nothing is deleted. <strong>Unlock</strong> turns it back on, with the same home folder.<br>
<strong>Delete</strong> (asks for confirmation) removes the Keycloak account and the hub user.</div>
<div class="danger-box"><strong class="title">Deleting an account here does NOT delete its home folder.</strong>
An administrator with cluster access can delete a home folder (as <code>cadet</code> on IBT089). Home folders are named <code>claim-</code> plus the username, with dots and other characters as <code>-</code> and often a short code at the end:
<pre>kubectl -n cadet-hub get pvc
kubectl -n cadet-hub delete pvc &lt;NAME from the list&gt;</pre>
Delete the account here first, and the home folder only if its data is no longer needed. <strong class="title">This cannot be undone</strong> (there is no backup of home folders yet).</div>
{% end %}""",
    "delete.html": """{% extends "base.html" %}{% block main %}
<h1>Delete the account <code>{{ person["username"] }}</code></h1>
<p>{{ person.get("firstName", "") }} {{ person.get("lastName", "") }} · {{ person.get("email", "") }} · groups: {{ ", ".join(groups) or "none" }}</p>
<p>This stops the person's server, removes their hub user and deletes their Keycloak account. They can no longer log in. Inviting the same address again creates a new account.</p>
<div class="danger-box"><strong class="title">Deleting an account here does NOT delete its home folder.</strong>
An administrator with cluster access can delete it afterwards (as <code>cadet</code> on IBT089):
<pre>kubectl -n cadet-hub get pvc | grep claim-{{ pvc_grep }}
kubectl -n cadet-hub delete pvc &lt;NAME from the first command&gt;</pre>
Delete the account here first, and the home folder only if its data is no longer needed. <strong class="title">This cannot be undone</strong> (there is no backup of home folders yet).</div>
<form method="post" action="{{ prefix }}delete">{% raw xsrf_form_html() %}<input type="hidden" name="username" value="{{ person['username'] }}">
<label class="field" for="confirm">Type the username to confirm</label><input type="text" id="confirm" name="confirm" autocomplete="off" required>
<p><button class="danger" type="submit">Delete the account</button> <a href="{{ prefix }}people?q={{ url_escape(person['username']) }}">Cancel</a></p></form>
{% end %}""",
}


def _status(person):
    """Invited = an open step from the invitation (verify e-mail, set password). Accounts created
    by hand in Keycloak often have 'Email verified' off without any open step: they are active."""
    if not person.get("enabled", True):
        return "locked", "bad"
    if set(person.get("requiredActions") or []) & {"VERIFY_EMAIL", "UPDATE_PASSWORD"}:
        return "invited, not yet accepted", "warn"
    if not person.get("emailVerified"):
        return "active (e-mail not verified)", "ok"
    return "active", "ok"


def _pvc_grep(person):
    """Start of the home folder's volume name: KubeSpawner writes dots and other characters as
    '-' (and often appends a short code), e.g. t.person -> claim-t-person---1a2b3c4d."""
    return re.sub(r"[^a-z0-9]+", "-", person["username"].lower()).strip("-")


class UsersHandler(CadetHandler):
    async def last_activity(self):
        """Hub username -> last activity, from the hub's user list."""
        users, offset = [], 0
        while True:  # the hub answers at most api_page_max_limit (200) users per request
            page = await self.hub("GET", f"users?offset={offset}&limit=200", paginated=True)
            users += page.get("items", [])
            following = (page.get("_pagination") or {}).get("next")
            if not following:
                break
            offset = following["offset"]
        return {u["name"]: (u.get("last_activity") or "")[:16].replace("T", " ") for u in users}

    async def groups_page(self, group=None, message="", message_cls="ok"):
        """One group at a time (chosen in a dropdown); only its members are loaded."""
        _, managed = await self.rights()
        managed = sorted(managed)
        group = group if group in managed else (managed[0] if managed else None)
        members = []
        if group:
            activity = await self.last_activity()
            group_id = await self.keycloak.group_id(group)
            members = await self.keycloak.members(group_id) if group_id else []
            for m in members:
                m["status"], m["status_cls"] = _status(m)
                m["last_activity"] = activity.get(m["username"], "") or "never"
        members.sort(key=lambda m: m["username"])
        await self.page(
            "groups.html", "groups", message, message_cls,
            groups=managed, group=group, members=members,
        )

    async def require_admin(self):
        is_admin, _ = await self.rights()
        if not is_admin:
            raise web.HTTPError(403, "Only CADET-Hub administrators may do this")

    async def person(self, username):
        person = await self.keycloak.user_by_username(username)
        if not person:
            raise web.HTTPError(404, f"No account {username!r}")
        return person

    async def protection(self, person, groups):
        """Why this account may not be locked or deleted here, or ''."""
        if person["username"] == self.current_user["name"]:
            return "your own account"
        if groups & set(self.cfg["protectedGroups"]):
            return "administrator: use Keycloak"
        return ""


class GroupsHandler(UsersHandler):
    @web.authenticated
    async def get(self):
        await self.groups_page(self.get_query_argument("group", None))


class GroupAddHandler(UsersHandler):
    @web.authenticated
    async def post(self):
        group = await self.checked_group()
        group_id = await self.keycloak.group_id(group)
        added, missing = [], []
        text = self.get_body_argument("people", "")
        for item in [p.strip() for p in text.replace(";", ",").replace("\n", ",").split(",")]:
            if not item:
                continue
            if EMAIL_RE.match(item):
                found = await self.keycloak.user_by_email(item)
            else:
                found = await self.keycloak.user_by_username(item.lower())
            if not found:
                missing.append(item)
                continue
            await self.keycloak.add_to_group(found["id"], group_id)
            added.append(found["username"])
            log.info(f"{self.current_user['name']} added {found['username']} to {group}")
        message = f"Added to {group}: {', '.join(added) or 'nobody'}."
        if missing:
            message += f" No account found for: {', '.join(missing)} (use the Invite tab)."
        await self.groups_page(group, message, "warn" if missing else "ok")


class GroupRemoveHandler(UsersHandler):
    @web.authenticated
    async def post(self):
        group = await self.checked_group()
        person = await self.person(self.get_body_argument("username", ""))
        group_id = await self.keycloak.group_id(group)
        await self.keycloak.call("DELETE", f"/users/{person['id']}/groups/{group_id}")
        log.info(f"{self.current_user['name']} removed {person['username']} from {group}")
        await self.groups_page(group, f"{person['username']} removed from {group}.")


class PeopleHandler(UsersHandler):
    MAX_LISTED = 300

    async def people_page(self, q, message="", message_cls="ok"):
        """Manage accounts: all accounts (sorted by username), or those matching the search."""
        activity = await self.last_activity()
        params = {"max": str(self.MAX_LISTED + 1), "briefRepresentation": "false"}
        if q:
            params["search"] = q
        found = await self.keycloak.get_json("/users", **params)
        truncated = len(found) > self.MAX_LISTED
        people = []
        for p in sorted(found[: self.MAX_LISTED], key=lambda p: p["username"]):
            if p["username"].startswith("service-account-"):
                continue  # Keycloak's technical account of the page's own client
            groups = await self.keycloak.user_group_names(p["id"])
            p["groups"] = sorted(groups)
            p["status"], p["status_cls"] = _status(p)
            p["locked"] = not p.get("enabled", True)
            p["last_activity"] = activity.get(p["username"], "") or "never"
            p["protected"] = await self.protection(p, groups)
            people.append(p)
        await self.page(
            "people.html", "people", message, message_cls, q=q, people=people, truncated=truncated
        )

    @web.authenticated
    async def get(self):
        await self.require_admin()
        await self.people_page(self.get_argument("q", "").strip())


class LockHandler(PeopleHandler):
    lock = True

    @web.authenticated
    async def post(self):
        await self.require_admin()
        person = await self.person(self.get_body_argument("username", ""))
        groups = await self.keycloak.user_group_names(person["id"])
        reason = await self.protection(person, groups)
        if reason:
            raise web.HTTPError(403, f"Cannot change {person['username']}: {reason}")
        full = await self.keycloak.get_json(f"/users/{person['id']}")
        full["enabled"] = not self.lock
        await self.keycloak.call("PUT", f"/users/{person['id']}", body=full)
        if self.lock:
            await self.keycloak.call("POST", f"/users/{person['id']}/logout")
            # Removing the hub user stops the server and ends hub sessions; home folder stays
            await self.hub("DELETE", f"users/{quote(person['username'], safe='')}", ok=(204, 404))
        verb = "locked" if self.lock else "unlocked"
        log.info(f"{self.current_user['name']} {verb} {person['username']}")
        await self.people_page(self.get_body_argument("q", ""), f"{person['username']} {verb}.")


class UnlockHandler(LockHandler):
    lock = False


class DeleteHandler(PeopleHandler):
    async def _checked(self, username):
        person = await self.person(username)
        groups = await self.keycloak.user_group_names(person["id"])
        reason = await self.protection(person, groups)
        if reason:
            raise web.HTTPError(403, f"Cannot delete {person['username']}: {reason}")
        return person, sorted(groups)

    @web.authenticated
    async def get(self):
        await self.require_admin()
        person, groups = await self._checked(self.get_argument("username", ""))
        await self.page(
            "delete.html", "people", person=person, groups=groups, pvc_grep=_pvc_grep(person)
        )

    @web.authenticated
    async def post(self):
        await self.require_admin()
        person, groups = await self._checked(self.get_body_argument("username", ""))
        if self.get_body_argument("confirm", "").strip() != person["username"]:
            await self.page(
                "delete.html",
                "people",
                "The username did not match; nothing was deleted.",
                "bad",
                person=person,
                groups=groups,
                pvc_grep=_pvc_grep(person),
            )
            return
        # Keycloak first, so the person cannot log in again in between
        await self.keycloak.call("POST", f"/users/{person['id']}/logout")
        await self.keycloak.call("DELETE", f"/users/{person['id']}")
        await self.hub("DELETE", f"users/{quote(person['username'], safe='')}", ok=(204, 404))
        log.info(f"{self.current_user['name']} deleted the account {person['username']}")
        await self.people_page(
            "",
            f"The account {person['username']} was deleted. Its home folder is still on the cluster.",
        )


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with open(os.environ.get("CADET_INVITE_CONFIG", "/srv/cadet-invite/config.json")) as f:
        cfg = json.load(f)
    prefix = os.environ.get("JUPYTERHUB_SERVICE_PREFIX", "/services/user-management/")
    keycloak = Keycloak(
        cfg["keycloakUrl"], cfg["realm"], cfg["clientId"], os.environ["CADET_INVITE_CLIENT_SECRET"]
    )
    routes = [
        ("", GroupsHandler),
        ("group/add", GroupAddHandler),
        ("group/remove", GroupRemoveHandler),
        ("invite", FormHandler),
        ("invite/preview", PreviewHandler),
        ("invite/send", SendHandler),
        ("pending", PendingHandler),
        ("resend", ResendHandler),
        ("people", PeopleHandler),
        ("lock", LockHandler),
        ("unlock", UnlockHandler),
        ("delete", DeleteHandler),
        ("oauth_callback", HubOAuthCallbackHandler),
    ]
    app = web.Application(
        [(url_path_join(prefix, path) if path else prefix, handler) for path, handler in routes],
        cookie_secret=os.urandom(32),
        xsrf_cookies=True,
        template_loader=template.DictLoader(TEMPLATES),
        prefix=prefix,
        cadet_config=cfg,
        keycloak=keycloak,
        hub_api={
            "url": os.environ["JUPYTERHUB_API_URL"],
            "token": os.environ["JUPYTERHUB_API_TOKEN"],
        },
    )
    HTTPServer(app, xheaders=True).listen(int(os.environ.get("CADET_INVITE_PORT", "8000")))
    log.info(f"CADET-Hub user management at {prefix}")
    # As the container's main process (PID 1), Python ignores SIGTERM unless handled, and
    # Kubernetes would wait 30 s before killing the pod on every restart.
    loop = ioloop.IOLoop.current()
    signal.signal(signal.SIGTERM, lambda *_: loop.add_callback_from_signal(loop.stop))
    loop.start()


if __name__ == "__main__":
    main()
