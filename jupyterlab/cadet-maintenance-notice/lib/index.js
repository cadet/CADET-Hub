/*
 * CADET-Hub: maintenance planned on the hub's maintenance page (Services -> Maintenance) shown as
 * a JupyterLab notification, so people working in JupyterLab see it too.
 *
 * Every 30 s, reads <hub base>/services/maintenance/status.json (the same file the banner on the
 * hub pages reads; it needs no login). While something is planned:
 * - a warning notification with the time ("in 14 min (at 18:00)") and a "Details" button for the
 *   full message; the time is updated
 * - in the last minute, an extra error notification, even if the first one was closed
 * - when the plan is cancelled or done, the notifications disappear
 * Without a maintenance page (e.g. the old Docker Compose hub), the file is missing and nothing is
 * shown.
 */
import { Dialog, Notification, showDialog } from "@jupyterlab/apputils";
import { PageConfig, URLExt } from "@jupyterlab/coreutils";

const POLL_MS = 30 * 1000;
const TICK_MS = 15 * 1000;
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

function when(plan) {
  const s = secondsLeft(plan);
  const at = new Date(plan.at * 1000).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });
  if (s > 90) {
    return `in ${Math.round(s / 60)} min (at ${at})`;
  }
  return s > 0 ? `in ${s} s` : "now";
}

function headline(plan) {
  return `CADET-Hub maintenance: ${plan.label} ${when(plan)}.`;
}

function actions(plan) {
  return [
    {
      label: "Details",
      caption: "Show the full message",
      callback: (event) => {
        event.preventDefault(); // keep the notification
        showDialog({
          title: `${plan.label} ${when(plan)}`,
          body: plan.message,
          buttons: [Dialog.okButton()],
        });
      },
    },
  ];
}

const plugin = {
  id: "cadet-maintenance-notice:plugin",
  description: "Shows maintenance planned on the CADET-Hub maintenance page",
  autoStart: true,
  activate: () => {
    const url = statusUrl();
    if (!url) {
      return;
    }
    let plan = null;
    let key = null; // identifies a plan; a new or changed plan gets new notifications
    let warningId = null;
    let finalId = null;

    function dismissAll() {
      for (const id of [warningId, finalId]) {
        if (id) {
          Notification.dismiss(id);
        }
      }
      warningId = finalId = null;
    }

    function render() {
      if (!plan) {
        return;
      }
      if (warningId) {
        Notification.update({
          id: warningId,
          message: headline(plan),
          type: "warning",
          autoClose: false,
          actions: actions(plan),
        });
      }
      if (!finalId && secondsLeft(plan) <= FINAL_SECONDS) {
        finalId = Notification.error(headline(plan) + " Please save your work now.", {
          autoClose: false,
          actions: actions(plan),
        });
      } else if (finalId) {
        Notification.update({
          id: finalId,
          message: headline(plan) + " Please save your work now.",
          type: "error",
          autoClose: false,
          actions: actions(plan),
        });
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
        dismissAll();
        plan = next;
        key = nextKey;
        if (plan) {
          warningId = Notification.warning(headline(plan), {
            autoClose: false,
            actions: actions(plan),
          });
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
