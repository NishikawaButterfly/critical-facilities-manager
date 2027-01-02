/* Audit timeline: the append-only trail, newest first.
 *
 * The API returns audit entries in descending id order, which is the order
 * they were written, so the page never re-sorts them - it renders the sequence
 * the server reports. Older entries are fetched a page at a time rather than
 * all at once: the trail is the one table in this system that only ever grows.
 */

import {
  badge,
  data,
  el,
  emptyState,
  formatInstant,
  identifier,
  phrase,
  replace,
  setText,
} from "../dom.js";
import { tr, trLabel } from "../i18n.js";

const PAGE_SIZE = 50;

function renderPayload(label, value) {
  if (value === null || value === undefined) {
    return null;
  }
  return el("details", {}, [
    el("summary", { text: label }),
    el("pre", { dir: "ltr", text: JSON.stringify(value, null, 2) }),
  ]);
}

/* What the entry concerns and which grant covered the write: two facts, and an
 * entry can lack either. An answer says itself what it leaves out. */
function describeScopes(entry) {
  const withheld = entry.withheld;
  const lines = [
    entry.resource_scope === null
      ? tr("audit.scope.unrecorded")
      : phrase("audit.scope.concerns", { scope: identifier(entry.resource_scope) }),
  ];
  if (entry.scope !== null) {
    lines.push(" ", phrase("audit.scope.authorized", { scope: identifier(entry.scope) }));
  } else if (!withheld.includes("scope")) {
    lines.push(" ", tr("audit.scope.none"));
  }
  if (withheld.length > 0) {
    lines.push(" ", phrase("audit.scope.withheld", { fields: data(withheld.join(", ")) }));
  }
  return lines;
}

function renderEntry(entry) {
  return el("li", { class: "entry" }, [
    el("p", { class: "entry__when" }, [data(formatInstant(entry.occurred_at))]),
    el("p", { class: "entry__headline" }, [
      identifier(entry.actor, { name: "entry__actor" }),
      " ",
      badge("audit_action", entry.action),
      " ",
      trLabel("entity_type", entry.entity_type),
      " ",
      identifier(entry.entity_id, { name: "raw" }),
    ]),
    el("p", { class: "muted" }, describeScopes(entry)),
    renderPayload(tr("audit.before"), entry.before),
    renderPayload(tr("audit.after"), entry.after),
  ]);
}

export async function renderAudit({ session }) {
  const first = await session.client.request("/audit-entries", {
    params: { limit: PAGE_SIZE, offset: 0 },
  });

  if (first.total === 0) {
    return emptyState(tr("audit.empty"));
  }

  const container = el("div", {});
  const list = el("ol", { class: "timeline" });
  const footer = el("div", { class: "timeline-footer" });
  const counter = el("p", { class: "muted", role: "status" });
  let loaded = 0;
  let total = first.total;

  function appendPage(page) {
    total = page.total;
    for (const entry of page.items) {
      list.append(renderEntry(entry));
    }
    loaded += page.items.length;
    setText(counter, tr("audit.showing", { loaded, total }));
  }

  const more = el("button", {
    type: "button",
    text: tr("audit.more"),
    on: {
      click: async () => {
        more.disabled = true;
        setText(more, tr("audit.loading"));
        try {
          const page = await session.client.request("/audit-entries", {
            params: { limit: PAGE_SIZE, offset: loaded },
          });
          appendPage(page);
        } finally {
          more.disabled = loaded >= total;
          setText(more, tr(loaded >= total ? "audit.all" : "audit.more"));
        }
      },
    },
  });

  appendPage(first);
  more.disabled = loaded >= total;
  if (more.disabled) {
    setText(more, tr("audit.all"));
  }
  replace(footer, [
    more,
    el("span", { class: "muted", text: tr("audit.paging") }),
  ]);

  return replace(container, [counter, list, footer]);
}
