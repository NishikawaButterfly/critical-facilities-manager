/* Minimal DOM helpers.
 *
 * Everything the API returns reaches the page as a text node: this module has
 * no `innerHTML` and neither does any caller, so a location name or a problem
 * detail can never be interpreted as markup. A translation is text too, and
 * takes the same way.
 *
 * Two kinds of text are kept apart. A sentence of the page comes from the
 * language file (`i18n.js`) and is written again when the language changes.
 * Data - a name, a title, a scope, an identifier, a sentence of the server -
 * is shown as it came, in an element that sets its own direction: `<bdi>`
 * inside a sentence, `dir="auto"` on a block.
 */

import { Live, trLabel, trPieces } from "./i18n.js";

/** The writers of a node: what writes each of its texts again, by name. */
const WRITERS = Symbol("writers");

function keep(node, name, write) {
  if (node[WRITERS] === undefined) {
    node[WRITERS] = new Map();
  }
  node[WRITERS].set(name, write);
  write();
}

/**
 * Write every sentence of the page again, in the language now in use.
 *
 * The elements stay where they are, so what the reader typed, opened or
 * selected is kept.
 */
export function redraw(root = document) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
  for (let node = walker.currentNode; node !== null; node = walker.nextNode()) {
    for (const write of node[WRITERS]?.values() ?? []) {
      write();
    }
  }
}

/** Set the text of an element: a sentence of the page, or data as it came. */
export function setText(node, value) {
  if (value instanceof Live) {
    keep(node, "text", () => {
      node.textContent = value.render();
    });
  } else {
    node[WRITERS]?.delete("text");
    node.textContent = String(value);
  }
  return node;
}

/** Set an attribute that a reader hears or sees, such as `aria-label`. */
export function setAttribute(node, name, value) {
  if (value instanceof Live) {
    keep(node, `attribute ${name}`, () => {
      node.setAttribute(name, value.render());
    });
  } else {
    node.setAttribute(name, value === true ? "" : String(value));
  }
  return node;
}

/**
 * Build an element.
 *
 * `attributes` accepts plain attributes plus three special keys: `text` sets
 * textContent, `on` registers event listeners, and `dataset` sets data-*.
 * A null or undefined attribute value is skipped, so callers can pass
 * optional attributes inline.
 */
export function el(tag, attributes = {}, children = []) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (value === null || value === undefined || value === false) {
      continue;
    }
    if (name === "text") {
      setText(node, value);
    } else if (name === "on") {
      for (const [type, handler] of Object.entries(value)) {
        node.addEventListener(type, handler);
      }
    } else if (name === "dataset") {
      Object.assign(node.dataset, value);
    } else {
      setAttribute(node, name, value);
    }
  }
  append(node, children);
  return node;
}

/** Append children, accepting strings, sentences, nodes, arrays, and falsy placeholders. */
export function append(parent, children) {
  const list = Array.isArray(children) ? children : [children];
  for (const child of list) {
    if (child === null || child === undefined || child === false) {
      continue;
    }
    if (Array.isArray(child)) {
      append(parent, child);
    } else if (child instanceof Live) {
      const text = document.createTextNode("");
      keep(text, "text", () => {
        text.data = child.render();
      });
      parent.append(text);
    } else {
      parent.append(typeof child === "string" ? document.createTextNode(child) : child);
    }
  }
  return parent;
}

/** Remove every child of a node. */
export function clear(node) {
  while (node.firstChild) {
    node.removeChild(node.firstChild);
  }
  return node;
}

/** Replace a node's contents in one step. */
export function replace(node, children) {
  return append(clear(node), children);
}

/** Data inside a sentence: shown as it came, in its own direction. */
export function data(value) {
  return el("bdi", { text: String(value) });
}

/* The most characters of an identifier that no hyphen divides. A line of a card
 * in a window of 320 pixels holds that many in every type that the page uses for
 * an identifier, unless most of them are wide, such as capitals in bold.
 */
const WHOLE_IDENTIFIER = 24;

/**
 * A user name, a tag, a code, a scope or an id, in a sentence or a line.
 *
 * A short one goes to the next line whole. `phrase` puts the punctuation that
 * touches it into the same element, beside the data, so that it has the
 * direction of the sentence. A longer one is data like any other: it wraps with
 * the sentence and may break after a hyphen.
 *
 * `name` is the class of the data. `apart` is false for an identifier that is a
 * part of other data, which has its own direction already.
 */
export function identifier(value, { name = null, apart = true } = {}) {
  const text = String(value);
  const shown = el(apart ? "bdi" : "span", { class: name, text });
  return [...text].length > WHOLE_IDENTIFIER
    ? shown
    : el("span", { class: "identifier" }, [shown]);
}

/* What may not stand on another line than the data beside it: an opening
 * bracket or quote before it, and after it a closing one, a comma or a stop,
 * also where the language sets a no-break space before them.
 */
const OPENING = /[\p{Ps}\p{Pi}]+$/u;
const CLOSING = /^[\u00a0\u202f]*[\p{Pe}\p{Pf}\p{Po}]+/u;

/* Move the punctuation that touches a short identifier into its element. A browser
 * may break the line on both sides of that element, and not inside it while it
 * fits in a line.
 */
function holdPunctuation(parts) {
  const held = [...parts];
  for (const [place, part] of held.entries()) {
    if (!(part instanceof Node) || part.getAttribute("class") !== "identifier") {
      continue;
    }
    const take = (beside, pattern) => {
      const text = held[beside];
      const [taken] = (typeof text === "string" && text.match(pattern)) || [null];
      if (taken !== null) {
        held[beside] = text.replace(pattern, "");
      }
      return taken;
    };
    // The element may hold the punctuation of the language of before.
    const [value] = part.children;
    replace(part, [take(place - 1, OPENING), value, take(place + 1, CLOSING)]);
  }
  return held;
}

/**
 * A sentence that holds elements.
 *
 * `values` gives each placeholder its value. An element keeps its place in
 * every language, so data goes in as `data(...)` and the translation only
 * says where it stands.
 */
export function phrase(key, values = {}) {
  const holder = el("span", {});
  keep(holder, "children", () => {
    replace(holder, holdPunctuation(trPieces(key, values)));
  });
  return holder;
}

/** A pill for an API enumeration value, shown by its name in the language. */
export function badge(group, value) {
  return el("span", { class: `badge badge--${value}`, text: trLabel(group, value) });
}

/** A definition list of label/value pairs; null values are dropped. */
export function fieldList(pairs) {
  const list = el("dl", { class: "field-list" });
  for (const [label, value] of pairs) {
    if (value === null || value === undefined || value === "") {
      continue;
    }
    append(list, [
      el("dt", { text: label }),
      value instanceof Node ? el("dd", {}, [value]) : el("dd", { dir: "auto", text: value }),
    ]);
  }
  return list;
}

/** An italic placeholder used wherever a list came back empty. */
export function emptyState(text) {
  return el("p", { class: "empty", text });
}

/* One line of a message: a sentence of the page, or text that came from elsewhere. */
function messageLine(value, server) {
  if (!value) {
    return null;
  }
  if (value instanceof Live) {
    return el("p", { class: "message__detail", text: value });
  }
  if (value instanceof Node) {
    // A sentence of the page that holds data, as `phrase` builds it.
    return el("p", { class: "message__detail" }, [value]);
  }
  return el("p", { class: "message__detail", dir: "auto", lang: server ? "en" : null, text: value });
}

/* The code of an error. Where it is longer than its line it breaks after a point
 * or an underscore. A `<wbr>` is a place to break and not a character, so the
 * text that is read or copied is the exact code.
 */
function errorCode(code) {
  const parts = String(code).match(/[^._]*[._]|[^._]+/g);
  return el(
    "bdi",
    {},
    parts.map((part) => (/[._]$/.test(part) ? [part, el("wbr")] : part)),
  );
}

/**
 * Render a message block from the shape `describeError` returns.
 *
 * The heading is the page's own, in the language of the reader. The API's
 * `detail` is printed under it as it came, marked as English when `server`
 * says that the API wrote it, and the machine-readable `error_code` under
 * that, so an operator can quote the exact refusal to whoever administers
 * their token.
 */
export function renderMessage({
  level = "info",
  heading,
  detail = "",
  hint = "",
  code = "",
  server = false,
}) {
  return el("div", { class: `message level-${level}` }, [
    el("p", { class: "message__heading", text: heading }),
    messageLine(hint, server),
    messageLine(detail, server),
    code ? el("code", { class: "message__code" }, [errorCode(code)]) : null,
  ]);
}

/**
 * Render a UTC instant.
 *
 * The API sends ISO-8601 timestamps that are always UTC. They are displayed in
 * UTC too, labelled as such, so a reader never has to guess whose clock a line
 * of the audit trail is on. The form is the same in every language: the
 * Gregorian calendar, Latin digits, year first.
 */
export function formatInstant(isoString) {
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) {
    return isoString;
  }
  const pad = (value, width = 2) => String(value).padStart(width, "0");
  return (
    `${parsed.getUTCFullYear()}-${pad(parsed.getUTCMonth() + 1)}-${pad(parsed.getUTCDate())} ` +
    `${pad(parsed.getUTCHours())}:${pad(parsed.getUTCMinutes())}:${pad(parsed.getUTCSeconds())} UTC`
  );
}
