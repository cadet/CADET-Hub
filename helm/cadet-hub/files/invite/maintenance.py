"""CADET-Hub maintenance page: restart the hub and/or stop all users' servers, with a warning.

A JupyterHub service (https://<hub>/services/maintenance/) in its own pod
(templates/maintenance.yaml), for the Keycloak group `admin` only. An admin chooses
- what: restart the hub (running JupyterLab sessions keep running; only the hub pages are
  unavailable for a moment), stop all servers (unsaved work is lost; at the next start servers use
  the current image), or both (servers first, then the hub)
- when: in N minutes (0 = now, any number up to 7 days), or at a time
- the message users see

Until then, every hub page shows a banner with a countdown (files/page.html, which reads
status.json from here; status.json needs no login, it only contains what the banner shows).
Admins can cancel a planned restart. The plan is kept in memory: if this pod restarts, a planned
restart is dropped (the log says so on the page).

Restarting the hub: this pod may patch the Deployment `hub` and nothing else (Role in
templates/maintenance.yaml), like `kubectl rollout restart deployment/hub`. Stopping servers: hub
API (scopes list:users, read:servers, admin:servers).
"""

import asyncio
import collections
import json
import logging
import os
import signal
import time
from datetime import datetime, timezone
from urllib.parse import quote

from app import STYLE, CadetHandler
from jupyterhub.services.auth import HubOAuthCallbackHandler
from jupyterhub.utils import url_path_join
from tornado import httpclient, ioloop, template, web
from tornado.httpserver import HTTPServer

log = logging.getLogger("cadet-maintenance")

ACTIONS = {
    "hub": (
        "The hub restarts",
        "CADET-Hub is restarted for maintenance. Running notebooks keep running; the hub pages "
        "(login, home, server start) are unavailable for about a minute.",
    ),
    "servers": (
        "All servers are stopped",
        "All JupyterLab servers will be stopped for maintenance. Please save your work and close "
        "your notebooks. Afterwards you can start your server again from the hub's home page.",
    ),
    "both": (
        "All servers are stopped and the hub restarts",
        "CADET-Hub is restarted for maintenance and all JupyterLab servers will be stopped. "
        "Please save your work and close your notebooks. Afterwards you can log in and start your "
        "server again.",
    ),
}
SA = "/var/run/secrets/kubernetes.io/serviceaccount"


class State:
    plan = None  # {"what", "label", "at", "message", "by"}
    timer = None
    log = collections.deque(maxlen=50)


def _now():
    return time.time()


def _record(text):
    State.log.appendleft({"at": _now(), "text": text})
    log.info(text)


## Doing it


async def _hub(settings, method, path, paginated=False, ok=(200, 202, 204)):
    hub = settings["hub_api"]
    headers = {"Authorization": f"token {hub['token']}"}
    if paginated:
        headers["Accept"] = "application/jupyterhub-pagination+json"
    response = await httpclient.AsyncHTTPClient().fetch(
        url_path_join(hub["url"], path), method=method, headers=headers, raise_error=False
    )
    if response.code not in ok:
        raise RuntimeError(f"hub API {method} {path}: {response.code} {response.body[:200]!r}")
    return json.loads(response.body) if response.body else None


async def stop_all_servers(settings):
    stopped, offset = 0, 0
    while True:
        page = await _hub(
            settings, "GET", f"users?state=active&offset={offset}&limit=200", paginated=True
        )
        for user in page.get("items", []):
            name = quote(user["name"], safe="")
            for server in (user.get("servers") or {}).keys():
                path = f"users/{name}/server" if server == "" else f"users/{name}/servers/{server}"
                await _hub(settings, "DELETE", path, ok=(202, 204, 400, 404))
                stopped += 1
        following = (page.get("_pagination") or {}).get("next")
        if not following:
            return stopped
        offset = following["offset"]


async def restart_hub():
    """Like `kubectl rollout restart deployment/hub` (needs the Role in templates/maintenance.yaml)."""
    with open(f"{SA}/token") as f:
        token = f.read().strip()
    with open(f"{SA}/namespace") as f:
        namespace = f.read().strip()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {
        "spec": {
            "template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": stamp}}}
        }
    }
    await httpclient.AsyncHTTPClient().fetch(
        f"https://kubernetes.default.svc/apis/apps/v1/namespaces/{namespace}/deployments/hub",
        method="PATCH",
        body=json.dumps(body),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/strategic-merge-patch+json",
        },
        ca_certs=f"{SA}/ca.crt",
    )


async def execute(settings, plan):
    State.plan, State.timer = None, None
    _record(f"Started: {plan['label'].lower()} (planned by {plan['by']})")
    try:
        if plan["what"] in ("servers", "both"):
            count = await stop_all_servers(settings)
            _record(f"Stopped {count} server(s)")
        if plan["what"] in ("hub", "both"):
            await restart_hub()
            _record("Hub restart requested (takes about a minute)")
    except Exception as error:  # shown on the page; nothing else to do here
        _record(f"Failed: {error}")


def schedule(settings, plan):
    if State.timer is not None:
        ioloop.IOLoop.current().remove_timeout(State.timer)
    State.plan = plan
    State.timer = ioloop.IOLoop.current().call_at(
        ioloop.IOLoop.current().time() + max(0.0, plan["at"] - _now()),
        lambda: asyncio.ensure_future(execute(settings, plan)),
    )


## Pages

TEMPLATES = {
    "maintenance.html": """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Maintenance · CADET-Hub</title>
<style>{% raw style %}
.info { border: 1px solid var(--line); border-left: 4px solid var(--warn); border-radius: 6px; padding: .6rem .9rem; margin: 1rem 0; }
.planned { border: 2px solid var(--warn); border-radius: 6px; padding: .6rem .9rem; margin: 1rem 0; background: color-mix(in srgb, var(--warn) 10%, var(--bg)); }
fieldset { border: 1px solid var(--line); border-radius: 6px; margin: 1rem 0; } legend { font-weight: 600; }
label.opt { display: block; margin: .3rem 0; } button.danger { background: var(--bad); } button.plain { background: transparent; color: var(--accent); border: 1px solid var(--line); }
</style></head><body>
<header><strong>CADET-Hub · Maintenance</strong><a href="/hub/admin">Hub admin page</a><a href="/hub/home">Back to the hub</a><span class="who">{{ user }}</span></header>
<main>
{% if message %}<p class="{{ message_cls }}">{{ message }}</p>{% end %}
{% if plan %}<div class="planned"><strong>Planned:</strong> {{ plan["label"] }} at <time data-epoch="{{ plan['at'] }}"></time> (<span data-countdown="{{ plan['at'] }}"></span>), by {{ plan["by"] }}.<br>
Message: <em>{{ plan["message"] }}</em>
<form method="post" action="{{ prefix }}cancel">{% raw xsrf_form_html() %}<p><button class="danger" type="submit">Stop the planned restart</button></p></form></div>
{% end %}
<h1>{{ "Change the plan" if plan else "Plan a restart" }}</h1>
<form method="post" action="{{ prefix }}plan" id="plan">{% raw xsrf_form_html() %}
<fieldset><legend>What</legend>
<label class="opt"><input type="radio" name="what" value="hub" checked> <strong>Restart the hub</strong></label>
<label class="opt"><input type="radio" name="what" value="servers"> <strong>Stop all servers</strong></label>
<label class="opt"><input type="radio" name="what" value="both"> <strong>Both</strong></label>
</fieldset>
<div class="info"><strong>Restart the hub:</strong> notebooks keep running; hub pages are unavailable for about a minute; e.g. after a configuration change.<br>
<strong>Stop all servers:</strong> unsaved work is lost; servers start with the current image next time; e.g. after a new JupyterLab image.<br>
<strong>Both:</strong> first all servers are stopped, then the hub restarts.</div>
<fieldset><legend>When</legend>
<label class="opt">In <input type="number" name="minutes" value="3" min="0" max="10080" step="1" style="width:6rem" required> minutes <span class="muted">(0 = now)</span></label>
<label class="opt">or at <input type="datetime-local" id="at_local"> <span class="muted">(your local time; overrides the minutes)</span></label>
<input type="hidden" name="at_epoch" id="at_epoch">
</fieldset>
<fieldset><legend>Message for users</legend>
<textarea name="text" id="text" style="min-height:5rem">{{ defaults["hub"] }}</textarea>
<p><button class="small plain" type="button" id="reset-text">Reset to standard text</button></p>
</fieldset>
<div class="info">The message is shown on every hub page with a countdown until it happens. People working only in JupyterLab don't see it there yet.</div>
<p><button type="submit">Plan</button></p>
</form>
<div class="info">For a restart <strong>now</strong>, choose "now": nothing is shown in advance. Planned restarts are kept in this page's memory; if its pod restarts, they are dropped.</div>
<h2>Log</h2>
{% if not entries %}<p class="muted">Nothing yet (since this page last started).</p>{% else %}<div class="scroll"><table><tr><th>When</th><th>What</th></tr>
{% for e in entries %}<tr><td><time data-epoch="{{ e['at'] }}"></time></td><td>{{ e["text"] }}</td></tr>{% end %}</table></div>{% end %}
</main>
<script>
document.querySelectorAll("time[data-epoch]").forEach(function (t) {
  t.textContent = new Date(parseFloat(t.dataset.epoch) * 1000).toLocaleString();
});
function tick() {
  document.querySelectorAll("[data-countdown]").forEach(function (el) {
    var s = Math.round(parseFloat(el.dataset.countdown) - Date.now() / 1000);
    el.textContent = s > 60 ? "in " + Math.round(s / 60) + " min" : s > 0 ? "in " + s + " s" : "now";
  });
}
tick(); setInterval(tick, 1000);
var defaults = {% raw json_encode(defaults) %};
var text = document.getElementById("text");
var edited = false;
text.addEventListener("input", function () { edited = true; });
function chosen() { return document.querySelector("input[name=what]:checked").value; }
document.querySelectorAll("input[name=what]").forEach(function (radio) {
  radio.addEventListener("change", function () { if (!edited) text.value = defaults[chosen()]; });
});
document.getElementById("reset-text").addEventListener("click", function () {
  text.value = defaults[chosen()]; edited = false;
});
document.getElementById("plan").addEventListener("submit", function () {
  var v = document.getElementById("at_local").value;
  document.getElementById("at_epoch").value = v ? String(new Date(v).getTime() / 1000) : "";
});
</script></body></html>""",
}


class MaintenanceHandler(CadetHandler):
    async def require_admin(self):
        is_admin, _ = await self.rights()
        if not is_admin:
            raise web.HTTPError(403, "Only CADET-Hub administrators may do this")

    async def show(self, message="", message_cls="ok"):
        self.render(
            "maintenance.html",
            prefix=self.settings["prefix"],
            user=self.current_user["name"],
            style=STYLE,
            plan=State.plan,
            defaults={key: text for key, (_, text) in ACTIONS.items()},
            entries=list(State.log),
            message=message,
            message_cls=message_cls,
        )

    @web.authenticated
    async def get(self):
        await self.require_admin()
        await self.show()


class PlanHandler(MaintenanceHandler):
    @web.authenticated
    async def post(self):
        await self.require_admin()
        what = self.get_body_argument("what", "hub")
        if what not in ACTIONS:
            raise web.HTTPError(400, "Unknown action")
        label, default_text = ACTIONS[what]
        at_epoch = self.get_body_argument("at_epoch", "").strip()
        if at_epoch:
            at = float(at_epoch)
            if at < _now() - 60:
                await self.show("That time is in the past; nothing was planned.", "bad")
                return
        else:
            try:
                minutes = float(self.get_body_argument("minutes", "3").replace(",", "."))
            except ValueError:
                await self.show("Please enter the minutes as a number; nothing was planned.", "bad")
                return
            if not 0 <= minutes <= 7 * 24 * 60:
                await self.show("Please enter between 0 and 10080 minutes (7 days).", "bad")
                return
            at = _now() + 60 * minutes
        text = self.get_body_argument("text", "").strip()
        if not text or text in {t for _, t in ACTIONS.values()}:
            # Empty, or the standard text of an action (possibly another one, e.g. without
            # JavaScript the text does not follow the chosen action): the chosen action's text
            text = default_text
        plan = {
            "what": what,
            "label": label,
            "at": at,
            "message": text,
            "by": self.current_user["name"],
        }
        schedule(self.settings, plan)
        _record(f"Planned by {plan['by']}: {label.lower()}")
        await self.show(f"Planned: {label.lower()}.")


class CancelHandler(MaintenanceHandler):
    @web.authenticated
    async def post(self):
        await self.require_admin()
        if State.timer is not None:
            ioloop.IOLoop.current().remove_timeout(State.timer)
        if State.plan:
            _record(f"Cancelled by {self.current_user['name']}: {State.plan['label'].lower()}")
        State.plan, State.timer = None, None
        await self.show("The planned restart was stopped; nothing will be restarted.")


class StatusHandler(web.RequestHandler):
    """For the banner on hub pages (files/page.html). No login: contains only what the banner
    shows."""

    def get(self):
        self.set_header("Cache-Control", "no-store")
        plan = State.plan
        self.write({"plan": {k: plan[k] for k in ("label", "at", "message")} if plan else None})


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with open(os.environ.get("CADET_INVITE_CONFIG", "/srv/cadet-users/config.json")) as f:
        cfg = json.load(f)
    prefix = os.environ.get("JUPYTERHUB_SERVICE_PREFIX", "/services/maintenance/")
    routes = [
        ("", MaintenanceHandler),
        ("plan", PlanHandler),
        ("cancel", CancelHandler),
        ("status.json", StatusHandler),
        ("oauth_callback", HubOAuthCallbackHandler),
    ]
    app = web.Application(
        [(url_path_join(prefix, path) if path else prefix, handler) for path, handler in routes],
        cookie_secret=os.urandom(32),
        xsrf_cookies=True,
        template_loader=template.DictLoader(TEMPLATES),
        prefix=prefix,
        cadet_config=cfg,
        hub_api={
            "url": os.environ["JUPYTERHUB_API_URL"],
            "token": os.environ["JUPYTERHUB_API_TOKEN"],
        },
    )
    HTTPServer(app, xheaders=True).listen(int(os.environ.get("CADET_INVITE_PORT", "8000")))
    _record("Maintenance page started (no restart planned)")
    loop = ioloop.IOLoop.current()
    signal.signal(signal.SIGTERM, lambda *_: loop.add_callback_from_signal(loop.stop))
    loop.start()


if __name__ == "__main__":
    main()
