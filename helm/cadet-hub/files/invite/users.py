"""CADET-Hub user management page: group members, and (admins) locking and deleting accounts.

A JupyterHub service (https://<hub>/services/user-management/) in its own pod
(templates/user-management.yaml). It shares the Keycloak client and the helpers of the invitation
page (app.py, same folder).

Group leaders (cadetHub.invite.inviters) and admins (adminsInviteEverywhere):
- see the members of the groups they manage: status, last activity on the hub
- add people who already have an account (username or e-mail), remove people from the group

Admins in addition:
- search all accounts
- lock an account: Keycloak login off, Keycloak sessions ended, the hub user removed (this stops
  the server and ends hub sessions). Unlocking turns the login back on; the hub user is created
  again at the next login, with the same home folder.
- delete an account: Keycloak account and hub user removed.

Home folders are never deleted here (cadetHub.deleteHomeWithUser: false); the page shows how to
delete one by hand. Accounts in the admin groups (protectedGroups) and the own account cannot be
locked or deleted here, and the admin groups cannot be edited here: use Keycloak for those.
"""

import json
import logging
import os
import signal
import time
from urllib.parse import quote

from app import EMAIL_RE, STYLE, Keycloak, KeycloakError
from jupyterhub.services.auth import HubOAuthCallbackHandler, HubOAuthenticated
from jupyterhub.utils import url_path_join
from tornado import httpclient, ioloop, template, web
from tornado.httpserver import HTTPServer

log = logging.getLogger("cadet-users")


class HubError(KeycloakError):
    def __init__(self, code, body):
        Exception.__init__(self, f"The hub answered {code}: {body[:300]!r}")
        self.code = code


TEMPLATES = {
    "base.html": """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>User management · CADET-Hub</title>
<style>{% raw style %}
.info { border: 1px solid var(--line); border-left: 4px solid var(--warn); border-radius: 6px; padding: .6rem .9rem; margin: 1rem 0; }
.inline { display: inline; } button.danger { background: var(--bad); } button.plain { background: transparent; color: var(--accent); border: 1px solid var(--line); }
input[type=search] { color: var(--fg); background: var(--bg); border: 1px solid var(--line); border-radius: 6px; padding: .4rem; width: 20rem; max-width: 100%; }
</style></head><body>
<header><strong>CADET-Hub</strong><a href="{{ prefix }}">Groups</a>{% if is_admin %}<a href="{{ prefix }}people">All accounts</a>{% end %}<a href="/services/invite/">Invite people</a><a href="/hub/home">Back to the hub</a><span class="who">{{ user }}</span></header>
<main>{% if message %}<p class="{{ message_cls }}">{{ message }}</p>{% end %}{% block main %}{% end %}</main></body></html>""",
    "groups.html": """{% extends "base.html" %}{% block main %}
<h1>User management</h1>
{% if not groups %}<p class="bad">You do not manage any group. Ask a CADET-Hub administrator.</p>{% end %}
{% for g, members in groups %}
<h2><code>{{ g }}</code> <span class="muted">({{ len(members) }})</span></h2>
{% if members %}<div class="scroll"><table>
<tr><th>Username</th><th>Name</th><th>E-mail</th><th>Status</th><th>Last active on the hub</th><th></th></tr>
{% for m in members %}<tr>
<td><code>{{ m["username"] }}</code></td><td>{{ m.get("firstName", "") }} {{ m.get("lastName", "") }}</td><td>{{ m.get("email", "") }}</td>
<td class="{{ m['status_cls'] }}">{{ m["status"] }}</td><td>{{ m["last_activity"] }}</td>
<td><form class="inline" method="post" action="{{ prefix }}group/remove">{% raw xsrf_form_html() %}<input type="hidden" name="group" value="{{ g }}"><input type="hidden" name="username" value="{{ m['username'] }}"><button class="small plain" type="submit">Remove from group</button></form></td>
</tr>{% end %}</table></div>{% else %}<p class="muted">No members.</p>{% end %}
<form method="post" action="{{ prefix }}group/add">{% raw xsrf_form_html() %}<input type="hidden" name="group" value="{{ g }}">
<label class="field" for="add-{{ g }}">Add people who already have an account (usernames or e-mail addresses, separated by commas or lines)</label>
<textarea id="add-{{ g }}" name="people" style="min-height:3rem"></textarea>
<p><button class="small" type="submit">Add to {{ g }}</button> <span class="muted">No account yet? Use <a href="/services/invite/">Invite people</a>.</span></p></form>
{% end %}
<p class="muted">Removing someone from a group takes effect at their next login (or when an admin stops their server). The account itself stays.</p>
{% end %}""",
    "people.html": """{% extends "base.html" %}{% block main %}
<h1>All accounts</h1>
<form method="get" action="{{ prefix }}people"><input type="search" name="q" value="{{ q }}" placeholder="Username, name or e-mail"> <button class="small" type="submit">Search</button></form>
{% if q and not people %}<p class="muted">No accounts found.</p>{% end %}
{% if people %}<div class="scroll"><table>
<tr><th>Username</th><th>Name</th><th>E-mail</th><th>Groups</th><th>Status</th><th>Last active on the hub</th><th></th></tr>
{% for p in people %}<tr>
<td><code>{{ p["username"] }}</code></td><td>{{ p.get("firstName", "") }} {{ p.get("lastName", "") }}</td><td>{{ p.get("email", "") }}</td>
<td>{{ ", ".join(p["groups"]) }}</td><td class="{{ p['status_cls'] }}">{{ p["status"] }}</td><td>{{ p["last_activity"] }}</td>
<td>{% if p["protected"] %}<span class="muted">{{ p["protected"] }}</span>{% else %}
<form class="inline" method="post" action="{{ prefix }}{{ 'unlock' if p['locked'] else 'lock' }}">{% raw xsrf_form_html() %}<input type="hidden" name="username" value="{{ p['username'] }}"><input type="hidden" name="q" value="{{ q }}"><button class="small plain" type="submit">{{ "Unlock" if p["locked"] else "Lock" }}</button></form>
<a href="{{ prefix }}delete?username={{ url_escape(p['username']) }}">Delete…</a>{% end %}</td>
</tr>{% end %}</table></div>{% end %}
<div class="info"><strong>Lock</strong> turns the login off and stops the person's server; nothing is deleted, <strong>Unlock</strong> turns it back on (same home folder).
<strong>Delete</strong> removes the account; the home folder stays (see the delete page).</div>
{% end %}""",
    "delete.html": """{% extends "base.html" %}{% block main %}
<h1>Delete the account <code>{{ person["username"] }}</code></h1>
<p>{{ person.get("firstName", "") }} {{ person.get("lastName", "") }} · {{ person.get("email", "") }} · groups: {{ ", ".join(groups) or "none" }}</p>
<p>This stops the person's server, removes their hub user and deletes their Keycloak account. They can no longer log in. Inviting the same address again creates a new account.</p>
<div class="info"><strong>The home folder is not deleted.</strong> It stays on the cluster, so its data can still be handed over or archived.
To delete it, an administrator with cluster access runs (as <code>cadet</code> on IBT089):
<pre>kubectl -n cadet-hub get pvc -o custom-columns=NAME:.metadata.name,USER:.metadata.annotations.hub\\.jupyter\\.org/username | grep -F '{{ person["username"] }}'
kubectl -n cadet-hub delete pvc &lt;NAME from the first command&gt;</pre>
<strong class="bad">Deleting a home folder cannot be undone.</strong> There is no backup of home folders on the cluster yet.</div>
<form method="post" action="{{ prefix }}delete">{% raw xsrf_form_html() %}<input type="hidden" name="username" value="{{ person['username'] }}">
<label class="field" for="confirm">Type the username to confirm</label><input type="text" id="confirm" name="confirm" autocomplete="off" required>
<p><button class="danger" type="submit">Delete the account</button> <a href="{{ prefix }}people?q={{ url_escape(person['username']) }}">Cancel</a></p></form>
{% end %}""",
}


def _date(timestamp):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp)) if timestamp else ""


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


class UsersHandler(HubOAuthenticated, web.RequestHandler):
    @property
    def cfg(self):
        return self.settings["cadet_config"]

    @property
    def keycloak(self):
        return self.settings["keycloak"]

    async def hub(self, method, path, ok=(200, 201, 202, 204), paginated=False):
        """Call the hub API with the page's own token."""
        hub = self.settings["hub_api"]
        headers = {"Authorization": f"token {hub['token']}"}
        if paginated:
            headers["Accept"] = "application/jupyterhub-pagination+json"
        response = await httpclient.AsyncHTTPClient().fetch(
            url_path_join(hub["url"], path), method=method, headers=headers, raise_error=False
        )
        if response.code not in ok:
            raise HubError(response.code, (response.body or b"").decode(errors="replace"))
        return json.loads(response.body) if response.body else None

    async def my_groups(self):
        model = await self.hub("GET", f"users/{quote(self.current_user['name'], safe='')}")
        return set(model.get("groups") or [])

    async def rights(self):
        """(is_admin, groups the current user manages)."""
        mine = await self.my_groups()
        is_admin = self.cfg["adminGroup"] in mine
        managed = set()
        if self.cfg["adminsInviteEverywhere"] and is_admin:
            managed.update(self.cfg["projectGroups"])
        for target, leaders in (self.cfg["inviters"] or {}).items():
            if mine & set(leaders or []):
                managed.add(target)
        return is_admin, sorted(managed - set(self.cfg["protectedGroups"]))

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

    def page(self, name, is_admin, message="", message_cls="ok", **kwargs):
        self.render(
            name,
            prefix=self.settings["prefix"],
            user=self.current_user["name"],
            is_admin=is_admin,
            style=STYLE,
            message=message,
            message_cls=message_cls,
            **kwargs,
        )

    async def groups_page(self, message="", message_cls="ok"):
        is_admin, managed = await self.rights()
        activity = await self.last_activity()
        groups = []
        for group in managed:
            group_id = await self.keycloak.group_id(group)
            members = await self.keycloak.members(group_id) if group_id else []
            for m in members:
                m["status"], m["status_cls"] = _status(m)
                m["last_activity"] = activity.get(m["username"], "") or "never"
            groups.append((group, sorted(members, key=lambda m: m["username"])))
        self.page("groups.html", is_admin, message, message_cls, groups=groups)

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
        await self.groups_page()


class GroupAddHandler(UsersHandler):
    @web.authenticated
    async def post(self):
        _, managed = await self.rights()
        group = self.get_body_argument("group", "")
        if group not in managed:
            raise web.HTTPError(403, f"You do not manage the group {group!r}")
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
            message += f" No account found for: {', '.join(missing)} (use Invite people)."
        await self.groups_page(message, "warn" if missing else "ok")


class GroupRemoveHandler(UsersHandler):
    @web.authenticated
    async def post(self):
        _, managed = await self.rights()
        group = self.get_body_argument("group", "")
        if group not in managed:
            raise web.HTTPError(403, f"You do not manage the group {group!r}")
        person = await self.person(self.get_body_argument("username", ""))
        group_id = await self.keycloak.group_id(group)
        await self.keycloak.call("DELETE", f"/users/{person['id']}/groups/{group_id}")
        log.info(f"{self.current_user['name']} removed {person['username']} from {group}")
        await self.groups_page(f"{person['username']} removed from {group}.")


class PeopleHandler(UsersHandler):
    async def people_page(self, q, message="", message_cls="ok"):
        people = []
        if q:
            activity = await self.last_activity()
            found = await self.keycloak.get_json(
                "/users", search=q, max="100", briefRepresentation="false"
            )
            for p in found:
                groups = await self.keycloak.user_group_names(p["id"])
                p["groups"] = sorted(groups)
                p["status"], p["status_cls"] = _status(p)
                p["locked"] = not p.get("enabled", True)
                p["last_activity"] = activity.get(p["username"], "") or "never"
                p["protected"] = await self.protection(p, groups)
                people.append(p)
        self.page("people.html", True, message, message_cls, q=q, people=people)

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
        name = quote(person["username"], safe="")
        if self.lock:
            await self.keycloak.call("POST", f"/users/{person['id']}/logout")
            # Removing the hub user stops the server and ends hub sessions; home folder stays
            await self.hub("DELETE", f"users/{name}", ok=(204, 404))
        verb = "locked" if self.lock else "unlocked"
        log.info(f"{self.current_user['name']} {verb} {person['username']}")
        await self.people_page(
            self.get_body_argument("q", person["username"]), f"{person['username']} {verb}."
        )


class UnlockHandler(LockHandler):
    lock = False


class DeleteHandler(PeopleHandler):
    @web.authenticated
    async def get(self):
        await self.require_admin()
        person = await self.person(self.get_argument("username", ""))
        groups = await self.keycloak.user_group_names(person["id"])
        reason = await self.protection(person, groups)
        if reason:
            raise web.HTTPError(403, f"Cannot delete {person['username']}: {reason}")
        self.page("delete.html", True, person=person, groups=sorted(groups))

    @web.authenticated
    async def post(self):
        await self.require_admin()
        person = await self.person(self.get_body_argument("username", ""))
        groups = await self.keycloak.user_group_names(person["id"])
        reason = await self.protection(person, groups)
        if reason:
            raise web.HTTPError(403, f"Cannot delete {person['username']}: {reason}")
        if self.get_body_argument("confirm", "").strip() != person["username"]:
            self.page(
                "delete.html",
                True,
                "The username did not match; nothing was deleted.",
                "bad",
                person=person,
                groups=sorted(groups),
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
    app = web.Application(
        [
            (prefix, GroupsHandler),
            (url_path_join(prefix, "group/add"), GroupAddHandler),
            (url_path_join(prefix, "group/remove"), GroupRemoveHandler),
            (url_path_join(prefix, "people"), PeopleHandler),
            (url_path_join(prefix, "lock"), LockHandler),
            (url_path_join(prefix, "unlock"), UnlockHandler),
            (url_path_join(prefix, "delete"), DeleteHandler),
            (url_path_join(prefix, "oauth_callback"), HubOAuthCallbackHandler),
        ],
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
    loop = ioloop.IOLoop.current()
    signal.signal(signal.SIGTERM, lambda *_: loop.add_callback_from_signal(loop.stop))
    loop.start()


if __name__ == "__main__":
    main()
