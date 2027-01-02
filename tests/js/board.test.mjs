/* How a card of the order board handles an action, on the page of `page.mjs`.
 *
 * One request for each action in progress, an advice that follows what the
 * card then reads, and a card that says so when it could not be read again.
 */

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  PretendApi,
  aPermit,
  anOrder,
  drawCode,
  drawIdentifier,
  drawSentence,
  drawingScripts,
  idle,
  json,
  noAnswer,
  openBoard,
  press,
  problem,
  sentence,
  webPage,
  wholeIn,
} from "./page.mjs";

const START = "Start";
const PERMITS = "GET /work-permits";
const READ_AGAIN = "Read again";

/** Each test has orders of its own: the scripts stay loaded between two tests. */
let made = 0;
function newId() {
  made += 1;
  return `order-${made}`;
}

/** A board with one scheduled order, its issued permit, and a second order. */
async function scheduledOrder() {
  const id = newId();
  const other = newId();
  const api = new PretendApi({
    orders: [anOrder(id, "scheduled"), anOrder(other, "in_progress")],
    permits: [aPermit(`permit-of-${id}`, id, "issued")],
  });
  const board = await openBoard(api);
  api.requests.length = 0;
  return { id, api, board, card: board.card(id), other: board.card(other) };
}

function assertOff(card, when) {
  const on = card.controls.filter((control) => !control.disabled).map((node) => node.textContent);
  assert.ok(card.controls.length > 0, `the card has no controls ${when}`);
  assert.deepEqual(on, [], `these controls are on ${when}`);
  assert.equal(card.busy, true, `the card does not say that it is busy ${when}`);
}

function assertOn(card, when) {
  const off = card.controls.filter((control) => control.disabled).map((node) => node.textContent);
  assert.ok(card.controls.length > 0, `the card has no controls ${when}`);
  assert.deepEqual(off, [], `these controls are off ${when}`);
  assert.equal(card.busy, false, `the card says that it is busy ${when}`);
}

/* ---------- one request for each action in progress ---------- */

test("a second press of an action sends nothing while the first has no answer", async () => {
  const { id, api, card } = await scheduledOrder();
  const release = api.hold(`POST /maintenance-orders/${id}/start`);
  const first = card.control(START);
  press(first);
  press(first);
  card.press(START);
  await idle();
  assert.deepEqual(api.sent("POST"), [`POST /maintenance-orders/${id}/start`]);
  await release();
  assert.deepEqual(api.sent("POST"), [`POST /maintenance-orders/${id}/start`]);
  assert.equal(card.column, "in_progress");
});

test("another action of the same card sends nothing and opens nothing meanwhile", async () => {
  const { id, api, card } = await scheduledOrder();
  const release = api.hold(`POST /maintenance-orders/${id}/start`);
  // The controls as the reader had them, and as the card has them after the press.
  const before = card.controls;
  card.press(START);
  for (const control of [...before, ...card.controls]) {
    press(control);
  }
  await idle();
  assert.deepEqual(api.sent("POST"), [`POST /maintenance-orders/${id}/start`]);
  assert.equal(card.form, null, "a form opened while the action was in progress");
  await release();
  assert.equal(card.form, null, "a press made meanwhile opened a form afterwards");
});

test("a form that is submitted twice sends its action once", async () => {
  const { id, api, card } = await scheduledOrder();
  const release = api.hold(`POST /maintenance-orders/${id}/cancel`);
  card.press("Cancel");
  card.type("Planned for another day.");
  const { form } = card;
  form.dispatch("submit");
  form.dispatch("submit");
  await idle();
  assert.deepEqual(api.sent("POST"), [`POST /maintenance-orders/${id}/cancel`]);
  await release();
  assert.equal(card.column, "cancelled");
});

test("a step of a permit switches off the order of its card too", async () => {
  const { id, api, card } = await scheduledOrder();
  const revoke = `POST /work-permits/permit-of-${id}/revoke`;
  const release = api.hold(revoke);
  card.press("Revoke permit");
  card.press("Confirm Revoke permit");
  await idle();
  assertOff(card, "while a step of its permit is in progress");
  card.press(START);
  await idle();
  assert.deepEqual(api.sent("POST"), [revoke]);
  await release();
  assertOn(card, "after the step of its permit");
  assert.deepEqual(card.permits, ["revoked"]);
});

test("the controls are off until the reads that follow the answer have ended", async () => {
  const { id, api, card, other } = await scheduledOrder();
  const answer = api.hold(`POST /maintenance-orders/${id}/start`);
  const read = api.hold(PERMITS);
  assertOn(card, "before the action");
  card.press(START);
  await idle();
  assertOff(card, "while the action has no answer");
  assert.deepEqual(card.messages, [[sentence("sending.order.start")]]);
  assertOn(other, "while another card is busy");
  await answer();
  assertOff(card, "while the card is read again");
  card.press(START);
  await idle();
  assert.equal(api.sent("POST").length, 1);
  await read();
  assertOn(card, "after the reads");
});

const OUTCOMES = {
  "a success": {},
  "a refusal": { answer: () => problem(409, "maintenance_order.mutual_exclusion_conflict", "No.") },
  "an answer that is not JSON": { answer: () => webPage(200) },
  "an answer that breaks off": {
    answer: () =>
      new Response('{"id": ', { headers: { "content-type": "application/json" } }),
  },
  "an error that is not JSON": { answer: () => webPage(502) },
  "an answer that is the record of another order": {
    answer: () => json(200, anOrder("of-another-card", "in_progress")),
  },
  "an answer with half a record": {
    answer: (_, id) => json(200, { id, created_at: "2027-01-02T00:00:00Z" }),
  },
  "a refusal that is not as the API writes it": {
    answer: () => problem(422, "request.invalid", "No.", { invalid_params: "scope" }),
  },
  "a network failure": { answer: noAnswer },
  "a success and a read that fails": { read: noAnswer },
  "a success and a read that is not JSON": { read: () => webPage(200) },
  "a success and a read that holds no record": {
    read: () => json(200, { items: [null], total: 1 }),
  },
  "a success and a read that holds half a permit": {
    read: (_, id) => json(200, { items: [{ id: "a-permit", order_id: id, status: "issued" }], total: 1 }),
  },
  "a refusal and reads that fail": {
    answer: () => problem(409, "maintenance_order.mutual_exclusion_conflict", "No."),
    read: () => problem(503, "service.unavailable", "Not now."),
  },
  "a network failure and reads that fail": { answer: noAnswer, read: noAnswer },
};

for (const [name, { answer, read }] of Object.entries(OUTCOMES)) {
  test(`the controls come back after ${name}, with the focus on the card`, async () => {
    const { id, api, card } = await scheduledOrder();
    if (answer !== undefined) {
      api.reply(`POST /maintenance-orders/${id}/start`, (usual) => answer(usual, id));
    }
    if (read !== undefined) {
      const reply = (usual) => read(usual, id);
      api.reply(PERMITS, reply);
      api.reply(`GET /maintenance-orders/${id}`, reply);
    }
    const release = api.hold(`POST /maintenance-orders/${id}/start`);
    card.press(START);
    await idle();
    assertOff(card, "while the action has no answer");
    assert.ok(card.hasFocus, "the focus left the card when its controls went off");
    await release();
    assertOn(card, `after ${name}`);
    assert.ok(card.hasFocus, "the focus left the card when its controls came back");
    assert.notDeepEqual(card.messages[0], [sentence("sending.order.start")]);
  });
}

test("an answer that is not the record of the card leaves the card as it was read", async () => {
  const { id, api, card } = await scheduledOrder();
  const unexpected = sentence("error.unexpected.heading");
  const steps = [
    [`POST /maintenance-orders/${id}/start`, anOrder("of-another-card", "in_progress"), [START]],
    [
      `POST /work-permits/permit-of-${id}/revoke`,
      aPermit("a-permit", "of-another-card", "revoked"),
      ["Revoke permit", "Confirm Revoke permit"],
    ],
  ];
  for (const [request, answer, presses] of steps) {
    api.reply(request, () => json(200, answer));
    presses.forEach((name) => card.press(name));
    await idle();
    assertOn(card, `after ${request}`);
    assert.equal(card.column, "scheduled");
    assert.deepEqual(card.permits, ["issued"]);
    assert.equal(card.messages.length, 1);
    assert.equal(card.messages[0][0], unexpected);
  }
});

test("a read that holds the permit of another order is a read that failed", async () => {
  const { api, card } = await scheduledOrder();
  api.reply(PERMITS, () =>
    json(200, { items: [aPermit("a-permit", "of-another-card", "issued")], total: 1 }),
  );
  card.press(START);
  await idle();
  assert.equal(card.messages.length, 2, "nothing on the card says that it may be out of date");
  assert.deepEqual(card.messages[1], [sentence("board.out_of_date")]);
  assert.deepEqual(card.permits, ["issued"]);
});

test("the reads that follow an action are the ones of before", async () => {
  const { id, api, card } = await scheduledOrder();
  card.press(START);
  await idle();
  assert.deepEqual(api.requests, [`POST /maintenance-orders/${id}/start`, PERMITS]);

  api.requests.length = 0;
  api.reply(`POST /maintenance-orders/${id}/cancel`, () =>
    problem(409, "maintenance_order.open_permit", "Close the permit."),
  );
  card.press("Cancel");
  card.press("Confirm Cancel");
  await idle();
  assert.deepEqual(api.requests, [
    `POST /maintenance-orders/${id}/cancel`,
    PERMITS,
    `GET /maintenance-orders/${id}`,
  ]);
});

test("an answer leaves what the reader writes on another card, and the focus there", async () => {
  const { id, api, card, other } = await scheduledOrder();
  const release = api.hold(`POST /maintenance-orders/${id}/start`);
  card.press(START);
  await idle();
  other.press("Complete");
  other.type("The fan module is replaced.");
  await release();
  assert.equal(card.column, "in_progress");
  assert.equal(other.field?.value, "The fan module is replaced.");
  assert.equal(document.activeElement, other.field, "the answer took the focus to its own card");
});

test("a press takes the focus to its card, and a form closes the one of another", async () => {
  const { card, other } = await scheduledOrder();
  other.press("Complete");
  // Some browsers give a button no focus when it is pressed.
  document.activeElement = document.body;
  card.control("Cancel").dispatch("click");
  assert.equal(other.form, null);
  assert.notEqual(card.form, null);
  assert.ok(card.hasFocus, "the card that was pressed has no focus");
  other.control("Complete").focus();
  card.control(START).dispatch("click");
  assert.ok(card.hasFocus, "the card that was pressed has no focus");
  await idle();
});

test("two cards can have an action in progress at the same time", async () => {
  const { id, api, card, other } = await scheduledOrder();
  const release = api.hold(`POST /maintenance-orders/${id}/start`);
  card.press(START);
  await idle();
  other.press("Cancel");
  other.press("Confirm Cancel");
  await idle();
  assert.equal(other.column, "cancelled");
  assertOff(card, "while its own action is in progress");
  await release();
  assertOn(card, "after its own action");
  assert.equal(api.sent("POST").length, 2);
});

test("a card stays off when the view is drawn again during its action", async () => {
  const { id, api, card } = await scheduledOrder();
  const release = api.hold(`POST /maintenance-orders/${id}/start`);
  card.press(START);
  await idle();
  const again = (await openBoard(api, { again: true })).card(id);
  assertOff(again, "on the view that was drawn again");
  again.press(START);
  await idle();
  assert.deepEqual(api.sent("POST"), [`POST /maintenance-orders/${id}/start`]);
  await release();
  assertOn(again, "after the action, on the view that was drawn again");
  assert.equal(again.column, "in_progress");
  assert.deepEqual(again.messages, [[sentence("board.moved.order", { status: "in_progress" })]]);
});

test("a card that moves takes its place by creation, and both columns count again", async () => {
  const [first, moved, last] = [newId(), newId(), newId()];
  const at = (day) => ({ created_at: `2027-01-0${day}T00:00:00Z` });
  const api = new PretendApi({
    orders: [
      anOrder(last, "scheduled", at(3)),
      anOrder(moved, "draft", at(2)),
      anOrder(first, "scheduled", at(1)),
    ],
  });
  const board = await openBoard(api);
  const heading = (status, count) => `${sentence(`board.column.${status}`)}${count}${status}`;
  const titles = (...ids) => ids.map((id) => `Title of ${id}`);
  const empty = sentence("board.empty_column");
  assert.deepEqual(board.column("draft"), [heading("draft", 1), ...titles(moved)]);
  assert.deepEqual(board.column("scheduled"), [heading("scheduled", 2), ...titles(first, last)]);

  board.card(moved).press("Schedule");
  await idle();
  assert.deepEqual(board.column("draft"), [heading("draft", 0), empty]);
  assert.deepEqual(board.column("scheduled"), [
    heading("scheduled", 3),
    ...titles(first, moved, last),
  ]);

  board.card(first).press("Cancel");
  board.card(first).press("Confirm Cancel");
  await idle();
  assert.deepEqual(board.column("scheduled"), [heading("scheduled", 2), ...titles(moved, last)]);
  assert.deepEqual(board.column("cancelled"), [heading("cancelled", 1), ...titles(first)]);
});

/* ---------- the advice after a refusal ---------- */

const REFUSED_START = {
  request: "start",
  status: 409,
  code: "maintenance_order.permit_required",
  detail: "The order has no issued work permit.",
  heading: "error.code.maintenance_order.permit_required",
};

/* Each refusal for which the page has an advice or a form, with the states that
 * the read after it can find. `advice` is the sentence that the card shows, and
 * `form` says whether the form to request a permit is open.
 */
const ADVICE = [
  ...[
    { found: "no permit", permits: [], advice: "board.permit.request_below", form: true },
    {
      found: "permits that have all ended",
      permits: ["closed", "revoked", "withdrawn", "declined"],
      advice: "board.permit.request_below",
      form: true,
    },
    { found: "a requested permit", permits: ["requested"], advice: "board.permit.waiting" },
    { found: "an issued permit", permits: ["issued"], advice: "board.permit.issued" },
    {
      found: "a requested permit and an issued one",
      permits: ["requested", "issued"],
      advice: "board.permit.issued",
    },
    { found: "the order started, with its permit", order: "in_progress", permits: ["issued"] },
    { found: "the order started, without a permit", order: "in_progress", permits: [] },
    { found: "the order cancelled", order: "cancelled", permits: [] },
    { found: "the order done", order: "done", permits: ["closed"] },
  ].map((state) => ({ ...REFUSED_START, ...state })),

  // The API says what to do, and the page adds no advice of its own.
  ...["complete", "cancel"].flatMap((request) =>
    [["issued"], ["closed"], []].map((permits) => ({
      request,
      from: "in_progress",
      status: 409,
      code: "maintenance_order.open_permit",
      detail: "Close or revoke the permit first.",
      heading: "error.status.409",
      found: permits.length === 0 ? "no permit" : `a permit that is ${permits[0]}`,
      permits,
    })),
  ),
  {
    ...REFUSED_START,
    code: "maintenance_order.invalid_transition",
    detail: "The status cannot change.",
    heading: "error.status.409",
    found: "the order started",
    order: "in_progress",
    permits: ["issued"],
  },

  // The page advises about the token, its grants or the connection, and a read
  // that succeeds with the same token shows that there is nothing left to do.
  {
    ...REFUSED_START,
    status: 401,
    code: "auth.invalid_token",
    detail: "The token was rejected.",
    heading: "error.status.401",
    found: "the order, with the same token",
    permits: ["issued"],
  },
  {
    ...REFUSED_START,
    status: 404,
    code: "maintenance_order.not_found",
    detail: "The order was not found.",
    heading: "error.status.404",
    found: "the order",
    permits: ["issued"],
  },
  {
    ...REFUSED_START,
    status: 429,
    code: "auth.rate_limited",
    detail: "Too many failures.",
    heading: "error.status.429",
    found: "the order, with the same token",
    permits: ["issued"],
  },

  // A role that may not write may still read, so this read says nothing of the advice.
  {
    ...REFUSED_START,
    status: 403,
    code: "auth.forbidden",
    detail: "The role may not write.",
    heading: "error.status.403",
    found: "the order",
    permits: ["issued"],
    advice: "error.hint.status.403",
  },
];

for (const entry of ADVICE) {
  const { request, from = "scheduled", order = from, status, code, detail, permits } = entry;
  const given = entry.form ? "the form" : entry.advice ? "an advice" : "no advice";
  test(`a ${request} refused with ${code}, then ${entry.found}: ${given}`, async () => {
    const id = newId();
    const api = new PretendApi({ orders: [anOrder(id, from)] });
    const card = (await openBoard(api)).card(id);
    api.reply(`POST /maintenance-orders/${id}/${request}`, () => {
      // Another user is quicker: the read after the refusal finds this.
      api.orders.set(id, anOrder(id, order));
      permits.forEach((state, place) => {
        api.permits.set(`${id}-${place}`, aPermit(`${id}-${place}`, id, state));
      });
      return problem(status, code, detail);
    });
    if (request === "start") {
      card.press(START);
    } else {
      const name = request === "complete" ? "Complete" : "Cancel";
      card.press(name);
      card.type("The reader writes this.");
      card.press(`Confirm ${name}`);
    }
    await idle();

    assert.equal(card.column, order);
    assert.deepEqual(card.permits, permits);
    assert.equal(card.form !== null, entry.form === true, "the form to request a permit");
    if (entry.form) {
      assert.equal(document.activeElement, card.field, "the field of the form has no focus");
    }
    for (const key of ["board.permit.request_below", "board.permit.waiting"]) {
      const shown = card.messages[0].includes(sentence(key));
      assert.equal(shown, entry.advice === key, `the advice ${key}`);
    }
    assert.deepEqual(card.messages, [
      [
        sentence(entry.heading),
        ...(entry.advice === undefined ? [] : [sentence(entry.advice)]),
        detail,
        code,
      ],
    ]);
  });
}

test("a lost connection gives no advice once the card has been read again", async () => {
  const { id, api, card } = await scheduledOrder();
  api.reply(`POST /maintenance-orders/${id}/start`, () => {
    // The API got the request, and its answer did not arrive.
    api.orders.set(id, anOrder(id, "in_progress"));
    return noAnswer();
  });
  card.press(START);
  await idle();
  assert.equal(card.column, "in_progress");
  assert.deepEqual(card.messages, [[sentence("error.network.heading")]]);
});

test("the advice about a field that the API rejects stays", async () => {
  const id = newId();
  const api = new PretendApi({ orders: [anOrder(id, "scheduled")] });
  const card = (await openBoard(api)).card(id);
  api.reply("POST /work-permits", () =>
    problem(422, "request.invalid", "The request is not valid.", {
      invalid_params: [{ name: "scope", reason: "too long" }],
    }),
  );
  card.press("Request permit");
  card.type("The reader writes this.");
  card.press("Confirm Request permit");
  await idle();
  assert.deepEqual(card.messages, [
    [
      sentence("error.status.422"),
      "scope: too long",
      "The request is not valid.",
      "request.invalid",
    ],
  ]);
});

/* ---------- a card that could not be read again ---------- */

const notice = () => [sentence("board.out_of_date")];

test("a card that an action changed says so when it could not be read again", async () => {
  const { id, api, card } = await scheduledOrder();
  api.reply(PERMITS, noAnswer);
  card.press(START);
  await idle();
  const moved = [sentence("board.moved.order", { status: "in_progress" })];
  assert.equal(card.messages.length, 2, "nothing on the card says that it may be out of date");
  assert.deepEqual(card.messages, [moved, notice()]);

  // It fails again, and the notice and the control stay.
  api.requests.length = 0;
  card.press(READ_AGAIN);
  await idle();
  assert.deepEqual(api.requests, [PERMITS, `GET /maintenance-orders/${id}`]);
  assert.deepEqual(card.messages, [moved, notice()]);
  assertOn(card, "after a read that failed again");
  assert.ok(card.hasFocus, "the focus left the card");

  // It succeeds, and the card shows what it found.
  api.reply(PERMITS, null);
  api.permits.set(`permit-of-${id}`, aPermit(`permit-of-${id}`, id, "closed"));
  api.orders.set(id, anOrder(id, "done"));
  api.requests.length = 0;
  card.press(READ_AGAIN);
  await idle();
  assert.deepEqual(api.requests, [PERMITS, `GET /maintenance-orders/${id}`]);
  assert.deepEqual(card.messages, [moved]);
  assert.equal(card.column, "done");
  assert.deepEqual(card.permits, ["closed"]);
  assert.ok(card.hasFocus, "the focus left the card");
});

test("a card whose order alone could not be read says so as well", async () => {
  for (const failure of [noAnswer, () => webPage(200), () => problem(404, "x.not_found", "No.")]) {
    const { id, api, card } = await scheduledOrder();
    api.reply(`POST /maintenance-orders/${id}/start`, () =>
      problem(409, "maintenance_order.invalid_transition", "The status cannot change."),
    );
    api.reply(`GET /maintenance-orders/${id}`, failure);
    card.press(START);
    await idle();
    assert.equal(card.messages.length, 2, "nothing on the card says that it may be out of date");
    assert.deepEqual(card.messages[1], notice());
  }
});

test("a refusal stays, and its advice waits for a read that succeeds", async () => {
  const id = newId();
  const api = new PretendApi({ orders: [anOrder(id, "scheduled")] });
  const card = (await openBoard(api)).card(id);
  const refusal = [
    sentence("error.code.maintenance_order.permit_required"),
    "The order has no issued work permit.",
    "maintenance_order.permit_required",
  ];
  api.reply(`POST /maintenance-orders/${id}/start`, () => problem(409, refusal[2], refusal[1]));
  api.reply(PERMITS, () => json(503, {}));
  card.press(START);
  await idle();
  assert.equal(card.form, null, "a form opened for a state that was not read");
  assert.deepEqual(card.messages, [refusal, notice()]);

  card.press(READ_AGAIN);
  await idle();
  assert.equal(card.form, null, "a form opened for a state that was not read");
  assert.deepEqual(card.messages, [refusal, notice()]);

  api.reply(PERMITS, null);
  api.requests.length = 0;
  card.press(READ_AGAIN);
  await idle();
  assert.deepEqual(api.sent("POST"), [], "the control sent the action again");
  assert.deepEqual(card.messages, [
    [refusal[0], sentence("board.permit.request_below"), refusal[1], refusal[2]],
  ]);
  assert.equal(document.activeElement, card.field, "the field of the form has no focus");
});

test("the advice about the connection stays while the card cannot be read", async () => {
  const { id, api, card } = await scheduledOrder();
  const start = `POST /maintenance-orders/${id}/start`;
  for (const request of [start, PERMITS]) {
    api.reply(request, noAnswer);
  }
  card.press(START);
  await idle();
  assert.equal(card.messages.length, 2, "nothing on the card says that it may be out of date");
  assert.deepEqual(card.messages, [
    [sentence("error.network.heading"), sentence("error.network.detail")],
    notice(),
  ]);
  api.reply(PERMITS, null);
  card.press(READ_AGAIN);
  await idle();
  assert.deepEqual(card.messages, [[sentence("error.network.heading")]]);
});

test("the advice to enter a token stays until the card is read with one", async () => {
  const { api, card } = await scheduledOrder();
  // Another tab of the same browser forgets the token, and then has one again.
  window.localStorage.removeItem("cfm.api-token");
  card.press(START);
  await idle();
  const heading = sentence("error.no_token.heading");
  assert.deepEqual(api.requests, []);
  assert.equal(card.messages.length, 2, "nothing on the card says that it may be out of date");
  assert.deepEqual(card.messages, [[heading, sentence("error.no_token.detail")], notice()]);
  window.localStorage.setItem("cfm.api-token", "a-token");
  card.press(READ_AGAIN);
  await idle();
  assert.deepEqual(card.messages, [[heading]]);
});

test("a scope that is being written is kept when the card is read again", async () => {
  const id = newId();
  const api = new PretendApi({ orders: [anOrder(id, "scheduled")] });
  const card = (await openBoard(api)).card(id);
  api.reply(`POST /maintenance-orders/${id}/start`, () =>
    problem(409, "maintenance_order.permit_required", "No permit."),
  );
  api.reply(PERMITS, noAnswer);
  card.press(START);
  await idle();
  assert.equal(card.messages.length, 2, "nothing on the card says that it may be out of date");
  card.press("Request permit");
  card.type("The scope that the reader writes.");
  api.reply(PERMITS, null);
  card.press(READ_AGAIN);
  await idle();
  assert.equal(card.messages.length, 1);
  assert.equal(card.field?.value, "The scope that the reader writes.");
});

test("a note that is being written for the order is kept when the card is read again", async () => {
  const id = newId();
  const api = new PretendApi({ orders: [anOrder(id, "scheduled")] });
  const card = (await openBoard(api)).card(id);
  const refusal = [
    sentence("error.code.maintenance_order.permit_required"),
    "No permit.",
    "maintenance_order.permit_required",
  ];
  api.reply(`POST /maintenance-orders/${id}/start`, () => problem(409, refusal[2], refusal[1]));
  api.reply(PERMITS, noAnswer);
  card.press(START);
  await idle();
  assert.equal(card.messages.length, 2, "nothing on the card says that it may be out of date");
  card.press("Cancel");
  card.type("The reason that the reader writes.");
  api.reply(PERMITS, null);
  card.press(READ_AGAIN);
  await idle();
  // The card does not speak of a form below that it has not opened.
  assert.deepEqual(card.messages, [refusal]);
  assert.equal(card.field?.value, "The reason that the reader writes.");
  assert.notEqual(card.control("Confirm Cancel"), null);
  assert.ok(card.hasFocus, "the focus left the card");
  assert.notEqual(document.activeElement, card.field, "the read moved the focus to the field");
});

test("a form of the order with nothing in it gives way to the form for a permit", async () => {
  const id = newId();
  const api = new PretendApi({ orders: [anOrder(id, "scheduled")] });
  const card = (await openBoard(api)).card(id);
  api.reply(`POST /maintenance-orders/${id}/start`, () =>
    problem(409, "maintenance_order.permit_required", "No permit."),
  );
  api.reply(PERMITS, noAnswer);
  card.press(START);
  await idle();
  assert.equal(card.messages.length, 2, "nothing on the card says that it may be out of date");
  card.press("Cancel");
  api.reply(PERMITS, null);
  card.press(READ_AGAIN);
  await idle();
  assert.ok(card.messages[0].includes(sentence("board.permit.request_below")));
  assert.notEqual(card.control("Confirm Request permit"), null);
});

test("the control that reads again is off while its read is in progress", async () => {
  const { api, card, other } = await scheduledOrder();
  api.reply(PERMITS, noAnswer);
  card.press(START);
  await idle();
  const release = api.hold(PERMITS);
  // What the reader was writing on the card is kept across the read.
  card.press("Complete");
  card.type("The reader writes this.");
  api.requests.length = 0;
  const control = card.control(READ_AGAIN);
  press(control);
  press(control);
  for (const each of card.controls) {
    press(each);
  }
  await idle();
  assertOff(card, "while the card is read again");
  assertOn(other, "while another card is read again");
  assert.ok(card.hasFocus, "the focus left the card");
  assert.equal(api.requests.length, 2, "the card was read twice");
  await release();
  assertOn(card, "after the read");
  assert.equal(card.field?.value, "The reader writes this.");
  assert.equal(api.requests.length, 2, "the card was read twice");
});

test("an action on a card that is out of date reads it, and the notice goes", async () => {
  const { api, card } = await scheduledOrder();
  api.reply(PERMITS, noAnswer);
  card.press(START);
  await idle();
  assert.equal(card.messages.length, 2, "nothing on the card says that it may be out of date");
  api.reply(PERMITS, null);
  card.press("Cancel");
  card.press("Confirm Cancel");
  await idle();
  assert.equal(api.sent("POST").length, 2);
  assert.deepEqual(card.messages, [[sentence("board.moved.order", { status: "cancelled" })]]);
  assert.equal(card.column, "cancelled");
});

test("the notice stays after a step of a permit, which does not read the order", async () => {
  const { id, api, card } = await scheduledOrder();
  const start = `POST /maintenance-orders/${id}/start`;
  api.reply(start, () => problem(409, "maintenance_order.invalid_transition", "No."));
  api.reply(`GET /maintenance-orders/${id}`, noAnswer);
  card.press(START);
  await idle();
  card.press("Revoke permit");
  card.press("Confirm Revoke permit");
  await idle();
  assert.equal(card.messages.length, 2, "nothing on the card says that it may be out of date");
  assert.deepEqual(card.messages, [
    [sentence("board.moved.permit", { status: "revoked" })],
    notice(),
  ]);
});

/* ---------- the code under a refusal ---------- */

/** The pieces of a code between the places where it may break. */
function piecesOf(node) {
  const pieces = [""];
  const read = (parent) => {
    for (const child of parent.childNodes) {
      if (child.tagName === "WBR") {
        pieces.push("");
      } else if (child.tagName === undefined) {
        pieces[pieces.length - 1] += child.data;
      } else {
        read(child);
      }
    }
  };
  read(node);
  return pieces;
}

for (const [code, pieces] of [
  ["maintenance_order.permit_required", ["maintenance_", "order.", "permit_", "required"]],
  ["auth.forbidden", ["auth.", "forbidden"]],
  ["a..b__c", ["a.", ".", "b_", "_", "c"]],
  ["forbidden", ["forbidden"]],
  ["two-words and/or more", ["two-words and/or more"]],
]) {
  test(`the code ${code} may break after a point and an underscore, and nowhere else`, () => {
    const node = drawCode(code);
    assert.equal(node.textContent, code);
    assert.deepEqual(piecesOf(node), pieces);
  });
}

test("the code on a card is the one that the API gave, without an added character", async () => {
  const { id, api, card } = await scheduledOrder();
  const code = "maintenance_order.permit_required";
  api.reply(`POST /maintenance-orders/${id}/start`, () => problem(409, code, "No."));
  card.press(START);
  await idle();
  assert.equal(card.messages[0].at(-1), code);
});

/* ---------- the punctuation that touches an identifier ---------- */

const SCOPE = "audit.scope.concerns";
const PERMIT = "board.permit.issued_by";
const IDENTITY = "identity.known";

// Each group is one that the styles keep on one line.
for (const [code, key, identifiers, groups] of [
  ["en", SCOPE, { scope: "site:a-1" }, ["site:a-1."]],
  ["fr", SCOPE, { scope: "site:a-1" }, ["site:a-1."]],
  ["ar", SCOPE, { scope: "site:a-1" }, ["site:a-1."]],
  ["ja", SCOPE, { scope: "site:a-1" }, ["site:a-1\u3002"]],
  ["hi", SCOPE, { scope: "site:a-1" }, ["site:a-1\u0964"]],
  ["th", SCOPE, { scope: "site:a-1" }, ["site:a-1"]],
  ["en", PERMIT, { requester: "a-eng", issuer: "b-eng" }, ["a-eng,", "b-eng"]],
  ["fr", PERMIT, { requester: "a-eng", issuer: "b-eng" }, ["a-eng\u00a0;", "b-eng"]],
  ["ar", PERMIT, { requester: "a-eng", issuer: "b-eng" }, ["a-eng\u060c", "b-eng"]],
  ["ja", PERMIT, { requester: "a-eng", issuer: "b-eng" }, ["a-eng\u3001", "b-eng"]],
  ["en", IDENTITY, { username: "a-eng" }, ["(a-eng),"]],
  ["fr", IDENTITY, { username: "a-eng" }, ["(a-eng),"]],
  ["ar", IDENTITY, { username: "a-eng" }, ["(a-eng)\u060c"]],
  ["ja", IDENTITY, { username: "a-eng" }, ["\uff08a-eng\uff09\u3001"]],
]) {
  test(`${key} in ${code} keeps the punctuation that touches an identifier with it`, async () => {
    const values = key === IDENTITY ? { name: "A (B)", role: "engineer", writes: "yes" } : {};
    const drawn = await drawSentence(code, key, identifiers, values);
    assert.equal(drawn.text, drawn.expected);
    assert.deepEqual(drawn.groups, groups);
    // The direction of the data is its own, and that of the punctuation the one of the page.
    for (const value of Object.values(identifiers)) {
      assert.ok(drawn.data.includes(value), `${value} is not alone in its element`);
    }
  });
}

test("a change of language writes the punctuation beside an identifier again", async () => {
  const drawn = await drawSentence("en", PERMIT, { requester: "a-eng", issuer: "b-eng" });
  const other = await drawn.again("ja");
  assert.equal(other.text, other.expected);
  assert.deepEqual(other.groups, ["a-eng\u3001", "b-eng"]);
  assert.deepEqual(other.data, ["a-eng", "b-eng"]);
});

/* ---------- an identifier that is short, and one that is not ---------- */

const SHORT = "night-shift-north-crew-a";
const LONG = `${SHORT}b`;

test("the two identifiers have 24 and 25 characters", () => {
  assert.deepEqual([SHORT.length, LONG.length], [24, 25]);
});

for (const [value, whole] of [
  [SHORT, [SHORT]],
  [LONG, []],
  // A character that takes two places in a string is one character.
  ["\u{1d11e}".repeat(24), ["\u{1d11e}".repeat(24)]],
  ["\u{1d11e}".repeat(25), []],
]) {
  const size = [...value].length;
  const wraps = whole.length === 0 ? "wraps as text" : "stays whole";
  const unit = size === value.length ? "characters" : "characters of two units";

  test(`an identifier of ${size} ${unit} ${wraps}, and reads as it came`, () => {
    for (const options of [undefined, { name: "raw" }, { apart: false }]) {
      const node = drawIdentifier(value, options);
      assert.equal(node.textContent, value);
      assert.deepEqual(wholeIn(node), whole);
      const own = node.all((part) => part.getAttribute("class") === "raw");
      assert.deepEqual(own.map((part) => part.textContent), options?.name ? [value] : []);
      const alone = node.all((part) => part.tagName === "BDI").map((part) => part.textContent);
      assert.deepEqual(alone, options?.apart === false ? [] : [value]);
    }
  });
}

for (const [code, key, name, short, before, after] of [
  ["en", SCOPE, "scope", [`${SHORT}.`], "Concerns ", "."],
  ["ar", IDENTITY, "username", [`(${SHORT})\u060c`], "(", ")\u060c"],
  ["ja", IDENTITY, "username", [`\uff08${SHORT}\uff09\u3001`], "\uff08", "\uff09\u3001"],
]) {
  test(`${key} in ${code} holds the punctuation of 24 characters, and not that of 25`, async () => {
    const values = key === IDENTITY ? { name: "A", role: "engineer", writes: "yes" } : {};
    const held = await drawSentence(code, key, { [name]: SHORT }, values);
    assert.equal(held.text, held.expected);
    assert.deepEqual(held.groups, short);
    assert.ok(held.data.includes(SHORT));

    const free = await drawSentence(code, key, { [name]: LONG }, values);
    assert.equal(free.text, free.expected);
    assert.deepEqual(free.groups, []);
    assert.ok(free.data.includes(LONG));
    assert.ok(free.text.includes(`${before}${LONG}${after}`), free.text);
  });
}

test("a card keeps a short user name whole, and wraps a long one and the id of an asset", async () => {
  const id = newId();
  const asset = "fb5cf83a-99a9-4e1b-a907-55024bf62c5b";
  const api = new PretendApi({
    orders: [anOrder(id, "scheduled", { asset_id: asset })],
    permits: [aPermit(`permit-of-${id}`, id, "issued", { requested_by: SHORT, issued_by: LONG })],
  });
  const { node } = (await openBoard(api)).card(id);
  assert.deepEqual(wholeIn(node), [`${SHORT},`]);
  for (const value of [SHORT, LONG, asset]) {
    assert.ok(node.textContent.includes(value), `${value} is not on the card`);
  }
});

test("no view writes the class of an identifier itself", async () => {
  for (const [name, script] of Object.entries(await drawingScripts())) {
    assert.match(script, /\bidentifier\(/, `${name} shows no identifier`);
    assert.doesNotMatch(script, /["'` ]identifier["'` ]/, name);
  }
});
