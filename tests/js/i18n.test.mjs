/* The language logic of the web page, run by `node --test "tests/js/*.test.mjs"`.
 *
 * `i18n.js` touches no document and imports nothing, so the same file that the
 * page loads is loaded here. It is read and imported from a data URL, because
 * Node takes a bare `.js` file for CommonJS on some versions.
 */

import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const source = await readFile(new URL("../../src/cfm/web/i18n.js", import.meta.url), "utf8");
const {
  LANGUAGES,
  STORAGE_KEY,
  chooseLanguage,
  createTranslator,
  fill,
  isLanguageFile,
  isolate,
  matchLanguage,
  pieces,
  readStoredLanguage,
  storeLanguage,
} = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);

const NATIVE_DIGITS = /[\u0660-\u0669\u06f0-\u06f9\u0966-\u096f\u0e50-\u0e59]/;

/** A value between U+2068 and U+2069, as a sentence holds it where directions can meet. */
function apart(value) {
  return `\u2068${value}\u2069`;
}

function memoryStorage(initial = {}) {
  const values = new Map(Object.entries(initial));
  return {
    values,
    open: () => ({
      getItem: (key) => values.get(key) ?? null,
      setItem: (key, value) => values.set(key, String(value)),
    }),
  };
}

test("the languages are listed in the order of the selector", () => {
  assert.deepEqual(
    LANGUAGES.map((language) => language.code),
    ["en", "es", "zh-Hans", "ar", "de", "hi", "th", "pl", "fr", "ru", "ja"],
  );
  assert.deepEqual(
    LANGUAGES.map((language) => language.name),
    [
      "English",
      "Español",
      "简体中文",
      "العربية",
      "Deutsch",
      "हिन्दी",
      "ไทย",
      "Polski",
      "Français",
      "Русский",
      "日本語",
    ],
  );
  assert.deepEqual(
    LANGUAGES.filter((language) => language.dir === "rtl").map((language) => language.code),
    ["ar"],
  );
  assert.equal(STORAGE_KEY, "cfm.lang");
});

test("a language tag matches the language it belongs to", () => {
  assert.equal(matchLanguage("en"), "en");
  assert.equal(matchLanguage("es-MX"), "es");
  assert.equal(matchLanguage("DE-ch"), "de");
  assert.equal(matchLanguage("ar_EG"), "ar");
  assert.equal(matchLanguage("hi-IN"), "hi");
  assert.equal(matchLanguage("th"), "th");
  assert.equal(matchLanguage("zh-Hans"), "zh-Hans");
  assert.equal(matchLanguage("zh-hans-CN"), "zh-Hans");
  assert.equal(matchLanguage("pl-PL"), "pl");
  assert.equal(matchLanguage("fr-CA"), "fr");
  assert.equal(matchLanguage("ru-RU"), "ru");
  assert.equal(matchLanguage("ja-JP"), "ja");
});

test("any Chinese gives the simplified script", () => {
  for (const tag of ["zh", "zh-CN", "zh-TW", "zh-Hant-HK", "ZH-sg"]) {
    assert.equal(matchLanguage(tag), "zh-Hans", tag);
  }
});

test("a tag of no language of the page matches nothing", () => {
  for (const tag of ["it", "pt-BR", "english", "e", "", "  ", null, undefined, 7, {}]) {
    assert.equal(matchLanguage(tag), null, String(tag));
  }
});

test("the address wins, then the stored choice, then the browser, then English", () => {
  const preferred = ["pt-PT", "de-CH", "es"];
  assert.equal(chooseLanguage({ query: "ar", stored: "th", preferred }), "ar");
  assert.equal(chooseLanguage({ query: null, stored: "th", preferred }), "th");
  assert.equal(chooseLanguage({ query: null, stored: null, preferred }), "de");
  assert.equal(chooseLanguage({ query: null, stored: null, preferred: ["it", "pt"] }), "en");
  assert.equal(chooseLanguage({ query: null, stored: null, preferred: [] }), "en");
  assert.equal(chooseLanguage({}), "en");
});

test("a value that names no language is passed over", () => {
  const preferred = ["hi-IN"];
  assert.equal(chooseLanguage({ query: "xx", stored: "th", preferred }), "th");
  assert.equal(chooseLanguage({ query: "", stored: "klingon", preferred }), "hi");
  assert.equal(chooseLanguage({ query: "zh-TW", stored: "th", preferred }), "zh-Hans");
  assert.equal(chooseLanguage({ query: null, stored: null, preferred: "de" }), "en");
});

test("a sentence takes its named values", () => {
  assert.equal(fill("{a} and {b}, then {a}", { a: 1, b: "two" }), "1 and two, then 1");
  assert.equal(fill("nothing to fill", { a: 1 }), "nothing to fill");
  assert.equal(fill("{missing} stays", {}), "{missing} stays");
  assert.equal(fill("{a}", { a: "{b}", b: "no second pass" }), "{b}");
  assert.equal(fill("{a}", { a: 0 }), "0");
});

test("a sentence that holds an element is cut at its placeholders", () => {
  const element = { tag: "bdi" };
  assert.deepEqual(pieces("Asset: {asset}", { asset: element }), ["Asset: ", element]);
  assert.deepEqual(pieces("{a} then {b}.", { a: "one", b: element }), [
    "one",
    " then ",
    element,
    ".",
  ]);
  assert.deepEqual(pieces("{missing} stays", {}), ["{missing}", " stays"]);
  assert.deepEqual(pieces("no placeholder", { a: 1 }), ["no placeholder"]);
});

test("a sentence missing in a language is shown in English", () => {
  const english = { "nav.tree": "Asset tree", "nav.board": "Order board {n}" };
  const spanish = createTranslator("es", { "nav.tree": "Árbol de activos" }, english);
  assert.equal(spanish.code, "es");
  assert.equal(spanish.dir, "ltr");
  assert.equal(spanish.t("nav.tree"), "Árbol de activos");
  assert.equal(spanish.t("nav.board", { n: 3 }), "Order board 3");
  assert.equal(spanish.has("nav.tree"), true);
  assert.equal(spanish.has("nav.audit"), false);
  // A key that no file holds is shown as it is, so that the gap can be seen.
  assert.equal(spanish.t("nav.audit"), "nav.audit");
  assert.equal(createTranslator("ar", {}, english).dir, "rtl");
});

test("a code is shown by its name, in English when the language lacks it", () => {
  const english = { "code.order_status.done": "done", "code.order_status.draft": "draft" };
  const german = createTranslator("de", { "code.order_status.done": "erledigt" }, english);
  assert.equal(german.label("order_status", "done"), "erledigt");
  assert.equal(german.label("order_status", "draft"), "draft");
  // A code that no file names is shown as the API sent it.
  assert.equal(german.label("order_status", "on_hold"), "on_hold");
  assert.equal(german.label("order_status", null), "");
});

test("a count takes the plural form of the language", () => {
  const english = createTranslator(
    "en",
    { "tree.assets.one": "({count} asset)", "tree.assets.other": "({count} assets)" },
    {},
  );
  assert.equal(english.plural("tree.assets", 1), "(1 asset)");
  assert.equal(english.plural("tree.assets", 0), "(0 assets)");
  assert.equal(english.plural("tree.assets", 12), "(12 assets)");

  const arabic = createTranslator(
    "ar",
    {
      "x.zero": "zero",
      "x.one": "one",
      "x.two": "two",
      "x.few": "few {count}",
      "x.many": "many {count} {unit}",
      "x.other": "other {count}",
    },
    {},
  );
  assert.equal(arabic.plural("x", 0), "zero");
  assert.equal(arabic.plural("x", 1), "one");
  assert.equal(arabic.plural("x", 2), "two");
  assert.equal(arabic.plural("x", 3), `few ${apart("3")}`);
  assert.equal(arabic.plural("x", 11, { unit: "kW" }), `many ${apart("11")} ${apart("kW")}`);
  assert.equal(arabic.plural("x", 100), `other ${apart("100")}`);
});

/* One sentence for each plural form that a language can have, named by its form. */
const EVERY_FORM = Object.fromEntries(
  ["zero", "one", "two", "few", "many", "other"].map((form) => [`x.${form}`, form]),
);

function formsOf(code, forms, counts) {
  const sentences = Object.fromEntries(forms.map((form) => [`x.${form}`, EVERY_FORM[`x.${form}`]]));
  const translator = createTranslator(code, sentences, {});
  assert.equal(translator.code, code);
  return counts.map((count) => translator.plural("x", count));
}

test("Polish has four plural forms, and a fraction takes other", () => {
  assert.deepEqual(
    formsOf("pl", ["one", "few", "many", "other"], [0, 1, 2, 5, 12, 22, 25, 1.5]),
    ["many", "one", "few", "many", "many", "few", "many", "other"],
  );
});

test("French has three plural forms, and one serves zero and a fraction below two", () => {
  assert.deepEqual(
    formsOf("fr", ["one", "many", "other"], [0, 1, 1.5, 2, 5, 21, 1000000]),
    ["one", "one", "one", "other", "other", "other", "many"],
  );
});

test("Russian has four plural forms, and a fraction takes other", () => {
  assert.deepEqual(
    formsOf("ru", ["one", "few", "many", "other"], [0, 1, 2, 5, 11, 21, 22, 25, 1.5]),
    ["many", "one", "few", "many", "many", "one", "few", "many", "other"],
  );
});

test("Japanese has one plural form", () => {
  assert.deepEqual(
    formsOf("ja", ["other"], [0, 1, 2, 5, 21, 1.5]),
    ["other", "other", "other", "other", "other", "other"],
  );
  // A form that Japanese lacks is never chosen, also when a file holds it.
  assert.deepEqual(formsOf("ja", ["one", "other"], [1]), ["other"]);
});

/* The separators of a language, from the standard data and not from a typed character. */
function separators(code) {
  const parts = new Intl.NumberFormat(`${code}-u-nu-latn`).formatToParts(1234567.89);
  const value = (type) => parts.find((part) => part.type === type)?.value;
  return { group: value("group"), decimal: value("decimal") };
}

const NO_BREAK_SPACE = /^[\u00a0\u202f]$/;

test("Polish writes a number with no-break spaces and a comma, and no space in four digits", () => {
  const polish = createTranslator("pl", { "x.other": "{count} x" }, {});
  const { group, decimal } = separators("pl");
  assert.equal(polish.code, "pl");
  assert.match(group, NO_BREAK_SPACE);
  assert.equal(decimal, ",");
  assert.equal(polish.number(1234567.89), `1${group}234${group}567,89`);
  assert.equal(polish.number(94.67), "94,67");
  assert.equal(polish.number(1234.5), "1234,5");
  assert.equal(polish.number(12345.5), `12${group}345,5`);
  assert.equal(polish.plural("x", 1234567), `1${group}234${group}567 x`);
});

test("French writes a number with narrow no-break spaces and a comma, also in four digits", () => {
  const french = createTranslator("fr", { "x.other": "{count} x" }, {});
  const { group, decimal } = separators("fr");
  assert.equal(french.code, "fr");
  assert.equal(group, "\u202f");
  assert.equal(decimal, ",");
  assert.equal(french.number(1234567.89), `1${group}234${group}567,89`);
  assert.equal(french.number(94.67), "94,67");
  assert.equal(french.number(1234.5), `1${group}234,5`);
  assert.equal(french.plural("x", 1234567), `1${group}234${group}567 x`);
});

test("Russian writes a number with no-break spaces and a comma, also in four digits", () => {
  const russian = createTranslator("ru", { "x.other": "{count} x" }, {});
  const { group, decimal } = separators("ru");
  assert.equal(russian.code, "ru");
  assert.match(group, NO_BREAK_SPACE);
  assert.equal(decimal, ",");
  assert.equal(russian.number(1234567.89), `1${group}234${group}567,89`);
  assert.equal(russian.number(94.67), "94,67");
  assert.equal(russian.number(1234.5), `1${group}234,5`);
  assert.equal(russian.plural("x", 1234567), `1${group}234${group}567 x`);
});

test("Japanese writes a number as English does", () => {
  const japanese = createTranslator("ja", { "x.other": "{count} x" }, {});
  assert.equal(japanese.code, "ja");
  assert.equal(japanese.number(1234567.89), "1,234,567.89");
  assert.equal(japanese.number(94.67), "94.67");
  assert.equal(japanese.number(1234.5), "1,234.5");
  assert.equal(japanese.plural("x", 1234567), "1,234,567 x");
});

test("a count is written with the number format of the language", () => {
  const sentences = { "x.one": "{count} row", "x.other": "{count} rows" };
  assert.equal(createTranslator("en", sentences, {}).plural("x", 1234567), "1,234,567 rows");
  assert.equal(createTranslator("de", sentences, {}).plural("x", 1234567), "1.234.567 rows");
  assert.equal(createTranslator("hi", sentences, {}).plural("x", 1250000), "12,50,000 rows");
  assert.equal(createTranslator("th", sentences, {}).plural("x", 1234), "1,234 rows");
  assert.equal(createTranslator("ar", sentences, {}).plural("x", 1234), `${apart("1,234")} rows`);
});

test("a value is set apart where two directions can meet", () => {
  // Left to right, with a value of the same direction: the text and nothing more.
  assert.equal(isolate("UPS-A1"), "UPS-A1");
  assert.equal(isolate(12), "12");
  assert.equal(fill("{name} has {count} rows", { name: "UPS-A1", count: 12 }), "UPS-A1 has 12 rows");
  const english = createTranslator("en", { known: "{name}: {count}" }, {});
  assert.equal(english.t("known", { name: "UPS-A1", count: "12" }), "UPS-A1: 12");

  // A value with a letter that runs from right to left is set apart in any sentence.
  assert.equal(isolate("\u0645\u0648\u0642\u0639"), apart("\u0645\u0648\u0642\u0639"));
  assert.equal(isolate("\u05d0"), apart("\u05d0"));
  assert.equal(english.t("known", { name: "\u0645\u0648\u0642\u0639", count: "12" }), `${apart("\u0645\u0648\u0642\u0639")}: 12`);

  // In a sentence that runs from right to left, every value is.
  assert.equal(isolate("UPS-A1", "rtl"), apart("UPS-A1"));
  const arabic = createTranslator("ar", { known: "{name} {count}" }, {});
  assert.equal(arabic.t("known", { name: "UPS-A1", count: "12" }), `${apart("UPS-A1")} ${apart("12")}`);
  assert.equal(arabic.t("known", {}), "{name} {count}");
});

test("an element in a sentence is left to set its own direction", () => {
  const element = { tag: "bdi" };
  const arabic = createTranslator("ar", { known: "{name}: {count} {unit}" }, {});
  assert.deepEqual(arabic.pieces("known", { name: element, count: 3, unit: "kW" }), [
    element,
    ": ",
    apart("3"),
    " ",
    apart("kW"),
  ]);
  const english = createTranslator("en", { known: "{name}: {count} {unit}" }, {});
  assert.deepEqual(english.pieces("known", { name: element, count: 3, unit: "kW" }), [
    element,
    ": ",
    "3",
    " ",
    "kW",
  ]);
});

test("a plural form that a language lacks falls back to other, then to English", () => {
  const english = { "x.one": "one thing", "x.other": "{count} things" };
  const thai = createTranslator("th", { "x.other": "{count} x" }, english);
  assert.equal(thai.plural("x", 1), "1 x");
  const spanish = createTranslator("es", { "x.other": "{count} cosas" }, english);
  assert.equal(spanish.plural("x", 1), "1 cosas");
  const hindi = createTranslator("hi", {}, english);
  assert.equal(hindi.plural("x", 1), "one thing");
  assert.equal(hindi.plural("x", 5), "5 things");
  assert.equal(hindi.plural("y", 5), "y");
});

test("numbers keep Latin digits in every language", () => {
  for (const { code } of LANGUAGES) {
    const shown = createTranslator(code, {}, {}).number(1234567);
    assert.equal(NATIVE_DIGITS.test(shown), false, `${code}: ${shown}`);
    assert.equal(shown.replace(/\D/g, ""), "1234567", `${code}: ${shown}`);
  }
  for (const code of ["ar", "hi", "th"]) {
    const translator = createTranslator(code, { "x.other": "{count}" }, {});
    const shown = code === "ar" ? apart(translator.number(2026)) : translator.number(2026);
    assert.equal(translator.plural("x", 2026), shown);
    assert.equal(NATIVE_DIGITS.test(translator.plural("x", 2026)), false, code);
  }
});

test("the separators of a number follow the language", () => {
  assert.equal(createTranslator("en", {}, {}).number(1234567), "1,234,567");
  assert.equal(createTranslator("de", {}, {}).number(1234567), "1.234.567");
  assert.equal(createTranslator("hi", {}, {}).number(1234567), "12,34,567");
  assert.equal(createTranslator("en", {}, {}).number(42), "42");
});

test("a language file is an object of sentences that names the selector", () => {
  assert.equal(isLanguageFile({ "language.label": "Language" }), true);
  assert.equal(isLanguageFile({ "language.label": "Sprache", "nav.tree": "Anlagenbaum" }), true);

  // What answers in place of a file: nothing, a list, a text, an empty
  // object, the error object of a proxy.
  for (const other of [null, undefined, [], ["language.label"], "language.label", 7, {}]) {
    assert.equal(isLanguageFile(other), false, JSON.stringify(other));
  }
  assert.equal(isLanguageFile({ error: "not found" }), false);
  assert.equal(isLanguageFile(JSON.parse('{"error": "not found"}')), false);

  // Every value is text.
  assert.equal(isLanguageFile({ "language.label": 1 }), false);
  assert.equal(isLanguageFile({ "language.label": "Language", "nav.tree": null }), false);
  assert.equal(isLanguageFile({ "language.label": "Language", nav: { tree: "Asset tree" } }), false);

  // A plain object and nothing that only looks like one.
  assert.equal(isLanguageFile(new Map([["language.label", "Language"]])), false);
  assert.equal(isLanguageFile(Object.create({ "language.label": "Language" })), false);
});

test("the choice is stored and read back", () => {
  const storage = memoryStorage();
  assert.equal(readStoredLanguage(storage.open), null);
  assert.equal(storeLanguage(storage.open, "de"), true);
  assert.equal(storage.values.get(STORAGE_KEY), "de");
  assert.equal(readStoredLanguage(storage.open), "de");
});

test("a stored value that names no language is ignored", () => {
  assert.equal(readStoredLanguage(memoryStorage({ [STORAGE_KEY]: "klingon" }).open), null);
  const storage = memoryStorage();
  assert.equal(storeLanguage(storage.open, "klingon"), false);
  assert.equal(storage.values.size, 0);
});

test("a storage that fails is tolerated", () => {
  const denied = () => {
    throw new Error("SecurityError");
  };
  assert.equal(readStoredLanguage(denied), null);
  assert.equal(storeLanguage(denied, "de"), false);

  const full = () => ({
    getItem: () => {
      throw new Error("read failed");
    },
    setItem: () => {
      throw new Error("QuotaExceededError");
    },
  });
  assert.equal(readStoredLanguage(full), null);
  assert.equal(storeLanguage(full, "de"), false);

  assert.equal(readStoredLanguage(() => null), null);
  assert.equal(storeLanguage(() => undefined, "de"), false);
});
