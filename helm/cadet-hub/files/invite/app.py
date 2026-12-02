"""CADET-Hub user management, part 1: inviting people, and what all its pages share.

Served by users.py (the JupyterHub service at https://<hub>/services/user-management/, own pod,
templates/user-management.yaml); this module has no server of its own. It contains
- reading lists of people (pasted text, CSV, Outlook address lists) and suggesting usernames
- the Keycloak admin API client (Keycloak client cadet-hub-invite, client credentials)
- CadetHandler: configuration, hub API, rights, the page frame, used by all pages
- the tabs "Invite" and "Pending invitations"

Inviting: for each person, an account without a password is created in Keycloak and added to the
chosen group, and Keycloak sends an e-mail with a link to verify the address and set a password.
People who already have an account are only added to the group.

Keycloak allows the client to manage users; what someone may do is checked here:
- the group must be one they manage (config.json: groupLeaders, adminsManageAll)
- the admin groups (protectedGroups) are never managed here
- existing accounts are only added to groups when inviting, never changed otherwise
"""

import csv
import json
import logging
import re
import time
import unicodedata
from urllib.parse import quote, urlencode

from jupyterhub.services.auth import HubOAuthenticated
from jupyterhub.utils import url_path_join
from tornado import httpclient, web

log = logging.getLogger("cadet-invite")

MAX_ROWS = 200
EMAIL_RE = re.compile(r"^[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+$")
USERNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?$")
ACTIONS = ["VERIFY_EMAIL", "UPDATE_PASSWORD"]
UMLAUTS = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}
HEADER_WORDS = {
    "email": ("mail",),
    "first": ("first", "vorname", "given"),
    "last": ("last", "nachname", "surname", "family"),
    "username": ("user", "login", "benutzer"),
}


## Reading lists (no network, tested on their own)


def _slug(text):
    text = text.strip().lower()
    for umlaut, replacement in UMLAUTS.items():
        text = text.replace(umlaut, replacement)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def _dotted_slug(text):
    """Like _slug, but keeps dots: 'Anna.Müller' -> 'anna.mueller'."""
    return ".".join(p for p in (_slug(part) for part in text.split(".")) if p)


def suggest_username(email, first="", last=""):
    """The whole address, '@' as a dot and without the domain ending, so it is practically unique:
    hannah@lanzrath.de -> hannah.lanzrath, h.lanzrath@fz-juelich.de -> h.lanzrath.fz-juelich.

    The username is fixed when the account is created; the e-mail address can change later.
    (first and last are not used; kept so the call sites stay simple.)
    """
    local, _, domain = email.strip().lower().rpartition("@")
    labels = [label for label in domain.split(".") if label]
    if len(labels) > 1:
        labels = labels[:-1]  # without .de, .com, ...
    name = ".".join(p for p in (_dotted_slug(local), _dotted_slug(".".join(labels))) if p)
    return name[:64].strip(".-_") or "user"


def unique_username(base, taken):
    name, number = base, 2
    while name in taken:
        name, number = f"{base}{number}", number + 1
    return name


def _split_name(name):
    """'Berger, Anna' or 'Anna Berger' -> ('Anna', 'Berger')."""
    name = name.strip().strip('"').strip()
    if "," in name:
        last, first = name.split(",", 1)
        return first.strip(), last.strip()
    words = name.split()
    if len(words) >= 2:
        return " ".join(words[:-1]), words[-1]
    return "", ""


def parse_entries(text):
    """People from pasted text or a CSV file.

    Understands
    - e-mail lists as copied from Outlook: 'Berger, Anna <anna.berger@x.de>; Max Meier <m@y.de>'
    - tables (comma, semicolon or tab separated): e-mail, first name, last name, username, with or
      without a header line (any column order with a header)
    - plain e-mail addresses, one per line
    """
    text = (text or "").strip()
    if not text:
        return []
    if re.search(r"<[^<>\s]+@[^<>\s]+>", text):
        entries = []
        for name, email in re.findall(r"([^<>;\n]*)<([^<>\s]+@[^<>\s]+)>", text):
            first, last = _split_name(name.strip(" ,;"))
            entries.append({"email": email.strip(), "first": first, "last": last, "username": ""})
        return entries

    # Separator per line (lists are often pasted together from several sources)
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        delimiter = max(",;\t", key=line.count) if any(d in line for d in ",;\t") else ","
        rows.append([cell.strip() for cell in next(csv.reader([line], delimiter=delimiter))])
    columns = ["email", "first", "last", "username"]
    if rows and not any("@" in cell for cell in rows[0]):
        header = [cell.lower() for cell in rows[0]]
        mapped = []
        for cell in header:
            mapped.append(
                next(
                    (k for k, words in HEADER_WORDS.items() if any(w in cell for w in words)), None
                )
            )
        if "email" in mapped:
            columns, rows = mapped, rows[1:]
    entries = []
    for row in rows:
        entry = {"email": "", "first": "", "last": "", "username": ""}
        for key, cell in zip(columns, row):
            if key:
                entry[key] = cell
        if "@" not in entry["email"]:  # no header and e-mail not in the first column
            entry["email"] = next((cell for cell in row if "@" in cell), entry["email"])
        entries.append(entry)
    return entries


## Keycloak admin API


class KeycloakError(Exception):
    def __init__(self, code, body):
        super().__init__(f"Keycloak answered {code}: {body[:300]!r}")
        self.code = code


class Keycloak:
    def __init__(self, url, realm, client_id, client_secret):
        self.url, self.realm = url.rstrip("/"), realm
        self.client_id, self.client_secret = client_id, client_secret
        self.http = httpclient.AsyncHTTPClient()
        self._token, self._expires = None, 0.0

    async def _access_token(self):
        if self._token and time.time() < self._expires - 30:
            return self._token
        response = await self.http.fetch(
            f"{self.url}/realms/{self.realm}/protocol/openid-connect/token",
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=urlencode(
                {
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                }
            ),
        )
        data = json.loads(response.body)
        self._token, self._expires = data["access_token"], time.time() + data.get("expires_in", 60)
        return self._token

    async def call(self, method, path, body=None, params=None, ok=(200, 201, 204)):
        url = f"{self.url}/admin/realms/{self.realm}{path}"
        if params:
            url += "?" + urlencode(params)
        headers = {"Authorization": f"Bearer {await self._access_token()}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body)
        elif method in ("POST", "PUT"):
            body = ""
        response = await self.http.fetch(
            url,
            method=method,
            headers=headers,
            body=body,
            raise_error=False,
            allow_nonstandard_methods=True,
        )
        if response.code not in ok:
            raise KeycloakError(response.code, (response.body or b"").decode(errors="replace"))
        return response

    async def get_json(self, path, **params):
        return json.loads((await self.call("GET", path, params=params)).body)

    async def user_by_username(self, username):
        users = await self.get_json("/users", username=username, exact="true")
        return next((u for u in users if u["username"] == username), None)

    async def user_by_email(self, email):
        users = await self.get_json("/users", email=email, exact="true")
        return next((u for u in users if (u.get("email") or "").lower() == email.lower()), None)

    async def group_id(self, name):
        for group in await self.get_json("/groups", search=name, exact="true"):
            if group["name"] == name:
                return group["id"]
        return None

    async def create_user(self, entry):
        response = await self.call(
            "POST",
            "/users",
            body={
                "username": entry["username"],
                "email": entry["email"],
                "firstName": entry["first"],
                "lastName": entry["last"],
                "enabled": True,
                "emailVerified": False,
                "requiredActions": ACTIONS,
            },
            ok=(201,),
        )
        return response.headers["Location"].rstrip("/").rsplit("/", 1)[-1]

    async def add_to_group(self, user_id, group_id):
        await self.call("PUT", f"/users/{user_id}/groups/{group_id}")

    async def user_group_names(self, user_id):
        return {g["name"] for g in await self.get_json(f"/users/{user_id}/groups")}

    async def send_invitation(self, user_id, lifespan, client_id, redirect_uri):
        await self.call(
            "PUT",
            f"/users/{user_id}/execute-actions-email",
            body=ACTIONS,
            params={"lifespan": lifespan, "client_id": client_id, "redirect_uri": redirect_uri},
        )

    async def members(self, group_id):
        return await self.get_json(
            f"/groups/{group_id}/members", briefRepresentation="false", max="1000"
        )


## Pages

STYLE = """
:root { --fg:#1f2328; --muted:#59636e; --line:#d1d9e0; --bg:#fff; --accent:#0b5cad; --ok:#1a7f37; --warn:#9a6700; --bad:#cf222e; }
@media (prefers-color-scheme: dark) { :root { --fg:#e6edf3; --muted:#9198a1; --line:#3d444d; --bg:#0d1117; --accent:#4493f8; --ok:#3fb950; --warn:#d29922; --bad:#f85149; } }
body { font: 15px/1.5 system-ui, sans-serif; color: var(--fg); background: var(--bg); margin: 0; }
header, main { max-width: 64rem; margin: 0 auto; padding: 0 16px; }
header { display: flex; gap: 1.5rem; align-items: baseline; border-bottom: 1px solid var(--line); padding-top: 1rem; padding-bottom: .5rem; }
header strong { font-size: 1.1rem; } header a { color: var(--accent); text-decoration: none; } header .who { margin-left: auto; color: var(--muted); }
h1 { font-size: 1.4rem; } textarea { width: 100%; min-height: 10rem; font: 14px/1.4 ui-monospace, monospace; }
textarea, select, input[type=text] { color: var(--fg); background: var(--bg); border: 1px solid var(--line); border-radius: 6px; padding: .4rem; box-sizing: border-box; }
button { background: var(--accent); color: #fff; border: 0; border-radius: 6px; padding: .5rem 1rem; font-size: 15px; cursor: pointer; }
button.small { padding: .2rem .6rem; font-size: 13px; }
table { border-collapse: collapse; width: 100%; } th, td { text-align: left; padding: .35rem .5rem; border-bottom: 1px solid var(--line); vertical-align: top; }
.scroll { overflow-x: auto; } .muted { color: var(--muted); } .ok { color: var(--ok); } .warn { color: var(--warn); } .bad { color: var(--bad); }
label.field { display: block; margin: 1rem 0 .3rem; font-weight: 600; } code { font-size: 13px; }
.group-pick { display: flex; align-items: center; gap: .6rem; flex-wrap: wrap; margin: 1rem 0; } .group-pick label.field { display: inline; margin: 0; } .group-pick select { min-width: 14rem; }
"""

TEMPLATES = {
    "form.html": """{% extends "base.html" %}{% block main %}
<h1>Invite</h1>
{% if not groups %}<p class="bad">You do not manage any group, so you cannot invite anyone. Ask a CADET-Hub administrator.</p>{% else %}
<form method="post" action="{{ prefix }}invite/preview" enctype="multipart/form-data">{% raw xsrf_form_html() %}
<label class="field" for="group">Group</label>
<select id="group" name="group">{% for g in groups %}<option>{{ g }}</option>{% end %}</select>
<label class="field" for="people">People</label>
<textarea id="people" name="people" placeholder="anna.berger@rwth-aachen.de, Anna, Berger&#10;Max Meier &lt;max.meier@example.org&gt;; Berger, Anna &lt;anna@x.de&gt;"></textarea>
<p class="muted">One person per line: <code>e-mail, first name, last name</code> (optionally a 4th column with the username), or an address list copied from Outlook. Or upload a CSV file (comma or semicolon separated, header line optional):</p>
<input type="file" name="file" accept=".csv,.txt,text/csv,text/plain">
<p><button type="submit">Check list</button></p>
</form>
<p class="muted">Nothing is sent yet: the next page shows the list with suggested usernames for checking. Up to {{ max_rows }} people at a time. Invitation links are valid for {{ days }} days.</p>
{% end %}{% end %}""",
    "preview.html": """{% extends "base.html" %}{% block main %}
<h1>Check the list for group <code>{{ group }}</code></h1>
<form method="post" action="{{ prefix }}invite/send">{% raw xsrf_form_html() %}
<input type="hidden" name="group" value="{{ group }}"><input type="hidden" name="count" value="{{ len(rows) }}">
<div class="scroll"><table>
<tr><th>Include</th><th>E-mail</th><th>Name</th><th>Username</th><th>Status</th></tr>
{% for i, r in enumerate(rows) %}<tr>
<td>{% if r["state"] in ("new", "existing") %}<input type="checkbox" name="include_{{ i }}" value="1" {% if r["state"] == "new" %}checked{% end %}>{% end %}</td>
<td>{{ r["email"] }}<input type="hidden" name="email_{{ i }}" value="{{ r['email'] }}"></td>
<td>{{ r["first"] }} {{ r["last"] }}<input type="hidden" name="first_{{ i }}" value="{{ r['first'] }}"><input type="hidden" name="last_{{ i }}" value="{{ r['last'] }}"></td>
<td>{% if r["state"] == "new" %}<input type="text" name="username_{{ i }}" value="{{ r['username'] }}" size="18" pattern="[a-z0-9][a-z0-9._\\-]*[a-z0-9]" required>{% else %}<code>{{ r["username"] }}</code><input type="hidden" name="username_{{ i }}" value="{{ r['username'] }}">{% end %}</td>
<td class="{{ {'new': 'ok', 'existing': 'warn'}.get(r['state'], 'bad') }}">{{ r["note"] }}</td>
</tr>{% end %}
</table></div>
<p class="muted">New accounts get an e-mail to verify the address and set a password. Existing accounts are only added to the group (ticked boxes), without an e-mail. Usernames are the JupyterHub usernames and cannot be changed later.</p>
<p><button type="submit">Send invitations</button> <a href="{{ prefix }}invite">Back</a></p>
</form>{% end %}""",
    "result.html": """{% extends "base.html" %}{% block main %}
<h1>Done: group <code>{{ group }}</code></h1>
<div class="scroll"><table><tr><th>Username</th><th>E-mail</th><th>Result</th></tr>
{% for r in results %}<tr><td><code>{{ r["username"] }}</code></td><td>{{ r["email"] }}</td><td class="{{ r['cls'] }}">{{ r["note"] }}</td></tr>{% end %}
</table></div>
<p><a href="{{ prefix }}invite">Invite more</a> · <a href="{{ prefix }}pending">Pending invitations</a></p>{% end %}""",
    "pending.html": """{% extends "base.html" %}{% block main %}
<h1>Pending invitations</h1>
<p class="muted">People in your groups who have not yet verified their e-mail address or set a password.</p>
{% for g, people in pending %}<h2><code>{{ g }}</code></h2>
{% if not people %}<p class="muted">None.</p>{% else %}<div class="scroll"><table><tr><th>Username</th><th>E-mail</th><th>Invited</th><th>Still to do</th><th></th></tr>
{% for p in people %}<tr><td><code>{{ p["username"] }}</code></td><td>{{ p.get("email", "") }}</td><td>{{ p["created"] }}</td><td>{{ ", ".join(p["todo"]) }}</td>
<td><form method="post" action="{{ prefix }}resend">{% raw xsrf_form_html() %}<input type="hidden" name="username" value="{{ p['username'] }}"><input type="hidden" name="group" value="{{ g }}"><button class="small" type="submit">Send again</button></form></td></tr>{% end %}
</table></div>{% end %}{% end %}{% end %}""",
}


class HubError(KeycloakError):
    def __init__(self, code, body):
        Exception.__init__(self, f"The hub answered {code}: {body[:300]!r}")
        self.code = code


class CadetHandler(HubOAuthenticated, web.RequestHandler):
    """Base of all user management pages: configuration, Keycloak, hub API, rights, page frame."""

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

    async def rights(self):
        """(is_admin, groups the current user manages), from their hub groups (set by Keycloak).

        Admins manage every project group (adminsManageAll); group leaders the groups listed for
        them (groupLeaders). The admin groups (protectedGroups) are never managed here.
        """
        if not hasattr(self, "_rights"):
            name = quote(self.current_user["name"], safe="")
            mine = set((await self.hub("GET", f"users/{name}")).get("groups") or [])
            is_admin = self.cfg["adminGroup"] in mine
            managed = set()
            if self.cfg["adminsManageAll"] and is_admin:
                managed.update(self.cfg["projectGroups"])
            for target, leaders in (self.cfg["groupLeaders"] or {}).items():
                if mine & set(leaders or []):
                    managed.add(target)
            self._rights = (is_admin, sorted(managed - set(self.cfg["protectedGroups"])))
        return self._rights

    async def allowed_groups(self):
        return (await self.rights())[1]

    async def checked_group(self):
        group = self.get_body_argument("group", "")
        if group not in await self.allowed_groups():
            raise web.HTTPError(403, f"You do not manage the group {group!r}")
        return group

    async def page(self, name, tab, message="", message_cls="ok", **kwargs):
        """Render a page inside the common frame (tabs in users.py, base.html)."""
        is_admin, _ = await self.rights()
        self.render(
            name,
            prefix=self.settings["prefix"],
            user=self.current_user["name"],
            is_admin=is_admin,
            tab=tab,
            style=STYLE,
            days=self.cfg["linkValidDays"],
            max_rows=MAX_ROWS,
            message=message,
            message_cls=message_cls,
            **kwargs,
        )


class FormHandler(CadetHandler):
    @web.authenticated
    async def get(self):
        await self.page("form.html", "invite", groups=await self.allowed_groups())


class PreviewHandler(CadetHandler):
    @web.authenticated
    async def post(self):
        group = await self.checked_group()
        text = self.get_body_argument("people", "")
        for upload in self.request.files.get("file", []):
            body = upload["body"]
            try:
                text += "\n" + body.decode("utf-8-sig")
            except UnicodeDecodeError:
                text += "\n" + body.decode("latin-1")
        entries = parse_entries(text)[:MAX_ROWS]
        rows, seen_emails, taken = [], set(), set()
        for entry in entries:
            email = entry["email"].strip()
            row = dict(entry, email=email, state="new", note="New account, invitation by e-mail")
            if not EMAIL_RE.match(email):
                row.update(state="invalid", note="Not a valid e-mail address")
            elif email.lower() in seen_emails:
                row.update(state="invalid", note="Twice in the list")
            else:
                seen_emails.add(email.lower())
                existing = await self.keycloak.user_by_email(email)
                if existing:
                    groups = await self.keycloak.user_group_names(existing["id"])
                    row["username"] = existing["username"]
                    if group in groups:
                        row.update(
                            state="member", note="Already has an account and is in the group"
                        )
                    else:
                        row.update(
                            state="existing", note="Already has an account: add to the group?"
                        )
                else:
                    wanted = _slug_username(entry["username"]) or suggest_username(
                        email, entry["first"], entry["last"]
                    )
                    name = wanted
                    while name in taken or await self.keycloak.user_by_username(name):
                        name = unique_username(wanted, taken | {name})
                    taken.add(name)
                    row["username"] = name
            rows.append(row)
        if not rows:
            await self.page("form.html", "invite", groups=await self.allowed_groups())
            return
        await self.page("preview.html", "invite", group=group, rows=rows)


def _slug_username(name):
    name = (name or "").strip().lower()
    return name if USERNAME_RE.match(name) else ""


class SendHandler(CadetHandler):
    @web.authenticated
    async def post(self):
        group = await self.checked_group()
        group_id = await self.keycloak.group_id(group)
        if group_id is None:
            raise web.HTTPError(400, f"The group {group!r} does not exist in Keycloak")
        inviter = self.current_user["name"]
        base = self.cfg["publicUrl"].rstrip("/")
        results = []
        count = min(int(self.get_body_argument("count", "0")), MAX_ROWS)
        for i in range(count):
            if not self.get_body_argument(f"include_{i}", ""):
                continue
            entry = {
                k: self.get_body_argument(f"{k}_{i}", "").strip()
                for k in ("email", "first", "last", "username")
            }
            entry["username"] = entry["username"].lower()
            result = {"username": entry["username"], "email": entry["email"]}
            try:
                if not EMAIL_RE.match(entry["email"]):
                    raise ValueError("not a valid e-mail address")
                existing = await self.keycloak.user_by_email(entry["email"])
                if existing:
                    # Existing accounts: only added to the group, nothing else changed
                    await self.keycloak.add_to_group(existing["id"], group_id)
                    result.update(
                        username=existing["username"], cls="ok", note="Added to the group"
                    )
                    log.info(f"{inviter} added {existing['username']} to {group}")
                else:
                    if not USERNAME_RE.match(entry["username"]):
                        raise ValueError("username: lowercase letters, digits, . _ - only")
                    if await self.keycloak.user_by_username(entry["username"]):
                        raise ValueError("username already taken; check the list again")
                    user_id = await self.keycloak.create_user(entry)
                    await self.keycloak.add_to_group(user_id, group_id)
                    try:
                        await self.keycloak.send_invitation(
                            user_id,
                            self.cfg["linkValidDays"] * 86400,
                            "jupyterhub",
                            f"{base}/hub/",
                        )
                    except KeycloakError as error:
                        # The account exists and is in the group; only the e-mail is missing
                        result.update(
                            cls="warn",
                            note=f"Account created, but the e-mail could not be sent ({error}). "
                            "Fix the cause, then use 'Send again' under Pending invitations.",
                        )
                        log.warning(
                            f"{inviter} created {entry['username']} in {group}, e-mail failed: "
                            f"{error}"
                        )
                    else:
                        result.update(cls="ok", note="Invited")
                        log.info(
                            f"{inviter} invited {entry['username']} <{entry['email']}> into {group}"
                        )
            except (ValueError, KeycloakError) as error:
                result.update(cls="bad", note=f"Failed: {error}")
                log.warning(f"{inviter}: inviting {entry['email']} failed: {error}")
            results.append(result)
        await self.page("result.html", "invite", group=group, results=results)


class PendingHandler(CadetHandler):
    async def _pending(self):
        pending = []
        for group in await self.allowed_groups():
            group_id = await self.keycloak.group_id(group)
            people = []
            for member in await self.keycloak.members(group_id) if group_id else []:
                # Open steps from the invitation only; accounts created by hand may have
                # 'Email verified' off without any open step and are not pending
                todo = [a for a in member.get("requiredActions") or [] if a in ACTIONS]
                if todo:
                    created = time.strftime(
                        "%Y-%m-%d", time.localtime((member.get("createdTimestamp") or 0) / 1000)
                    )
                    labels = {"VERIFY_EMAIL": "verify e-mail", "UPDATE_PASSWORD": "set password"}
                    people.append(
                        dict(member, created=created, todo=[labels.get(a, a) for a in todo])
                    )
            pending.append((group, people))
        return pending

    @web.authenticated
    async def get(self):
        await self.page("pending.html", "pending", pending=await self._pending())


class ResendHandler(PendingHandler):
    @web.authenticated
    async def post(self):
        group = await self.checked_group()
        username = self.get_body_argument("username", "")
        user = await self.keycloak.user_by_username(username)
        if not user or group not in await self.keycloak.user_group_names(user["id"]):
            raise web.HTTPError(403, f"{username!r} is not in the group {group!r}")
        try:
            await self.keycloak.send_invitation(
                user["id"],
                self.cfg["linkValidDays"] * 86400,
                "jupyterhub",
                f"{self.cfg['publicUrl'].rstrip('/')}/hub/",
            )
            message, cls = f"Invitation sent again to {user.get('email', username)}.", "ok"
            log.info(f"{self.current_user['name']} resent the invitation of {username}")
        except KeycloakError as error:
            message, cls = f"Sending failed: {error}", "bad"
        await self.page("pending.html", "pending", message, cls, pending=await self._pending())
