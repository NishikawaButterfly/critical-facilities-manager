/* A page without a browser, for the tests of a view under Node.
 *
 * It holds as much of a document as `dom.js` and the views use, and an API that
 * answers from memory. An answer can be replaced or held back, which is how a
 * test looks at the page while a request is in progress. The scripts are the
 * files that the page loads. What only a browser can tell, such as where the
 * focus really goes, is in `tests/test_browser_smoke.py`.
 */

import assert from "node:assert/strict";
import { cp, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const ORIGIN = "http://cfm.test";
const PREFIX = "/api/v1";

/* ---------- the scripts ---------- */

// Node takes a bare `.js` file for CommonJS on some versions, so the files are
// loaded from a copy that says what they are.
const copy = await mkdtemp(join(tmpdir(), "cfm-web-"));
after(() => rm(copy, { recursive: true, force: true }));
await cp(fileURLToPath(new URL("../../src/cfm/web/", import.meta.url)), copy, { recursive: true });
await writeFile(join(copy, "package.json"), '{ "type": "module" }');

const load = (name) => import(pathToFileURL(join(copy, name)).href);
const { createTranslator, fill, useTranslator } = await load("i18n.js");
const { createClient } = await load("api.js");
const { data, identifier, phrase, redraw, renderMessage, replace } = await load("dom.js");
const { renderBoard } = await load("views/board.js");

const english = JSON.parse(await readFile(join(copy, "locales", "en.json"), "utf8"));
const translator = createTranslator("en", english, english);
useTranslator(translator);

/** A sentence of the page, which the English file has to hold. */
export function sentence(key, values = {}) {
  assert.ok(Object.hasOwn(english, key), `the English file has no sentence ${key}`);
  return translator.t(key, values);
}

/* ---------- the document ---------- */

class FakeNode {
  constructor() {
    this.parentNode = null;
    this.childNodes = [];
  }

  get firstChild() {
    return this.childNodes[0] ?? null;
  }

  get isConnected() {
    return this === document.body || (this.parentNode?.isConnected ?? false);
  }

  get nextSibling() {
    const beside = this.parentNode?.childNodes ?? [];
    return beside[beside.indexOf(this) + 1] ?? null;
  }

  get textContent() {
    return this.childNodes.map((child) => child.textContent).join("");
  }

  set textContent(value) {
    for (const child of [...this.childNodes]) {
      child.remove();
    }
    this.append(String(value));
  }

  contains(other) {
    return other === this || this.childNodes.some((child) => child.contains(other));
  }

  insertBefore(child, next) {
    child.remove();
    child.parentNode = this;
    const place = next === null ? this.childNodes.length : this.childNodes.indexOf(next);
    this.childNodes.splice(place, 0, child);
    return child;
  }

  append(...children) {
    for (const child of children) {
      this.insertBefore(typeof child === "string" ? document.createTextNode(child) : child, null);
    }
  }

  removeChild(child) {
    // An element that leaves the document loses the focus to the page.
    if (child.contains(document.activeElement)) {
      document.activeElement = document.body;
    }
    this.childNodes.splice(this.childNodes.indexOf(child), 1);
    child.parentNode = null;
    return child;
  }

  remove() {
    this.parentNode?.removeChild(this);
  }

  replaceWith(...others) {
    for (const other of others) {
      this.parentNode.insertBefore(other, this);
    }
    this.remove();
  }
}

class FakeText extends FakeNode {
  constructor(text) {
    super();
    this.data = text;
  }

  get textContent() {
    return this.data;
  }
}

class FakeElement extends FakeNode {
  constructor(tag) {
    super();
    this.tagName = tag.toUpperCase();
    this.attributes = new Map();
    this.listeners = [];
    this.dataset = {};
    this.value = "";
  }

  get children() {
    return this.childNodes.filter((child) => child instanceof FakeElement);
  }

  get disabled() {
    return this.attributes.has("disabled");
  }

  set disabled(off) {
    if (off) {
      this.setAttribute("disabled", "");
    } else {
      this.removeAttribute("disabled");
    }
  }

  getAttribute(name) {
    return this.attributes.get(name) ?? null;
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (name === "disabled" && document.activeElement === this) {
      document.activeElement = document.body;
    }
  }

  removeAttribute(name) {
    this.attributes.delete(name);
  }

  addEventListener(type, handler) {
    this.listeners.push({ type, handler });
  }

  dispatch(type) {
    for (const listener of this.listeners.filter((entry) => entry.type === type)) {
      listener.handler({ type, target: this, preventDefault() {} });
    }
  }

  focus() {
    if (this.isConnected && !this.disabled) {
      document.activeElement = this;
    }
  }

  /** Every element below this one that the test asks for, in page order. */
  all(wanted) {
    return this.children.flatMap((child) => [
      ...(wanted(child) ? [child] : []),
      ...child.all(wanted),
    ]);
  }
}

/** Every node below the root in page order, each as the page is when it is asked for. */
class FakeWalker {
  constructor(root) {
    this.root = root;
    this.currentNode = root;
  }

  nextNode() {
    let node = this.currentNode;
    let next = node.firstChild;
    while (next === null && node !== this.root) {
      next = node.nextSibling;
      node = node.parentNode;
    }
    this.currentNode = next ?? this.currentNode;
    return next;
  }
}

const byTag = (...tags) => (node) => tags.includes(node.tagName.toLowerCase());
const byClass = (name) => (node) => (node.getAttribute("class") ?? "").split(" ").includes(name);

function newDocument() {
  globalThis.Node = FakeNode;
  globalThis.document = {
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (text) => new FakeText(text),
    createTreeWalker: (root) => new FakeWalker(root),
  };
  globalThis.NodeFilter = { SHOW_ELEMENT: 1, SHOW_TEXT: 4 };
  document.body = new FakeElement("body");
  document.activeElement = document.body;
  const stored = new Map([["cfm.api-token", "a-token"]]);
  globalThis.window = {
    location: { origin: ORIGIN },
    localStorage: {
      getItem: (key) => stored.get(key) ?? null,
      setItem: (key, value) => stored.set(key, value),
      removeItem: (key) => stored.delete(key),
    },
  };
}

/* ---------- the API ---------- */

export const json = (status, body) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });

/** A refusal as the API writes it. */
export const problem = (status, code, detail, more = {}) =>
  new Response(JSON.stringify({ status, error_code: code, detail, ...more }), {
    status,
    headers: { "content-type": "application/problem+json" },
  });

/** The answer of something that is not the API. */
export const webPage = (status) =>
  new Response("<p>A page</p>", { status, headers: { "content-type": "text/html" } });

/** What `fetch` does when no answer comes. */
export const noAnswer = () => {
  throw new TypeError("fetch failed");
};

/** An API that answers from memory. `requests` lists what it was asked, as `GET /path`. */
export class PretendApi {
  constructor({ orders, permits = [] }) {
    this.orders = new Map(orders.map((order) => [order.id, order]));
    this.permits = new Map(permits.map((permit) => [permit.id, permit]));
    this.requests = [];
    this.replies = [];
  }

  /** Every request with a method, in the order in which they came. */
  sent(method) {
    return this.requests.filter((request) => request.startsWith(`${method} `));
  }

  /** From now on `reply` answers these requests. Null gives them back to the API. */
  reply(request, reply) {
    this.replies = this.replies.filter((entry) => entry.request !== request);
    if (reply !== null) {
      this.replies.push({ request, reply });
    }
  }

  /** Hold these requests back until the function that this returns is called. */
  hold(request) {
    let open;
    const opened = new Promise((resolve) => {
      open = resolve;
    });
    const before = this.replies.find((entry) => entry.request === request)?.reply;
    this.reply(request, async (usual) => {
      await opened;
      return (before ?? usual)(usual);
    });
    return async () => {
      open();
      this.reply(request, before ?? null);
      await idle();
    };
  }

  async answer(method, url, body) {
    const path = url.pathname.slice(PREFIX.length);
    const request = `${method} ${path}`;
    this.requests.push(request);
    const usual = () => this.usual(method, path, url.searchParams, body);
    return (this.replies.find((entry) => entry.request === request)?.reply ?? usual)(usual);
  }

  usual(method, path, query, body) {
    const [, collection, id, step] = path.split("/");
    const records = { "maintenance-orders": this.orders, "work-permits": this.permits }[collection];
    if (method === "GET" && id === undefined) {
      const wanted = query.get("order_id");
      const items = [...(records?.values() ?? [])].filter(
        (record) => wanted === null || record.order_id === wanted,
      );
      return json(200, { items, total: items.length });
    }
    if (method === "POST" && id === undefined) {
      const permit = aPermit(`requested-${records.size}`, body.order_id, "requested", body);
      records.set(permit.id, permit);
      return json(201, permit);
    }
    if (method === "POST") {
      records.set(id, { ...records.get(id), status: MOVES[step] });
    }
    return json(200, records.get(id));
  }
}

const MOVES = {
  schedule: "scheduled",
  start: "in_progress",
  complete: "done",
  cancel: "cancelled",
  issue: "issued",
  decline: "declined",
  withdraw: "withdrawn",
  close: "closed",
  revoke: "revoked",
};

export function anOrder(id, status, more = {}) {
  return {
    id,
    title: `Title of ${id}`,
    asset_id: "asset",
    order_type: "preventive",
    status,
    due_date: "2027-01-04",
    description: null,
    completion_notes: null,
    created_at: "2027-01-02T00:00:00Z",
    ...more,
  };
}

export function aPermit(id, orderId, status, more = {}) {
  return {
    id,
    order_id: orderId,
    scope: `Scope of ${id}`,
    status,
    requested_by: "engineer",
    issued_by: status === "requested" ? null : "reviewer",
    completion_note: null,
    created_at: "2027-01-02T00:00:00Z",
    ...more,
  };
}

/* ---------- the page ---------- */

/** The element that holds the code of a message, as every view and the banner draw it. */
export function drawCode(code) {
  newDocument();
  const message = renderMessage({ level: "error", heading: "A refusal", code });
  const [node] = message.all(byClass("message__code"));
  return node;
}

/** An identifier alone, as every view draws it. */
export function drawIdentifier(value, options) {
  newDocument();
  const node = new FakeElement("p");
  replace(node, [identifier(value, options)]);
  return node;
}

/** The identifiers on a node that go to the next line whole. */
export const wholeIn = (node) => node.all(byClass("identifier")).map((whole) => whole.textContent);

/** The scripts of the page that draw something, by name, as they were written. */
export async function drawingScripts() {
  const views = ["audit", "board", "tree"].map((view) => join("views", `${view}.js`));
  const read = async (name) => [name, await readFile(join(copy, name), "utf8")];
  return Object.fromEntries(await Promise.all(["app.js", ...views].map(read)));
}

/**
 * A sentence of the page in one language. Each of `values` is data, and the ones
 * that `identifiers` names are identifiers. `again` writes it in another language.
 */
export async function drawSentence(code, key, identifiers, values = {}) {
  newDocument();
  const speak = async (language) => {
    const messages = JSON.parse(await readFile(join(copy, "locales", `${language}.json`), "utf8"));
    useTranslator(createTranslator(language, messages, english));
    return messages[key];
  };
  const nodes = {};
  for (const [name, value] of Object.entries(values)) {
    nodes[name] = data(value);
  }
  for (const [name, value] of Object.entries(identifiers)) {
    nodes[name] = identifier(value);
  }
  const read = (template) => ({
    text: node.textContent,
    expected: fill(template, { ...values, ...identifiers }),
    groups: wholeIn(node),
    data: node.all(byTag("bdi")).map((value) => value.textContent),
  });
  let node;
  try {
    const template = await speak(code);
    node = phrase(key, nodes);
    return {
      ...read(template),
      again: async (language) => {
        try {
          const other = await speak(language);
          redraw(node);
          return read(other);
        } finally {
          useTranslator(translator);
        }
      },
    };
  } finally {
    useTranslator(translator);
  }
}

/** Wait until everything that can go on without a held answer has gone on. */
export async function idle() {
  for (let turn = 0; turn < 30; turn += 1) {
    await new Promise((resolve) => {
      setImmediate(resolve);
    });
  }
}

/** The card of one order, as it is on the page at the moment of each question. */
class Card {
  constructor(root, orderId) {
    this.root = root;
    this.label = sentence("board.card.label", { title: `Title of ${orderId}` });
  }

  get node() {
    const found = this.root.all((node) => node.getAttribute("aria-label") === this.label);
    assert.equal(found.length, 1, `the board shows ${found.length} cards named ${this.label}`);
    return found[0];
  }

  get column() {
    let node = this.node;
    while (!byClass("column")(node)) {
      node = node.parentNode;
    }
    return node.getAttribute("aria-labelledby").replace("column-", "");
  }

  get controls() {
    return this.node.all(byTag("button", "textarea", "input", "select"));
  }

  get permits() {
    return this.node
      .all(byClass("permit"))
      .map((node) => node.all(byClass("badge"))[0].textContent);
  }

  get form() {
    return this.node.all(byTag("form"))[0] ?? null;
  }

  get field() {
    return this.node.all(byTag("textarea"))[0] ?? null;
  }

  get busy() {
    return this.node.getAttribute("aria-busy") === "true";
  }

  /** Each message of the card, as the list of its lines. */
  get messages() {
    return this.node
      .all(byClass("message"))
      .map((node) => node.all(byTag("p", "code")).map((line) => line.textContent));
  }

  get hasFocus() {
    return this.node.contains(document.activeElement);
  }

  control(name) {
    const found = this.controls.filter((node) => node.textContent === name);
    assert.equal(found.length, 1, `the card has ${found.length} controls named ${name}`);
    return found[0];
  }

  press(name) {
    press(this.control(name));
  }

  type(text) {
    this.field.focus();
    this.field.value = text;
    this.field.dispatch("input");
  }
}

/** Press a control as a browser does: one that is off does nothing. */
export function press(control) {
  if (control.disabled) {
    return;
  }
  control.focus();
  control.dispatch("click");
  if (control.getAttribute("type") === "submit") {
    let form = control;
    while (form.tagName !== "FORM") {
      form = form.parentNode;
    }
    form.dispatch("submit");
  }
}

/**
 * Open the board of this API as a user who may write.
 *
 * `again` draws it a second time on the page that is already there, as a
 * reader does who leaves the view and comes back.
 */
export async function openBoard(api, { username = "engineer", again = false } = {}) {
  if (!again) {
    newDocument();
  }
  globalThis.fetch = async (address, { method = "GET", body } = {}) => {
    const url = new URL(address);
    if (url.protocol === "file:") {
      return json(200, JSON.parse(await readFile(url, "utf8")));
    }
    return api.answer(method, url, body === undefined ? undefined : JSON.parse(body));
  };
  const session = { client: createClient(PREFIX), me: { username }, canWrite: true };
  const content = await renderBoard({ session });
  const root = new FakeElement("div");
  replace(document.body, root);
  replace(root, content);
  await idle();
  return {
    card: (orderId) => new Card(root, orderId),
    /** What a column shows, line by line: its heading, then its cards or that it has none. */
    column: (status) => {
      const [section] = root.all(
        (node) => node.getAttribute("aria-labelledby") === `column-${status}`,
      );
      return section
        .all((node) => byTag("h3")(node) || byClass("card__title")(node) || byClass("empty")(node))
        .map((node) => node.textContent);
    },
  };
}
