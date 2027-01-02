/* Application shell: runtime configuration, token entry, identity, routing.
 *
 * No framework and no build step. The three views are ES modules loaded by the
 * browser directly; this file owns the parts they share - the API client, who
 * the token belongs to, and which view is on screen.
 */

import {
  PageError,
  createClient,
  describeError,
  hasToken,
  readToken,
  tokenStorage,
  writeToken,
} from "./api.js";
import {
  clear,
  data,
  el,
  identifier,
  phrase,
  redraw,
  renderMessage,
  replace,
  setAttribute,
  setText,
} from "./dom.js";
import {
  DEFAULT_LANGUAGE,
  LANGUAGES,
  chooseLanguage,
  createTranslator,
  isLanguageFile,
  readStoredLanguage,
  storeLanguage,
  tr,
  trLabel,
  useTranslator,
} from "./i18n.js";
import { renderAudit } from "./views/audit.js";
import { renderBoard } from "./views/board.js";
import { renderTree } from "./views/tree.js";

const VIEWS = {
  tree: { section: "view-tree", root: "tree-root", render: renderTree },
  board: { section: "view-board", root: "board-root", render: renderBoard },
  audit: { section: "view-audit", root: "audit-root", render: renderAudit },
};
const DEFAULT_VIEW = "tree";

/** Shared state handed to every view. */
const session = {
  client: null,
  /** The `/me` response, or null when unauthenticated or not loaded yet. */
  me: null,
  /**
   * Whether the token's role may write at all.
   *
   * This is the only part of authorization a client can know up front. Site
   * grants are readable only with an admin token, but a token writes where it
   * reads: views offer role-permitted actions on the records they show, and
   * the API answers 404 if the grants have changed since.
   */
  canWrite: false,
};

function element(id) {
  return document.getElementById(id);
}

function currentViewName() {
  const name = window.location.hash.replace(/^#\/?/, "");
  return Object.hasOwn(VIEWS, name) ? name : DEFAULT_VIEW;
}

function showBanner(description) {
  const banner = element("banner");
  if (description === null) {
    banner.hidden = true;
    clear(banner);
    return;
  }
  replace(banner, renderMessage(description));
  banner.hidden = false;
}

function renderIdentity() {
  const identity = element("identity");
  if (!hasToken()) {
    replace(identity, phrase("identity.none", { path: data("/health") }));
    return;
  }
  if (session.me === null) {
    replace(identity, tr("identity.unconfirmed"));
    return;
  }
  const { display_name: displayName, username, role } = session.me;
  replace(
    identity,
    phrase("identity.known", {
      name: data(displayName),
      username: identifier(username),
      role: trLabel("role", role),
      writes: tr(session.canWrite ? "identity.writes" : "identity.reads"),
    }),
  );
}

/** Confirm who the token belongs to; failures are reported, never guessed at. */
async function loadIdentity() {
  session.me = null;
  session.canWrite = false;
  if (!hasToken()) {
    renderIdentity();
    return;
  }
  try {
    session.me = await session.client.request("/me");
    session.canWrite = session.me.role === "engineer" || session.me.role === "admin";
    showBanner(null);
  } catch (error) {
    showBanner(describeError(error));
  }
  renderIdentity();
}

function selectView(name) {
  for (const [viewName, view] of Object.entries(VIEWS)) {
    element(view.section).hidden = viewName !== name;
  }
  for (const link of document.querySelectorAll(".tabs a")) {
    if (link.dataset.view === name) {
      link.setAttribute("aria-current", "page");
    } else {
      link.removeAttribute("aria-current");
    }
  }
}

let renderToken = 0;

/** Render the active view. Late responses from a superseded render are dropped. */
async function renderCurrentView() {
  const name = currentViewName();
  const view = VIEWS[name];
  selectView(name);
  const root = element(view.root);
  renderToken += 1;
  const ticket = renderToken;
  root.setAttribute("aria-busy", "true");
  replace(root, el("p", { class: "muted", text: tr("view.loading") }));
  try {
    const content = await view.render({ session, rerender: renderCurrentView });
    if (ticket !== renderToken) {
      return;
    }
    replace(root, content);
  } catch (error) {
    if (ticket !== renderToken) {
      return;
    }
    replace(root, renderMessage(describeError(error)));
  } finally {
    if (ticket === renderToken) {
      root.setAttribute("aria-busy", "false");
    }
  }
}

async function applyToken(value) {
  writeToken(value);
  element("token-input").value = readToken();
  updateTokenHelp();
  await loadIdentity();
  await renderCurrentView();
}

function updateTokenHelp() {
  replace(
    element("token-help"),
    tokenStorage === "memory"
      ? tr("token.help.memory")
      : phrase("token.help.browser", {
          storage: data("localStorage"),
          forget: tr("token.forget"),
        }),
  );
}

async function loadConfig() {
  const response = await fetch("./config.json", { headers: { Accept: "application/json" } });
  if (!response.ok) {
    throw new PageError(tr("app.config_failed", { status: response.status }));
  }
  return response.json();
}

/* ---------- the language of the page ---------- */

/** The storage of the choice. A browser may refuse it, and the caller tolerates that. */
function languageStorage() {
  return window.localStorage;
}

async function loadLanguage(code) {
  const response = await fetch(new URL(`./locales/${code}.json`, import.meta.url), {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new Error(String(response.status));
  }
  const sentences = await response.json();
  // A language file is an object of sentences. Anything else that parses as
  // JSON, such as `null`, `{}` or the error object of a proxy, is the answer
  // of something else, and the file counts as one that cannot be read.
  if (!isLanguageFile(sentences)) {
    throw new TypeError(code);
  }
  return sentences;
}

/** The English sentences, read when the page starts: they stand behind every other language. */
let english = null;
/** The language that the page shows, or null until it shows one. */
let inUse = null;
let languageTicket = 0;

/*
 * The markup is the safe state: each control of `index.html` is disabled
 * there, and the links that would have no text are hidden, because a link
 * cannot be switched off. So nothing can be used before this script runs,
 * while it waits for the text, or on a page whose scripts never load.
 */
const CONTROLS = "button, input, select, textarea";
const LINKS = ".skip-link, .tabs";

/** Switch on the controls of the markup and show its links: the page has its text. */
function switchOn() {
  for (const control of document.querySelectorAll(CONTROLS)) {
    control.disabled = false;
  }
  for (const links of document.querySelectorAll(LINKS)) {
    links.hidden = false;
  }
}

/**
 * The one sentence that a script holds. It is shown when the English file
 * cannot be read, and then no file can say it.
 */
const TEXT_NOT_LOADED = "The text of the page could not be loaded. Reload the page.";

/**
 * Stop a page that has no text: one sentence, and every control left off, as
 * the markup has it.
 *
 * Nothing is kept, so a reload asks for the file again.
 */
function stopWithoutText() {
  showBanner({ level: "error", heading: TEXT_NOT_LOADED });
}

/**
 * Show the page in one language, without a reload.
 *
 * Every sentence is written again where it stands, so the view, the token
 * field, an open form and a selected asset stay as the reader left them.
 *
 * A language whose file cannot be read changes nothing: the page stays in the
 * language that it shows, or takes English when it shows none yet, and says
 * so next to the selector until a language is read. The file is asked for
 * again at the next choice.
 *
 * Returns the code of the language that is shown, or null when a later call
 * took over.
 */
async function showLanguage(code) {
  languageTicket += 1;
  const ticket = languageTicket;
  let translator = null;
  if (code === DEFAULT_LANGUAGE) {
    translator = createTranslator(DEFAULT_LANGUAGE, english, english);
  } else {
    try {
      translator = createTranslator(code, await loadLanguage(code), english);
    } catch {
      // Not read: the page keeps the language that it shows.
    }
  }
  if (ticket !== languageTicket) {
    return null;
  }
  const unavailable = translator === null;
  if (!unavailable || inUse === null) {
    inUse = translator ?? createTranslator(DEFAULT_LANGUAGE, english, english);
    useTranslator(inUse);
    document.documentElement.lang = inUse.code;
    document.documentElement.dir = inUse.dir;
    redraw();
  }
  element("language-select").value = inUse.code;
  // The note is a live region that is always in the page: the sentence is put
  // in and taken out as text, and a screen reader announces it as it comes.
  setText(element("language-note"), unavailable ? tr("language.unavailable") : "");
  return inUse.code;
}

/** Fill the selector and follow it. Each language is named in its own script. */
function startLanguageSelector() {
  const select = element("language-select");
  for (const language of LANGUAGES) {
    select.append(
      el("option", {
        value: language.code,
        lang: language.code,
        dir: language.dir,
        text: language.name,
      }),
    );
  }
  select.addEventListener("change", () => {
    const wanted = select.value;
    // A choice counts only once the page shows it. Then an address that named
    // a language no longer does, and the language is kept for the next visit.
    // Until then the address chooses as before, also after a reload.
    void showLanguage(wanted).then((shown) => {
      if (shown !== wanted) {
        return;
      }
      const address = new URL(window.location.href);
      if (address.searchParams.has("lang")) {
        address.searchParams.delete("lang");
        window.history.replaceState(null, "", address);
      }
      storeLanguage(languageStorage, wanted);
    });
  });
}

/** Give the fixed parts of the page their sentences, by the keys in the markup. */
function writeMarkup() {
  for (const node of document.querySelectorAll("[data-i18n]")) {
    setText(node, tr(node.dataset.i18n));
  }
  for (const node of document.querySelectorAll("[data-i18n-aria-label]")) {
    setAttribute(node, "aria-label", tr(node.dataset.i18nAriaLabel));
  }
  replace(
    element("footer-note"),
    phrase("footer.note", {
      header: el("code", { dir: "ltr", text: "Authorization: Bearer <token>" }),
      forget: tr("token.forget"),
    }),
  );
}

/**
 * Whether the page has read its configuration and has a client for a token.
 * Until then, and after a start that failed, the token form does nothing.
 */
let started = false;

async function start() {
  // Attached before the first await, so the form is never without it. A form
  // that no script takes is sent by the browser itself: a GET to this address
  // with its named fields in the query.
  element("token-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (started) {
      void applyToken(element("token-input").value);
    }
  });

  // Nothing on the page can be used before its text is there: the markup
  // leaves the controls off, and the selector has no language until the page
  // is written.
  try {
    english = await loadLanguage(DEFAULT_LANGUAGE);
  } catch {
    stopWithoutText();
    return;
  }
  startLanguageSelector();
  await showLanguage(
    chooseLanguage({
      query: new URL(window.location.href).searchParams.get("lang"),
      stored: readStoredLanguage(languageStorage),
      preferred: window.navigator.languages,
    }),
  );
  writeMarkup();
  switchOn();

  let config;
  try {
    config = await loadConfig();
  } catch (error) {
    showBanner({
      level: "error",
      heading: tr("app.start_failed"),
      detail: error instanceof PageError ? error.sentence : String(error.message ?? error),
    });
    return;
  }

  element("app-name").textContent = config.app_name;
  replace(
    element("app-version"),
    phrase("app.version", {
      version: data(config.app_version),
      prefix: data(config.api_prefix),
    }),
  );
  document.title = config.app_name;
  session.client = createClient(config.api_prefix);

  element("token-input").value = readToken();
  updateTokenHelp();

  started = true;
  element("token-forget").addEventListener("click", () => {
    void applyToken("");
  });
  window.addEventListener("hashchange", () => {
    void renderCurrentView();
  });

  await loadIdentity();
  await renderCurrentView();
}

void start();
