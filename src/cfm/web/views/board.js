/* Order board: maintenance orders grouped by workflow status.
 *
 * Which actions a card offers is decided in two steps, and neither of them
 * guesses:
 *
 *   1. The order's current status decides which transitions exist at all.
 *      That table lives in `order-actions.json` next to this file, and a
 *      backend test pins it against `cfm.domain.ORDER_TRANSITIONS` and against
 *      the routes the API actually publishes, so it cannot drift from the
 *      server without the suite failing. The table holds the structure only.
 *      The name of a status, of a step and of a field is in the language
 *      files, under the code that the table gives.
 *   2. The token's role decides whether writes are possible at all
 *      (`viewer` reads and changes nothing). Site grants need no prediction:
 *      a token writes where it reads, and an order on the board is one the
 *      token could read. If the grants have changed since, the API's 404 is
 *      shown as it came.
 *
 * The permits of an order are listed on its card and follow the same two
 * steps, from `permit-actions.json`, which a backend test pins against
 * `cfm.domain.PERMIT_TRANSITIONS` and the routes of the API. That table also
 * says who takes an action: the requester of the permit, or another user. A
 * start that the API refuses for want of a permit opens the request form, or
 * says that a requested permit waits to be issued.
 *
 * A completed action updates its card from the record the API returned. The
 * board then reads the permits of that order again, and after a refusal the
 * order too, so the card shows what another user changed meanwhile. The other
 * cards are painted from memory and the page never reloads.
 */

import { ApiError, PageError, describeError } from "../api.js";
import { append, badge, data, el, emptyState, phrase, renderMessage, replace } from "../dom.js";
import { tr, trLabel } from "../i18n.js";

const ACTIONS_URL = new URL("../order-actions.json", import.meta.url);
const PERMIT_ACTIONS_URL = new URL("../permit-actions.json", import.meta.url);

/** The key of the form that requests a permit for an order. */
const REQUEST_KEY = "permit:request";

/** The code of the API's refusal to start an order that has no issued permit. */
const PERMIT_REQUIRED = "maintenance_order.permit_required";

async function loadActionTable(url) {
  const response = await fetch(url, { headers: { Accept: "application/json" } });
  if (!response.ok) {
    throw new PageError(tr("board.table_failed", { status: response.status }));
  }
  return response.json();
}

function assetLabel(order, assetsById) {
  const asset = assetsById.get(order.asset_id);
  return asset === undefined ? order.asset_id : `${asset.tag} - ${asset.name}`;
}

/** A field of a form, with its name in the language of the reader. */
function named(field) {
  return field === undefined ? undefined : { ...field, label: tr(`field.${field.name}`) };
}

export async function renderBoard({ session }) {
  const [table, permitTable, orderPage, assetPage, permitPage] = await Promise.all([
    loadActionTable(ACTIONS_URL),
    loadActionTable(PERMIT_ACTIONS_URL),
    session.client.listAll("/maintenance-orders"),
    session.client.listAll("/assets"),
    session.client.listAll("/work-permits"),
  ]);

  const assetsById = new Map(assetPage.items.map((asset) => [asset.id, asset]));
  const orders = new Map(orderPage.items.map((order) => [order.id, order]));
  const permits = new Map(permitPage.items.map((permit) => [permit.id, permit]));
  /** The permits of each order id, oldest first, rebuilt on every paint. */
  const permitsByOrder = new Map();
  /** Per-order result of the last attempted action, kept across re-paints. */
  const flash = new Map();
  /** The open form, so a re-paint does not close it: `{ orderId, key, led }`.
   *
   * `key` names the operation of the form. `led` is true when a refused
   * start opened the form, and the field then takes the focus.
   */
  let openForm = null;
  /** The field of the open form, as the current paint built it. */
  let openField = null;
  /** Order id to focus once the next paint has replaced the cards. */
  let focusAfterPaint = null;
  /** The card element painted for each order id, rebuilt on every paint.
   *
   * Focus restoration reads it: after a paint the old card is detached,
   * so the element to focus is the one this paint just built.
   */
  const cardsById = new Map();

  const container = el("div", { class: "board-root" });
  const header = el("div", {});

  function fieldBody(field, value) {
    if (field === undefined) {
      return undefined;
    }
    return field.required || (value ?? "") !== "" ? { [field.name]: value } : {};
  }

  function mayRequest(order) {
    return session.canWrite && permitTable.request.orderStatuses.includes(order.status);
  }

  /* An operation is one POST that a button on a card sends: a transition of
   * the order, the request for a permit, or a transition of a permit.
   * `done` stores the record that the API returned and `refused` reads its
   * error; each returns the message for the card.
   */

  function orderOperation(order, action) {
    return {
      key: `order:${action.path}`,
      label: tr(`action.order.${action.path}`),
      sending: tr(`sending.order.${action.path}`),
      field: named(action.field),
      fieldLabel: (field) =>
        phrase("board.form.label.order", { field: field.label, title: data(order.title) }),
      url: `/maintenance-orders/${order.id}/${action.path}`,
      body: (value) => fieldBody(action.field, value),
      done: (updated) => {
        orders.set(updated.id, updated);
        return {
          level: "ok",
          heading: tr("board.moved.order", { status: trLabel("order_status", updated.status) }),
        };
      },
      refused: (error) => {
        // The heading of this refusal is in the language files, under its code.
        const message = describeError(error);
        const wantsPermit = error instanceof ApiError && error.errorCode === PERMIT_REQUIRED;
        if (!wantsPermit || !mayRequest(order)) {
          return message;
        }
        const waiting = [...permits.values()].some(
          (permit) => permit.order_id === order.id && permit.status === "requested",
        );
        if (waiting) {
          return { ...message, hint: tr("board.permit.waiting") };
        }
        openForm = { orderId: order.id, key: REQUEST_KEY, led: true };
        return { ...message, hint: tr("board.permit.request_below") };
      },
    };
  }

  function requestOperation(order) {
    const request = permitTable.request;
    return {
      key: REQUEST_KEY,
      label: tr("action.permit.request"),
      sending: tr("sending.permit.request"),
      field: named(request.field),
      hint: tr("board.request.hint"),
      fieldLabel: (field) =>
        phrase("board.form.label.request", { field: field.label, title: data(order.title) }),
      url: "/work-permits",
      body: (value) => ({ order_id: order.id, [request.field.name]: value }),
      done: (permit) => {
        permits.set(permit.id, permit);
        return {
          level: "ok",
          heading: tr("board.request.recorded"),
          hint: tr("board.request.next"),
        };
      },
      refused: describeError,
    };
  }

  function permitOperation(permit, action) {
    return {
      key: `permit:${permit.id}:${action.path}`,
      label: tr(`action.permit.${action.path}`),
      sending: tr(`sending.permit.${action.path}`),
      field: named(action.field),
      fieldLabel: (field) =>
        phrase("board.form.label.permit", { field: field.label, scope: data(permit.scope) }),
      url: `/work-permits/${permit.id}/${action.path}`,
      body: (value) => fieldBody(action.field, value),
      done: (updated) => {
        permits.set(updated.id, updated);
        return {
          level: "ok",
          heading: tr("board.moved.permit", { status: trLabel("permit_status", updated.status) }),
        };
      },
      refused: describeError,
    };
  }

  /* Read again what another user may have changed: the permits of the order,
   * and the order itself when `withOrder` is true. If a read fails, the board
   * keeps the records it has.
   */
  async function readAgain(order, withOrder) {
    try {
      const [permitPage, current] = await Promise.all([
        session.client.listAll("/work-permits", { order_id: order.id }),
        withOrder ? session.client.request(`/maintenance-orders/${order.id}`) : null,
      ]);
      for (const permit of permitPage.items) {
        permits.set(permit.id, permit);
      }
      if (current !== null) {
        orders.set(current.id, current);
      }
    } catch {
      // The card keeps what it shows, and a reload of the page reads it all again.
    }
  }

  function send(order, operation, value) {
    flash.set(order.id, { level: "info", heading: operation.sending });
    openForm = null;
    focusAfterPaint = order.id;
    paint();
    session.client
      .request(operation.url, { method: "POST", body: operation.body(value) })
      .then(async (result) => {
        const message = operation.done(result);
        await readAgain(order, false);
        return message;
      })
      .catch(async (error) => {
        await readAgain(order, true);
        return operation.refused(error);
      })
      .then((message) => {
        flash.set(order.id, message);
      })
      .finally(() => {
        focusAfterPaint = order.id;
        paint();
      });
  }

  function renderForm(order, operation) {
    const inputId = `field-${order.id}-${operation.key.replaceAll(":", "-")}`;
    const led = openForm !== null && openForm.led === true && flash.has(order.id);
    const input = el("textarea", {
      id: inputId,
      rows: "3",
      dir: "auto",
      required: operation.field.required || null,
      "aria-describedby": led ? `${inputId}-hint message-${order.id}` : `${inputId}-hint`,
    });
    openField = input;
    const form = el("form", {
      class: "action-form",
      on: {
        submit: (event) => {
          event.preventDefault();
          send(order, operation, input.value.trim());
        },
      },
    });
    append(form, [
      el("label", { for: inputId }, [operation.fieldLabel(operation.field)]),
      input,
      el("p", {
        id: `${inputId}-hint`,
        class: "muted",
        text:
          operation.hint ??
          tr(operation.field.required ? "board.form.required" : "board.form.optional"),
      }),
      el("div", { class: "action-form__buttons" }, [
        el("button", {
          type: "submit",
          class: "primary",
          text: tr("board.form.confirm", { action: operation.label }),
        }),
        el("button", {
          type: "button",
          text: tr("board.form.discard"),
          on: {
            click: () => {
              openForm = null;
              focusAfterPaint = order.id;
              paint();
            },
          },
        }),
      ]),
    ]);
    return form;
  }

  /** The buttons of some operations of one order, and the open form if it is theirs. */
  function renderOperations(order, operations) {
    if (operations.length === 0) {
      return null;
    }
    const open =
      openForm !== null && openForm.orderId === order.id
        ? (operations.find((operation) => operation.key === openForm.key) ?? null)
        : null;
    return [
      el(
        "div",
        { class: "card__actions" },
        operations.map((operation) =>
          el("button", {
            type: "button",
            text: operation.label,
            "aria-expanded": operation.field === undefined ? null : String(open === operation),
            on: {
              click: () => {
                if (operation.field === undefined) {
                  send(order, operation, null);
                  return;
                }
                openForm =
                  open === operation ? null : { orderId: order.id, key: operation.key, led: false };
                focusAfterPaint = order.id;
                paint();
              },
            },
          }),
        ),
      ),
      open === null ? null : renderForm(order, open),
    ];
  }

  function renderActions(order) {
    const available = table.actions[order.status] ?? [];
    if (available.length === 0) {
      return el("p", {
        class: "muted",
        text: tr("board.final", { status: trLabel("order_status", order.status) }),
      });
    }
    if (!session.canWrite) {
      return null;
    }
    const operations = available.map((action) => orderOperation(order, action));
    if (mayRequest(order)) {
      operations.push(requestOperation(order));
    }
    return renderOperations(order, operations);
  }

  function renderPermit(order, permit) {
    // `canWrite` is only true once /me answered, so the username is known here.
    const offered = session.canWrite
      ? (permitTable.actions[permit.status] ?? []).filter(
          (action) =>
            action.by === undefined ||
            (action.by === "requester") === (permit.requested_by === session.me.username),
        )
      : [];
    return el("li", { class: "permit" }, [
      el("div", { role: "group", "aria-label": tr("board.permit.label", { scope: permit.scope }) }, [
        el("p", { dir: "auto", text: permit.scope }),
        el("div", { class: "card__meta" }, [badge("permit_status", permit.status)]),
        el("p", { class: "muted" }, [
          permit.issued_by === null
            ? phrase("board.permit.requested_by", { requester: data(permit.requested_by) })
            : phrase("board.permit.issued_by", {
                requester: data(permit.requested_by),
                issuer: data(permit.issued_by),
              }),
        ]),
        permit.completion_note
          ? el("p", { class: "muted" }, [
              phrase("board.permit.note", { note: data(permit.completion_note) }),
            ])
          : null,
        renderOperations(
          order,
          offered.map((action) => permitOperation(permit, action)),
        ),
      ]),
    ]);
  }

  function renderPermits(order) {
    const own = permitsByOrder.get(order.id) ?? [];
    if (own.length === 0) {
      return null;
    }
    return [
      el("p", { class: "muted", text: tr("board.permits") }),
      el(
        "ul",
        { class: "permits" },
        own.map((permit) => renderPermit(order, permit)),
      ),
    ];
  }

  function renderCard(order) {
    const message = flash.get(order.id);
    const card = el(
      "article",
      {
        class: "card",
        tabindex: "-1",
        "aria-label": tr("board.card.label", { title: order.title }),
      },
      [
        el("p", { class: "card__title", dir: "auto", text: order.title }),
        el("div", { class: "card__meta" }, [
          badge("order_type", order.order_type),
          badge("order_status", order.status),
        ]),
        el("p", { class: "muted" }, [
          phrase("board.card.asset", { asset: data(assetLabel(order, assetsById)) }),
        ]),
        el("p", { class: "muted" }, [
          phrase("board.card.due", { date: data(order.due_date) }),
        ]),
        order.description ? el("p", { dir: "auto", text: order.description }) : null,
        order.completion_notes
          ? el("p", { class: "muted" }, [
              phrase("board.card.notes", { notes: data(order.completion_notes) }),
            ])
          : null,
        renderPermits(order),
        message ? Object.assign(renderMessage(message), { id: `message-${order.id}` }) : null,
        renderActions(order),
      ],
    );
    cardsById.set(order.id, card);
    return el("li", {}, [card]);
  }

  function paint() {
    cardsById.clear();
    openField = null;
    permitsByOrder.clear();
    for (const permit of permits.values()) {
      if (!permitsByOrder.has(permit.order_id)) {
        permitsByOrder.set(permit.order_id, []);
      }
      permitsByOrder.get(permit.order_id).push(permit);
    }
    for (const own of permitsByOrder.values()) {
      own.sort((left, right) => left.created_at.localeCompare(right.created_at));
    }
    const grouped = new Map(table.statuses.map((status) => [status, []]));
    for (const order of orders.values()) {
      if (!grouped.has(order.status)) {
        grouped.set(order.status, []);
      }
      grouped.get(order.status).push(order);
    }
    replace(
      container,
      [...grouped.entries()].map(([status, columnOrders]) => {
        const label = trLabel("order_status", status);
        columnOrders.sort((left, right) => left.created_at.localeCompare(right.created_at));
        return el("section", { class: "column", "aria-labelledby": `column-${status}` }, [
          el("h3", { class: "column__heading", id: `column-${status}` }, [
            table.statuses.includes(status) ? tr(`board.column.${status}`) : label,
            el("span", { class: "column__count" }, [data(columnOrders.length)]),
            el("code", { class: "column__code", dir: "ltr", text: status }),
          ]),
          columnOrders.length === 0
            ? emptyState(tr("board.empty_column"))
            : el("ul", {}, columnOrders.map(renderCard)),
        ]);
      }),
    );
    if (focusAfterPaint !== null) {
      const card = cardsById.get(focusAfterPaint);
      const led = openForm !== null && openForm.led === true && openForm.orderId === focusAfterPaint;
      focusAfterPaint = null;
      const target = led && openField !== null ? openField : card;
      if (target !== undefined) {
        target.focus();
      }
    }
  }

  replace(header, [
    el("p", { class: "muted", text: tr("board.summary", { total: orderPage.total }) }),
    session.canWrite
      ? null
      : renderMessage({
          level: "info",
          heading: tr("board.read_only.heading"),
          hint: tr("board.read_only.hint"),
        }),
    session.me === null
      ? renderMessage({
          level: "warning",
          heading: tr("board.unknown.heading"),
          hint: phrase("board.unknown.hint", { path: data("/me") }),
        })
      : null,
  ]);

  if (orders.size === 0) {
    return [header, emptyState(tr("board.empty"))];
  }
  paint();
  return [header, container];
}
