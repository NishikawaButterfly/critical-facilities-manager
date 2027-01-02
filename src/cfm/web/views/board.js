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
 * says who takes an action: the requester of the permit, or another user.
 *
 * A completed action updates its card from the record the API returned. The
 * board then reads the permits of that order again, and after a refusal the
 * order too, so the card shows what another user changed meanwhile. From the
 * press until those reads have ended, every control of the card is off, so an
 * action in progress is one request. The other cards are left as they are,
 * with what their reader writes in them, and the page never reloads.
 *
 * What a card advises under a refusal is decided from what that read found. A
 * start that the API refuses for want of a permit opens the request form, or
 * says that a requested permit waits to be issued, or that one is issued now.
 * When the read fails, the card says that it may be out of date and offers to
 * read again.
 */

import { ApiError, NetworkError, NoTokenError, PageError, describeError } from "../api.js";
import {
  append,
  badge,
  data,
  el,
  emptyState,
  identifier,
  phrase,
  renderMessage,
  replace,
} from "../dom.js";
import { tr, trLabel } from "../i18n.js";

const ACTIONS_URL = new URL("../order-actions.json", import.meta.url);
const PERMIT_ACTIONS_URL = new URL("../permit-actions.json", import.meta.url);

/** The key of the form that requests a permit for an order. */
const REQUEST_KEY = "permit:request";

/** The code of the API's refusal to start an order that has no issued permit. */
const PERMIT_REQUIRED = "maintenance_order.permit_required";

/** The statuses whose advice is about the token, its grants or the source of the requests. */
const ACCESS_STATUSES = new Set([401, 404, 429]);

/** What is in progress, by the id of its order: `{ sending, ended }`.
 *
 * `sending` is the message of the card meanwhile, or null while the card is
 * only read again. `ended` is the promise of what came of it. The list belongs
 * to the page and not to one drawing of the board, so a card is still off when
 * the reader leaves the view and comes back.
 */
const underway = new Map();

async function loadActionTable(url) {
  const response = await fetch(url, { headers: { Accept: "application/json" } });
  if (!response.ok) {
    throw new PageError(tr("board.table_failed", { status: response.status }));
  }
  return response.json();
}

function assetLabel(order, assetsById) {
  const asset = assetsById.get(order.asset_id);
  return asset === undefined
    ? identifier(order.asset_id)
    : el("bdi", {}, [identifier(asset.tag, { apart: false }), ` - ${asset.name}`]);
}

/** Whether an error advises something that a read which succeeds shows to be needless. */
function advisesAboutAccess(error) {
  return (
    error instanceof NoTokenError ||
    error instanceof NetworkError ||
    (error instanceof ApiError && ACCESS_STATUSES.has(error.status))
  );
}

/** A refusal without the advice of the page. The sentence of the API stays. */
function withoutAdvice(message) {
  return { ...message, hint: undefined, detail: message.server ? message.detail : "" };
}

/** Whether an answer is a record that belongs to an order: `field` holds the order's id.
 *
 * The board places a record by its status and its creation, so it has both.
 */
function belongsTo(orderId, record, field) {
  return (
    Boolean(record?.id) &&
    record[field] === orderId &&
    typeof record.status === "string" &&
    typeof record.created_at === "string"
  );
}

function byCreation(left, right) {
  return left.created_at.localeCompare(right.created_at);
}

/** A field of a form, with its name in the language of the reader. */
function named(field) {
  return field === undefined ? undefined : { ...field, label: tr(`field.${field.name}`) };
}

export async function renderBoard({ session }) {
  // Listed before the reads: one of these may end while the board loads, and
  // the board then still learns what came of it.
  const inProgress = [...underway];
  const [table, permitTable, orderPage, assetPage, permitPage] = await Promise.all([
    loadActionTable(ACTIONS_URL),
    loadActionTable(PERMIT_ACTIONS_URL),
    session.client.listAll("/maintenance-orders"),
    session.client.listAll("/assets"),
    session.client.listAll("/work-permits"),
  ]);

  const assetsById = new Map(assetPage.items.map((asset) => [asset.id, asset]));
  const orders = new Map(orderPage.items.map((order) => [order.id, order]));
  /** The permits of each order id, by their own id. */
  const permitsByOrder = new Map();
  /** Per-order result of the last attempted action. */
  const flash = new Map();
  /** The refused action of each order id whose last action was refused: `{ key, error }`. */
  const refusals = new Map();
  /** The ids of the orders whose card could not be read again. */
  const outOfDate = new Set();
  /** The open form of each order id: `{ key, led, value }`.
   *
   * `key` names the operation of the form. `led` is true when a refused
   * start opened the form, and the field then takes the focus. `value` is what
   * the reader wrote so far. Opening a form closes the one of another card.
   */
  const openForms = new Map();
  /** What is on the page for each order id: `{ item, card, field, status }`.
   *
   * `item` stands in the list of the column `status`, `card` is the element
   * that takes the focus, and `field` is the one of its open form, if any.
   */
  const drawn = new Map();
  /** The parts of each column by status: `{ section, count, list, empty }`.
   *
   * `empty` is what stands in place of the list when there are no cards.
   */
  const columns = new Map();

  const container = el("div", { class: "board-root" });
  const header = el("div", {});

  function keepPermit(permit) {
    if (!permitsByOrder.has(permit.order_id)) {
      permitsByOrder.set(permit.order_id, new Map());
    }
    permitsByOrder.get(permit.order_id).set(permit.id, permit);
  }

  permitPage.items.forEach(keepPermit);

  function permitsOf(order) {
    return [...(permitsByOrder.get(order.id)?.values() ?? [])].sort(byCreation);
  }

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
   * `gives` says which record the API returns, and `done` reads that record
   * and gives the message for the card.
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
      gives: "order",
      done: (updated) => ({
        level: "ok",
        heading: tr("board.moved.order", { status: trLabel("order_status", updated.status) }),
      }),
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
      gives: "permit",
      done: () => ({
        level: "ok",
        heading: tr("board.request.recorded"),
        hint: tr("board.request.next"),
      }),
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
      gives: "permit",
      done: (updated) => ({
        level: "ok",
        heading: tr("board.moved.permit", { status: trLabel("permit_status", updated.status) }),
      }),
    };
  }

  /* Read again what another user may have changed: the permits of the order,
   * and the order itself when `withOrder` is true. Null says that a read
   * failed, and then nothing of it is kept.
   */
  async function readAgain(order, withOrder) {
    try {
      const [permitPage, current] = await Promise.all([
        session.client.listAll("/work-permits", { order_id: order.id }),
        withOrder ? session.client.request(`/maintenance-orders/${order.id}`) : null,
      ]);
      const own =
        permitPage.items.every((permit) => belongsTo(order.id, permit, "order_id")) &&
        (!withOrder || belongsTo(order.id, current, "id"));
      if (!own) {
        // Not the records of this card: something else than the API answered.
        return null;
      }
      return { order: current, permits: permitPage.items };
    } catch {
      return null;
    }
  }

  /** Send an operation and read its card again. What came of it, and never an error. */
  async function exchange(order, operation, value) {
    let result;
    try {
      result = await session.client.request(operation.url, {
        method: "POST",
        body: operation.body(value),
      });
      const field = operation.gives === "order" ? "id" : "order_id";
      if (!result.id || !belongsTo(order.id, result, field)) {
        // Not a record of this card. An answer that is no JSON at all is null, which has no id.
        throw new TypeError("id");
      }
    } catch (error) {
      return { refusal: { key: operation.key, error }, found: await readAgain(order, true) };
    }
    return { operation, result, found: await readAgain(order, false) };
  }

  /* What a card shows for a refusal. `found` says whether the card was read
   * after it. The advice then follows the order and the permits as they are
   * now, and is left out when they show that there is nothing left to advise.
   */
  function describeRefusal(order, { key, error }, found) {
    const message = describeError(error);
    if (!found) {
      return message;
    }
    if (advisesAboutAccess(error)) {
      return withoutAdvice(message);
    }
    if (!(error instanceof ApiError) || error.errorCode !== PERMIT_REQUIRED) {
      return message;
    }
    // The order may have moved on, and then this start is over.
    const offered = (table.actions[order.status] ?? []).some(
      (action) => `order:${action.path}` === key,
    );
    if (!offered || !mayRequest(order)) {
      return message;
    }
    const statuses = new Set(permitsOf(order).map((permit) => permit.status));
    if (statuses.has("issued")) {
      return { ...message, hint: tr("board.permit.issued") };
    }
    if (statuses.has("requested")) {
      return { ...message, hint: tr("board.permit.waiting") };
    }
    const open = openForms.get(order.id);
    if (open?.key.startsWith("order:") && open.value.trim() !== "") {
      // The card was read later than it was refused, and the reader now writes
      // in a form of the order. That form stays.
      return message;
    }
    const value = open?.key === REQUEST_KEY ? open.value : "";
    openForms.set(order.id, { key: REQUEST_KEY, led: true, value });
    return { ...message, hint: tr("board.permit.request_below") };
  }

  /** Take in what came of an exchange: the records, and then what the card says of them. */
  function takeIn(orderId, { operation, result, refusal, found }) {
    let current = found?.order ?? null;
    if (operation !== undefined) {
      if (operation.gives === "order") {
        current = result;
      } else {
        keepPermit(result);
      }
      flash.set(orderId, operation.done(result));
    }
    if (current !== null) {
      orders.set(orderId, current);
    }
    found?.permits.forEach(keepPermit);
    if (found === null) {
      outOfDate.add(orderId);
    } else if (current !== null) {
      outOfDate.delete(orderId);
    }
    if (refusal !== undefined) {
      refusals.set(orderId, refusal);
    }
    if (refusals.has(orderId)) {
      const order = orders.get(orderId);
      flash.set(orderId, describeRefusal(order, refusals.get(orderId), found !== null));
    }
  }

  /** Show a card as busy until what is in progress has ended, and then what came of it. */
  function follow(orderId, { sending, ended }) {
    if (sending !== null) {
      flash.set(orderId, sending);
    }
    void ended
      .then((outcome) => takeIn(orderId, outcome))
      .catch((error) => {
        // A refusal that the page cannot describe. The controls come back all the same.
        flash.set(orderId, describeError(error));
      })
      .then(() => repaint(orderId));
  }

  /* Start an exchange for a card. While one is in progress the card starts no
   * other: its controls are off, and a press that still arrives does nothing.
   */
  function begin(order, sending, work) {
    if (underway.has(order.id)) {
      return;
    }
    const ended = work().finally(() => underway.delete(order.id));
    underway.set(order.id, { sending, ended });
    follow(order.id, underway.get(order.id));
    repaint(order.id, { takeFocus: true });
  }

  function send(order, operation, value) {
    begin(order, { level: "info", heading: operation.sending }, () => {
      openForms.delete(order.id);
      refusals.delete(order.id);
      return exchange(order, operation, value);
    });
  }

  function readCard(order) {
    begin(order, null, async () => ({ found: await readAgain(order, true) }));
  }

  /** Open a form, or close the one that is open when `form` is null. */
  function showForm(order, form) {
    if (underway.has(order.id)) {
      return;
    }
    const others = [...openForms.keys()].filter((orderId) => orderId !== order.id);
    if (form === null) {
      openForms.delete(order.id);
    } else {
      others.forEach((orderId) => openForms.delete(orderId));
      openForms.set(order.id, form);
      others.forEach((orderId) => repaint(orderId));
    }
    repaint(order.id, { takeFocus: true });
  }

  function renderForm(order, operation) {
    const inputId = `field-${order.id}-${operation.key.replaceAll(":", "-")}`;
    const form = openForms.get(order.id);
    const off = underway.has(order.id);
    const input = el("textarea", {
      id: inputId,
      rows: "3",
      dir: "auto",
      required: operation.field.required || null,
      disabled: off,
      "aria-describedby": form.led ? `${inputId}-hint message-${order.id}` : `${inputId}-hint`,
      on: {
        input: () => {
          form.value = input.value;
        },
      },
    });
    input.value = form.value;
    const element = el("form", {
      class: "action-form",
      on: {
        submit: (event) => {
          event.preventDefault();
          send(order, operation, input.value.trim());
        },
      },
    });
    append(element, [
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
          disabled: off,
          text: tr("board.form.confirm", { action: operation.label }),
        }),
        el("button", {
          type: "button",
          disabled: off,
          text: tr("board.form.discard"),
          on: {
            click: () => {
              showForm(order, null);
            },
          },
        }),
      ]),
    ]);
    return { element, input };
  }

  /** The buttons of some operations of one order, and the open form if it is theirs. */
  function renderOperations(order, operations) {
    if (operations.length === 0) {
      return null;
    }
    const key = openForms.get(order.id)?.key;
    const open = operations.find((operation) => operation.key === key) ?? null;
    const form = open === null ? null : renderForm(order, open);
    if (form !== null) {
      drawn.get(order.id).field = form.input;
    }
    return [
      el(
        "div",
        { class: "card__actions" },
        operations.map((operation) =>
          el("button", {
            type: "button",
            disabled: underway.has(order.id),
            text: operation.label,
            "aria-expanded": operation.field === undefined ? null : String(open === operation),
            on: {
              click: () => {
                if (operation.field === undefined) {
                  send(order, operation, null);
                  return;
                }
                showForm(
                  order,
                  open === operation ? null : { key: operation.key, led: false, value: "" },
                );
              },
            },
          }),
        ),
      ),
      form === null ? null : form.element,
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
            ? phrase("board.permit.requested_by", { requester: identifier(permit.requested_by) })
            : phrase("board.permit.issued_by", {
                requester: identifier(permit.requested_by),
                issuer: identifier(permit.issued_by),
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
    const own = permitsOf(order);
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

  /** Say that the card could not be read again, and offer to do it. */
  function renderOutOfDate(order) {
    const reading = underway.get(order.id)?.sending === null;
    const notice = renderMessage({ level: "warning", heading: tr("board.out_of_date") });
    return append(notice, [
      el("button", {
        type: "button",
        disabled: underway.has(order.id),
        text: tr(reading ? "view.loading" : "board.read_again"),
        on: {
          click: () => {
            readCard(order);
          },
        },
      }),
    ]);
  }

  /** Build the card of an order and note it in `drawn`. Its place is up to the caller. */
  function renderCard(order) {
    const entry = { item: null, card: null, field: null, status: order.status };
    drawn.set(order.id, entry);
    const message = flash.get(order.id);
    entry.card = el(
      "article",
      {
        class: "card",
        tabindex: "-1",
        "aria-label": tr("board.card.label", { title: order.title }),
        "aria-busy": underway.has(order.id) ? "true" : null,
      },
      [
        el("p", { class: "card__title", dir: "auto", text: order.title }),
        el("div", { class: "card__meta" }, [
          badge("order_type", order.order_type),
          badge("order_status", order.status),
        ]),
        el("p", { class: "muted" }, [
          phrase("board.card.asset", { asset: assetLabel(order, assetsById) }),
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
        outOfDate.has(order.id) ? renderOutOfDate(order) : null,
        renderActions(order),
      ],
    );
    entry.item = el("li", {}, [entry.card]);
    return entry;
  }

  /** The column of a status. One that the table does not know is added at the end. */
  function columnOf(status) {
    if (!columns.has(status)) {
      const count = el("span", { class: "column__count" });
      const section = el("section", { class: "column", "aria-labelledby": `column-${status}` }, [
        el("h3", { class: "column__heading", id: `column-${status}` }, [
          table.statuses.includes(status)
            ? tr(`board.column.${status}`)
            : trLabel("order_status", status),
          count,
          el("code", { class: "column__code", dir: "ltr", text: status }),
        ]),
      ]);
      columns.set(status, { section, count, list: el("ul", {}), empty: null });
      append(container, section);
    }
    return columns.get(status);
  }

  /** Show how many cards a column has, and its list or that it is empty. */
  function settleColumn(status) {
    const column = columnOf(status);
    const total = column.list.childNodes.length;
    replace(column.count, data(total));
    if (total === 0 && column.empty === null) {
      column.empty = emptyState(tr("board.empty_column"));
      column.list.remove();
      append(column.section, column.empty);
    } else if (total > 0 && column.list.parentNode === null) {
      column.empty?.remove();
      column.empty = null;
      append(column.section, column.list);
    }
  }

  /* Build one card again, in the column of its order. Every other element of
   * the board stays in the page, with its focus and with what was written in it.
   *
   * The new card takes the focus that the old one had, or that nothing has.
   * An answer does not take it from another part of the page. `takeFocus` is
   * for a press on the card itself: some browsers give a pressed button no focus.
   */
  function repaint(orderId, { takeFocus = false } = {}) {
    const before = drawn.get(orderId);
    const order = orders.get(orderId);
    const { activeElement } = document;
    const focus =
      takeFocus ||
      activeElement === null ||
      activeElement === document.body ||
      before.item.contains(activeElement);
    const { item, card, field, status } = renderCard(order);
    const beside = [...orders.values()].filter((other) => other.status === status).sort(byCreation);
    const next = beside[beside.indexOf(order) + 1];
    before.item.remove();
    columnOf(status).list.insertBefore(item, next === undefined ? null : drawn.get(next.id).item);
    settleColumn(before.status);
    settleColumn(status);
    if (focus) {
      (openForms.get(orderId)?.led && field !== null ? field : card).focus();
    }
  }

  function paint() {
    table.statuses.forEach(columnOf);
    for (const order of [...orders.values()].sort(byCreation)) {
      columnOf(order.status).list.append(renderCard(order).item);
    }
    [...columns.keys()].forEach(settleColumn);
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
  for (const [orderId, exchanged] of inProgress) {
    if (orders.has(orderId)) {
      follow(orderId, exchanged);
    }
  }
  paint();
  return [header, container];
}
