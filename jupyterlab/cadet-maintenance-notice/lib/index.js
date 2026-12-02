/*
 * CADET-Hub: maintenance planned on the hub's maintenance page (Services -> Maintenance) shown in
 * JupyterLab, so people working in JupyterLab see it too.
 *
 * Every 30 s, reads <hub base>/services/maintenance/status.json (the same file the banner on the
 * hub pages reads; it needs no login). While something is planned:
 * - a coloured badge in JupyterLab's top bar with a countdown ("Maintenance in 9 min"), yellow,
 *   red in the last minute; clicking it shows the full message
 * - a dialog when the plan first appears, once per plan
 * - in the last minute, another dialog ("please save your work now")
 * - notifications (bottom right, and the bell in the status bar)
 * When the plan is cancelled or done, all of it disappears. Without a maintenance page (e.g. the
 * old Docker Compose hub), the file is missing and nothing is shown.
 */
import { Dialog, Notification, showDialog } from "@jupyterlab/apputils";
import { PageConfig, URLExt } from "@jupyterlab/coreutils";
import { Widget } from "@lumino/widgets";

const POLL_MS = 30 * 1000;
const TICK_MS = 5 * 1000;
const FINAL_SECONDS = 60;

function statusUrl() {
  // JupyterHub's layout: the hub at <base>/hub/, services at <base>/services/
  const hubPrefix = PageConfig.getOption("hubPrefix"); // e.g. "/hub/"; empty without JupyterHub
  if (!hubPrefix) {
    return null;
  }
  const base = hubPrefix.replace(/hub\/?$/, "");
  return URLExt.join(base, "services/maintenance/status.json");
}

function secondsLeft(plan) {
  return Math.round(plan.at - Date.now() / 1000);
}

function clock(plan) {
  return new Date(plan.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function inTime(plan) {
  const s = secondsLeft(plan);
  if (s > 90) {
    return `in ${Math.round(s / 60)} min`;
  }
  return s > 0 ? `in ${s} s` : "now";
}

function when(plan) {
  return secondsLeft(plan) > 90 ? `${inTime(plan)} (at ${clock(plan)})` : inTime(plan);
}

function headline(plan) {
  return `CADET-Hub maintenance: ${plan.label} ${when(plan)}.`;
}

function details(plan, final) {
  const body = document.createElement("div");
  const message = document.createElement("p");
  message.textContent = plan.message;
  body.appendChild(message);
  if (final) {
    const save = document.createElement("p");
    save.style.fontWeight = "bold";
    save.textContent = "Please save your work now.";
    body.appendChild(save);
  }
  return showDialog({
    title: `${plan.label} ${when(plan)}`,
    body: new Widget({ node: body }),
    buttons: [Dialog.okButton({ label: "OK" })],
  });
}

/** Badge in the top bar; hidden while nothing is planned. */
class Badge extends Widget {
  constructor(onClick) {
    super({ node: document.createElement("button") });
    this.id = "cadet-maintenance-badge";
    this.addClass("jp-cadet-maintenance-badge");
    Object.assign(this.node.style, {
      alignSelf: "center",
      margin: "0 8px",
      padding: "2px 10px",
      border: "none",
      borderRadius: "12px",
      fontWeight: "600",
      fontSize: "var(--jp-ui-font-size1)",
      cursor: "pointer",
      whiteSpace: "nowrap",
    });
    this.node.title = "CADET-Hub maintenance: click for details";
    this.node.addEventListener("click", onClick);
    this.hide();
  }

  show_(plan) {
    const final = secondsLeft(plan) <= FINAL_SECONDS;
    this.node.textContent = `⚠ Maintenance ${inTime(plan)}`;
    this.node.style.background = final ? "var(--jp-error-color1)" : "var(--jp-warn-color1)";
    this.node.style.color = "white";
    this.show();
  }
}

const plugin = {
  id: "cadet-maintenance-notice:plugin",
  description: "Shows maintenance planned on the CADET-Hub maintenance page",
  autoStart: true,
  activate: (app) => {
    const url = statusUrl();
    if (!url) {
      return;
    }
    let plan = null;
    let key = null; // identifies a plan; a new or changed plan starts over
    let warningId = null;
    let finalId = null;
    let finalDialogShown = false;

    const badge = new Badge(() => plan && details(plan, secondsLeft(plan) <= FINAL_SECONDS));
    app.shell.add(badge, "top", { rank: 1000 });

    function clear() {
      for (const id of [warningId, finalId]) {
        if (id) {
          Notification.dismiss(id);
        }
      }
      warningId = finalId = null;
      finalDialogShown = false;
      badge.hide();
    }

    function render() {
      if (!plan) {
        return;
      }
      badge.show_(plan);
      const final = secondsLeft(plan) <= FINAL_SECONDS;
      if (warningId) {
        Notification.update({
          id: warningId,
          message: headline(plan),
          type: "warning",
          autoClose: false,
        });
      }
      if (final && !finalId) {
        finalId = Notification.error(headline(plan) + " Please save your work now.", {
          autoClose: false,
        });
      } else if (finalId) {
        Notification.update({
          id: finalId,
          message: headline(plan) + " Please save your work now.",
          type: "error",
          autoClose: false,
        });
      }
      if (final && !finalDialogShown) {
        finalDialogShown = true;
        details(plan, true);
      }
    }

    async function poll() {
      let next;
      try {
        const response = await fetch(url, { credentials: "same-origin", cache: "no-store" });
        next = response.ok ? (await response.json()).plan : null;
      } catch (error) {
        return; // hub briefly unreachable (e.g. while it restarts): keep what is shown
      }
      const nextKey = next ? `${next.at}|${next.label}|${next.message}` : null;
      if (nextKey !== key) {
        clear();
        plan = next;
        key = nextKey;
        if (plan) {
          warningId = Notification.warning(headline(plan), { autoClose: false });
          if (secondsLeft(plan) > FINAL_SECONDS) {
            details(plan, false); // once per plan; the final minute has its own dialog
          }
        }
      }
      render();
    }

    poll();
    setInterval(poll, POLL_MS);
    setInterval(render, TICK_MS);
  },
};

export default plugin;
