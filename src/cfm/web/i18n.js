/* The languages of the page: which one is shown, and how a sentence is filled.
 *
 * Every sentence that the page writes is in `locales/en.json`, under a key
 * that says where it is used, and each other language has a file with the same
 * keys. The one exception is the sentence that `app.js` shows when that file
 * cannot be read. A translation is plain text with named placeholders,
 * `{name}`. A sentence with a count has one key for each plural form of the
 * language, `key.one`, `key.other`, as `Intl.PluralRules` names them.
 *
 * This module touches no document and imports nothing, so that a test can
 * load the same file that the page loads (`tests/js`).
 */

/** The languages, in the order of the selector. English is the source. */
export const LANGUAGES = [
  { code: "en", name: "English", dir: "ltr" },
  { code: "es", name: "Español", dir: "ltr" },
  { code: "zh-Hans", name: "简体中文", dir: "ltr" },
  { code: "ar", name: "العربية", dir: "rtl" },
  { code: "de", name: "Deutsch", dir: "ltr" },
  { code: "hi", name: "हिन्दी", dir: "ltr" },
  { code: "th", name: "ไทย", dir: "ltr" },
  { code: "pl", name: "Polski", dir: "ltr" },
  { code: "fr", name: "Français", dir: "ltr" },
  { code: "ru", name: "Русский", dir: "ltr" },
  { code: "ja", name: "日本語", dir: "ltr" },
];

export const DEFAULT_LANGUAGE = "en";

/** Where the choice of the reader is kept, in `localStorage`. */
export const STORAGE_KEY = "cfm.lang";

const PLACEHOLDER = /\{([a-z_]+)\}/g;

/* A letter of a script that is written from right to left: Hebrew, Arabic and their forms. */
const RIGHT_TO_LEFT = /[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]/;

function primary(tag) {
  return tag.trim().toLowerCase().split(/[-_]/)[0];
}

function isLanguage(value) {
  return LANGUAGES.some((language) => language.code === value);
}

function own(messages, key) {
  return Object.hasOwn(messages, key) && typeof messages[key] === "string"
    ? messages[key]
    : undefined;
}

/**
 * Whether what a language file gave is a language.
 *
 * A language is a plain object whose values are all text and that names the
 * label of the selector, a sentence that every language has. Anything else is
 * the answer of something else: `null`, a list, an empty object, the error
 * object of a proxy.
 */
export function isLanguageFile(body) {
  if (body === null || typeof body !== "object" || Array.isArray(body)) {
    return false;
  }
  if (Object.getPrototypeOf(body) !== Object.prototype) {
    return false;
  }
  return (
    own(body, "language.label") !== undefined &&
    Object.values(body).every((value) => typeof value === "string")
  );
}

/**
 * The language of the page that a language tag belongs to, or null.
 *
 * The first part of the tag decides, so `es-MX` is Spanish and any Chinese is
 * the simplified script, the one Chinese that the page has.
 */
export function matchLanguage(tag) {
  if (typeof tag !== "string") {
    return null;
  }
  const wanted = primary(tag);
  const found = LANGUAGES.find((language) => primary(language.code) === wanted);
  return found === undefined ? null : found.code;
}

/**
 * The language to show at load.
 *
 * `query` is the value of `?lang=` in the address, `stored` the choice of an
 * earlier visit and `preferred` the languages of the browser. The first one
 * that names a language of the page wins, in that order, and English is the
 * last resort.
 */
export function chooseLanguage({ query = null, stored = null, preferred = [] } = {}) {
  const candidates = [query, stored, ...(Array.isArray(preferred) ? preferred : [])];
  for (const candidate of candidates) {
    const code = matchLanguage(candidate);
    if (code !== null) {
      return code;
    }
  }
  return DEFAULT_LANGUAGE;
}

/**
 * The stored choice, or null.
 *
 * `open` returns the storage. A browser may refuse it or fail on a read, and
 * the page then goes on without a stored choice.
 */
export function readStoredLanguage(open) {
  try {
    const value = open().getItem(STORAGE_KEY);
    return isLanguage(value) ? value : null;
  } catch {
    return null;
  }
}

/** Keep the choice for the next visit. False when it could not be kept. */
export function storeLanguage(open, code) {
  if (!isLanguage(code)) {
    return false;
  }
  try {
    open().setItem(STORAGE_KEY, code);
    return true;
  } catch {
    return false;
  }
}

/**
 * A value as a sentence holds it.
 *
 * Where two directions can meet - the sentence runs from right to left, or
 * the value holds a letter that does - the value is set apart with U+2068 and
 * U+2069, so that a number or a name is never drawn inside its neighbour. In
 * any other case the value is its text and nothing more.
 */
export function isolate(value, dir = "ltr") {
  const text = String(value);
  return dir === "rtl" || RIGHT_TO_LEFT.test(text) ? `\u2068${text}\u2069` : text;
}

/**
 * Put the named values into a sentence. A name without a value stays.
 *
 * `dir` is the direction of the sentence, for `isolate`.
 */
export function fill(template, values = {}, dir = "ltr") {
  return template.replace(PLACEHOLDER, (whole, name) =>
    Object.hasOwn(values, name) ? isolate(values[name], dir) : whole,
  );
}

/**
 * A sentence cut at its placeholders: its text, and each value in its place.
 *
 * A value that is not text, such as an element, is kept as it is, so the
 * caller can put it into the document between the parts of the sentence. An
 * element sets its own direction (`<bdi>`, `dir`); a text or a number is set
 * apart as `isolate` does.
 */
export function pieces(template, values = {}, dir = "ltr") {
  const parts = [];
  let end = 0;
  for (const match of template.matchAll(PLACEHOLDER)) {
    if (match.index > end) {
      parts.push(template.slice(end, match.index));
    }
    if (!Object.hasOwn(values, match[1])) {
      parts.push(match[0]);
    } else {
      const value = values[match[1]];
      const plain = typeof value === "string" || typeof value === "number";
      parts.push(plain ? isolate(value, dir) : value);
    }
    end = match.index + match[0].length;
  }
  if (end < template.length) {
    parts.push(template.slice(end));
  }
  return parts;
}

/**
 * The sentences of one language, with English behind them.
 *
 * A key that the language lacks is shown in English, and a key that no file
 * holds is shown as the key, so that the gap can be seen. Numbers keep Latin
 * digits in every language, with the separators of the language.
 */
export function createTranslator(code, messages = {}, fallback = {}) {
  const language = LANGUAGES.find((entry) => entry.code === code) ?? LANGUAGES[0];
  const numbers = new Intl.NumberFormat(`${language.code}-u-nu-latn`);
  const forms = new Intl.PluralRules(language.code);
  const fallbackForms = new Intl.PluralRules(DEFAULT_LANGUAGE);

  function template(key) {
    return own(messages, key) ?? own(fallback, key) ?? key;
  }

  return {
    code: language.code,
    dir: language.dir,
    template,
    has: (key) => own(messages, key) !== undefined || own(fallback, key) !== undefined,
    t: (key, values = {}) => fill(template(key), values, language.dir),
    pieces: (key, values = {}) => pieces(template(key), values, language.dir),
    number: (value) => numbers.format(value),
    plural(key, count, values = {}) {
      const sentence =
        own(messages, `${key}.${forms.select(count)}`) ??
        own(messages, `${key}.other`) ??
        own(fallback, `${key}.${fallbackForms.select(count)}`) ??
        own(fallback, `${key}.other`);
      if (sentence === undefined) {
        return key;
      }
      return fill(sentence, { count: numbers.format(count), ...values }, language.dir);
    },
    /** The name of a code of the API, or the code as it came when it has none. */
    label(group, value) {
      if (value === null || value === undefined) {
        return "";
      }
      const key = `code.${group}.${value}`;
      return own(messages, key) ?? own(fallback, key) ?? String(value);
    },
  };
}

/* ---------- the language on screen ---------- */

let current = createTranslator(DEFAULT_LANGUAGE);

/** Make a language the one that every text is written in from now on. */
export function useTranslator(translator) {
  current = translator;
}

/** The language on screen. */
export function activeLanguage() {
  return current;
}

/**
 * A text that is written again when the language changes.
 *
 * The page keeps these with the elements that show them. A change of language
 * then writes each one again in place, and nothing else on the page moves.
 */
export class Live {
  constructor(render) {
    this.render = render;
  }

  toString() {
    return this.render();
  }
}

function settle(values) {
  const settled = {};
  for (const [name, value] of Object.entries(values)) {
    if (value instanceof Live) {
      settled[name] = value.render();
    } else if (typeof value === "number") {
      settled[name] = current.number(value);
    } else {
      settled[name] = value;
    }
  }
  return settled;
}

/** A sentence by its key. A number among its values is written as `number` writes it. */
export function tr(key, values = {}) {
  return new Live(() => current.t(key, settle(values)));
}

/** A sentence with a count, in the plural form that the count takes. */
export function trPlural(key, count, values = {}) {
  return new Live(() => current.plural(key, count, settle(values)));
}

/** The name of a code of the API: a status, a role, a kind. */
export function trLabel(group, value) {
  return new Live(() => current.label(group, value));
}

/** The parts of a sentence that holds elements, for the document to lay out. */
export function trPieces(key, values = {}) {
  return current.pieces(key, settle(values));
}

/** Whether a key has a sentence, in the language or in English. */
export function hasSentence(key) {
  return current.has(key);
}
