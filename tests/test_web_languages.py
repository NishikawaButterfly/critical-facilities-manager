"""The languages of the web page: the files, their keys and what they name.

``locales/en.json`` holds every sentence that the page writes, and each other
language has a file with the same keys. Nothing reads these files before a
browser does, so the suite reads them here: the keys, the placeholders, the
plural forms, and the codes of the API that the page shows through them.

What a browser does with the files is in :mod:`tests.test_browser_smoke`, and
the logic that picks a language and fills a sentence is in ``tests/js``.
"""

from __future__ import annotations

import json
import re
import tomllib
from enum import StrEnum
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from httpx import AsyncClient

from cfm.domain import (
    AssetCriticality,
    AssetStatus,
    LocationKind,
    MaintenanceOrderStatus,
    MaintenanceOrderType,
    UserRole,
    WorkPermitStatus,
)
from cfm.web import PINNED_MEDIA_TYPES, WEB_DIR

pytestmark = pytest.mark.anyio

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIR = PROJECT_ROOT / "src" / "cfm"
LOCALES_DIR = WEB_DIR / "locales"

LANGUAGES = ("en", "es", "zh-Hans", "ar", "de", "hi", "th", "pl", "fr", "ru", "ja")
"""The languages of the page, in the order of its selector. English is the source."""

TRANSLATIONS = LANGUAGES[1:]

STORAGE_KEY = "cfm.lang"
"""Where the page keeps the choice of the reader."""

PLURAL_FORMS = {
    "en": {"one", "other"},
    "es": {"one", "many", "other"},
    "zh-Hans": {"other"},
    "ar": {"zero", "one", "two", "few", "many", "other"},
    "de": {"one", "other"},
    "hi": {"one", "other"},
    "th": {"other"},
    "pl": {"one", "few", "many", "other"},
    "fr": {"one", "many", "other"},
    "ru": {"one", "few", "many", "other"},
    "ja": {"other"},
}
"""The plural categories of each language, as ``Intl.PluralRules`` names them."""

ALL_PLURAL_FORMS = frozenset({"zero", "one", "two", "few", "many", "other"})

SAME_AS_ENGLISH: dict[str, frozenset[str]] = {
    **{code: frozenset() for code in TRANSLATIONS},
    # "Status" is the German word too.
    "de": frozenset({"tree.detail.status"}),
    # "Status" is the Polish word too.
    "pl": frozenset({"tree.detail.status"}),
    # "Type", "site" and "incident" are French words, written as the English ones.
    "fr": frozenset(
        {
            "tree.detail.type",
            "tree.detail.site",
            "code.location_kind.site",
            "code.entity_type.incident",
        }
    ),
}
"""Keys whose sentence is the same in a language as in English.

An acronym, a unit, a name or a word that two languages share can be. Any
other sentence that equals the English one was left untranslated, and the
suite fails on it.
"""

CODES: dict[str, type[StrEnum]] = {
    "role": UserRole,
    "location_kind": LocationKind,
    "asset_status": AssetStatus,
    "asset_criticality": AssetCriticality,
    "order_type": MaintenanceOrderType,
    "order_status": MaintenanceOrderStatus,
    "permit_status": WorkPermitStatus,
}
"""The enumerations of the API that the page shows, by the group of their keys."""

KEY = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)+$")
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
LETTER = re.compile(r"[^\W\d_]")


def language_file(code: str) -> dict[str, str]:
    """The sentences of one language, as the page loads them."""
    path = LOCALES_DIR / f"{code}.json"
    assert path.is_file(), f"the page has no file for the language {code}"
    loaded: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def split_plural(key: str) -> tuple[str, str | None]:
    """A key and its plural form, when its last part names one."""
    base, _, last = key.rpartition(".")
    return (base, last) if last in ALL_PLURAL_FORMS else (key, None)


def plain_keys(messages: dict[str, str]) -> set[str]:
    return {key for key in messages if split_plural(key)[1] is None}


def plural_groups(messages: dict[str, str]) -> dict[str, set[str]]:
    groups: dict[str, set[str]] = {}
    for key in messages:
        base, form = split_plural(key)
        if form is not None:
            groups.setdefault(base, set()).add(form)
    return groups


def placeholders(sentence: str) -> set[str]:
    return set(PLACEHOLDER.findall(sentence))


def web_table(name: str) -> dict[str, Any]:
    table: dict[str, Any] = json.loads((WEB_DIR / name).read_text(encoding="utf-8"))
    return table


# --------------------------------------------------------------------------
# The files
# --------------------------------------------------------------------------


def test_english_holds_every_sentence_under_a_flat_key() -> None:
    english = language_file("en")
    assert english, "the English file is empty"
    for key, sentence in english.items():
        assert KEY.match(key), key
        assert isinstance(sentence, str), key
        assert sentence.strip(), key


@pytest.mark.parametrize("code", LANGUAGES)
def test_the_plural_forms_of_a_language_are_its_own(code: str) -> None:
    """Each sentence with a count has ``other``, and no form the language lacks."""
    for base, forms in plural_groups(language_file(code)).items():
        assert "other" in forms, base
        assert forms <= PLURAL_FORMS[code], base


@pytest.mark.parametrize("code", ["pl", "fr", "ru", "ja"])
def test_a_counted_sentence_has_every_plural_form_of_the_language(code: str) -> None:
    """Four forms in Polish and in Russian, three in French, one in Japanese.

    A form that is missing is shown in the form ``other``, which is wrong for
    a count such as 2 or 5 in Polish and in Russian.
    """
    groups = plural_groups(language_file(code))
    assert groups, code
    for base, forms in groups.items():
        assert forms == PLURAL_FORMS[code], base


def test_french_writes_a_count_of_millions_as_any_other_count() -> None:
    """``many`` is the form of a whole number of millions, written here with digits."""
    french = language_file("fr")
    for base in plural_groups(french):
        assert french[f"{base}.many"] == french[f"{base}.other"], base


@pytest.mark.parametrize("code", TRANSLATIONS)
def test_a_language_has_the_keys_of_english(code: str) -> None:
    english = language_file("en")
    messages = language_file(code)
    assert plain_keys(messages) == plain_keys(english)
    assert set(plural_groups(messages)) == set(plural_groups(english))


@pytest.mark.parametrize("code", TRANSLATIONS)
def test_a_language_keeps_the_placeholders_of_english(code: str) -> None:
    """A sentence names the same values in every language.

    A plural form may leave the count out, as "one" does where the word says it.
    """
    english = language_file("en")
    messages = language_file(code)
    for key in plain_keys(english):
        assert placeholders(messages[key]) == placeholders(english[key]), key
    for base in plural_groups(english):
        expected = placeholders(english[f"{base}.other"])
        assert placeholders(messages[f"{base}.other"]) == expected, base
        for form in plural_groups(messages)[base]:
            assert placeholders(messages[f"{base}.{form}"]) <= expected, f"{base}.{form}"


@pytest.mark.parametrize("code", TRANSLATIONS)
def test_a_language_has_no_empty_sentence(code: str) -> None:
    for key, sentence in language_file(code).items():
        assert isinstance(sentence, str), key
        assert sentence.strip(), key


@pytest.mark.parametrize("code", TRANSLATIONS)
def test_a_language_leaves_no_sentence_in_english(code: str) -> None:
    english = language_file("en")
    messages = language_file(code)
    for key, sentence in messages.items():
        if key not in english or key in SAME_AS_ENGLISH[code]:
            continue
        if not LETTER.search(PLACEHOLDER.sub("", english[key])):
            continue
        assert sentence != english[key], key


# --------------------------------------------------------------------------
# Serving
# --------------------------------------------------------------------------


@pytest.mark.parametrize("code", LANGUAGES)
async def test_a_language_file_is_served(anon_client: AsyncClient, code: str) -> None:
    messages = language_file(code)
    response = await anon_client.get(f"/ui/locales/{code}.json")
    assert response.status_code == 200
    assert PINNED_MEDIA_TYPES[".json"] in response.headers["content-type"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.json() == messages


def test_the_language_files_are_declared_as_package_data() -> None:
    """The directory is in ``package-data``, so a new language ships with the build."""
    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = pyproject["tool"]["setuptools"]["package-data"]["cfm"]
    for code in LANGUAGES:
        # As setuptools reads a pattern: ``*`` stays inside one directory.
        route = PurePosixPath(f"web/locales/{code}.json")
        assert any(route.match(pattern) for pattern in patterns), route


def test_the_package_check_asks_for_each_language_file() -> None:
    """The installed package is asked for every language, without the checkout."""
    script = (PROJECT_ROOT / ".github" / "try-package.sh").read_text(encoding="utf-8")
    for code in LANGUAGES:
        assert re.search(rf"(?<![\w-]){re.escape(code)}(?![\w-])", script), code
    assert "/ui/locales/" in script


# --------------------------------------------------------------------------
# What the page names
# --------------------------------------------------------------------------


def test_the_page_lists_the_languages_in_their_order() -> None:
    source = (WEB_DIR / "i18n.js").read_text(encoding="utf-8")
    assert tuple(re.findall(r'code: "([A-Za-z-]+)"', source)) == LANGUAGES
    assert f'"{STORAGE_KEY}"' in source


def test_english_names_each_code_that_the_page_shows() -> None:
    """A status, a role or a kind is shown by its name, and each one has a name."""
    english = language_file("en")
    for group, enumeration in CODES.items():
        for member in enumeration:
            assert f"code.{group}.{member.value}" in english, f"{group}: {member.value}"


def test_english_names_each_kind_of_audit_event() -> None:
    """Every ``action`` that the application records has a name on the timeline."""
    english = language_file("en")
    recorded: set[str] = set()
    for path in SOURCE_DIR.rglob("*.py"):
        if path.name == "cli.py":
            continue
        # The rest of the line too: an action can be one of two, by a condition.
        for written in re.findall(r"\baction=(.*)", path.read_text(encoding="utf-8")):
            recorded.update(re.findall(r'"([a-z_]+)"', written))
    assert recorded, "no audit action was found in the source"
    assert {"constraint_joined", "constraint_retired"} <= recorded
    for action in recorded:
        assert f"code.audit_action.{action}" in english, action


def test_english_names_each_kind_of_record_in_the_trail() -> None:
    """Every ``entity_type`` that an audit entry can carry has a name."""
    english = language_file("en")
    source = "\n".join(path.read_text(encoding="utf-8") for path in SOURCE_DIR.rglob("*.py"))
    kinds = set(re.findall(r'\bENTITY_TYPE = "([a-z_]+)"', source))
    assert kinds, "no entity type was found in the source"
    for kind in kinds:
        assert f"code.entity_type.{kind}" in english, kind


def test_english_names_each_step_and_field_of_the_board() -> None:
    """The two tables hold the structure, and the language files hold the names."""
    english = language_file("en")
    orders = web_table("order-actions.json")
    permits = web_table("permit-actions.json")

    for status in orders["statuses"]:
        assert f"board.column.{status}" in english, status
    fields = [permits["request"]["field"]]
    for group, table in (("order", orders), ("permit", permits)):
        for actions in table["actions"].values():
            for action in actions:
                assert f"action.{group}.{action['path']}" in english, action["path"]
                assert f"sending.{group}.{action['path']}" in english, action["path"]
                if "field" in action:
                    fields.append(action["field"])
    assert "action.permit.request" in english
    assert "sending.permit.request" in english
    for field in fields:
        assert f"field.{field['name']}" in english, field["name"]

    def holds_a_label(node: object) -> bool:
        if isinstance(node, dict):
            return any(key in {"label", "labels"} or holds_a_label(node[key]) for key in node)
        return isinstance(node, list) and any(holds_a_label(item) for item in node)

    assert not holds_a_label(orders), "order-actions.json still names something"
    assert not holds_a_label(permits), "permit-actions.json still names something"


def test_each_refusal_named_by_its_code_is_one_the_api_answers() -> None:
    """A heading keyed by an ``error_code`` belongs to a code that exists."""
    english = language_file("en")
    source = "\n".join(path.read_text(encoding="utf-8") for path in SOURCE_DIR.rglob("*.py"))
    named = [key.removeprefix("error.code.") for key in english if key.startswith("error.code.")]
    assert named, "no refusal has a heading of its own"
    for code in named:
        assert f'"{code}"' in source, code


# --------------------------------------------------------------------------
# What the markup and the styles may hold
# --------------------------------------------------------------------------


class _Markup(HTMLParser):
    """The text and the attributes of the page, as its markup holds them."""

    NAMED = frozenset({"title", "aria-label", "alt", "placeholder"})

    def __init__(self) -> None:
        super().__init__()
        self.open: list[tuple[str, dict[str, str | None]]] = []
        self.sentences: list[str] = []
        self.attributes: list[str] = []
        self.inline: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        self.attributes += [f"{tag} {name}" for name in given if name in self.NAMED]
        if "style" in given or tag == "style" or (tag == "script" and "src" not in given):
            self.inline.append(tag)
        if tag not in {"meta", "link", "input"}:
            self.open.append((tag, given))

    def handle_endtag(self, tag: str) -> None:
        while self.open and self.open.pop()[0] != tag:
            pass

    def handle_data(self, data: str) -> None:
        if not data.strip() or not self.open:
            return
        tag, given = self.open[-1]
        # The name of the product, until the page has asked the server for it.
        if tag == "title" or given.get("id") == "app-name":
            return
        self.sentences.append(data.strip())


def test_the_markup_holds_no_sentence_and_nothing_inline() -> None:
    """The sentences are in the language files, and the page stays free of inline code."""
    markup = _Markup()
    markup.feed((WEB_DIR / "index.html").read_text(encoding="utf-8"))
    assert markup.sentences == []
    assert markup.attributes == []
    assert markup.inline == []


class _Elements(HTMLParser):
    """Every element of the page, with the attributes that its markup gives it."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found.append((tag, dict(attrs)))


def page_elements() -> list[tuple[str, dict[str, str | None]]]:
    """The elements of ``index.html``, in page order."""
    elements = _Elements()
    elements.feed((WEB_DIR / "index.html").read_text(encoding="utf-8"))
    return elements.found


def test_the_markup_leaves_every_control_off_and_the_links_hidden() -> None:
    """The page as its markup draws it offers nothing to use.

    A script switches the controls on once the page has its text. Until the
    scripts have loaded, and on a page whose scripts never load, a control
    that was on would do nothing, and a link without its text is an empty
    box. So each control is off in the markup, and the skip link and the tabs
    are hidden there.
    """
    elements = page_elements()
    controls = [
        (tag, given) for tag, given in elements if tag in {"button", "input", "select", "textarea"}
    ]
    assert {given.get("id") for _, given in controls} >= {
        "token-input",
        "token-forget",
        "language-select",
    }
    switched_on = [given.get("id") or tag for tag, given in controls if "disabled" not in given]
    assert switched_on == []

    links = [
        given
        for _, given in elements
        if {"skip-link", "tabs"} & set((given.get("class") or "").split())
    ]
    assert len(links) == 2, "the page has lost its skip link or its tabs"
    assert [given.get("class") for given in links if "hidden" not in given] == []
    # Outside the hidden tabs the skip link is the only link of the markup.
    tabs = [given for tag, given in elements if tag == "a" and "data-view" in given]
    assert len([tag for tag, _ in elements if tag == "a"]) == len(tabs) + 1


def test_the_note_of_the_selector_is_in_the_page_from_the_start() -> None:
    """A screen reader announces a sentence that comes into a region it already knows.

    A region that is hidden until it has something to say comes into the page
    together with its text, and is then often not announced. So the note is
    never hidden: it is empty when there is nothing to say.
    """
    notes = [given for _, given in page_elements() if given.get("id") == "language-note"]
    assert len(notes) == 1, "the page has lost the note of the selector"
    assert notes[0].get("role") == "status"
    assert "hidden" not in notes[0]
    script = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "note.hidden" not in script
    styles = re.sub(r"(?s)/\*.*?\*/", "", (WEB_DIR / "app.css").read_text(encoding="utf-8"))
    rules = dict(re.findall(r"(?s)([^{}]+)\{([^{}]*)\}", styles))
    of_the_note = {
        selector.strip(): body for selector, body in rules.items() if "language__note" in selector
    }
    assert not any("display" in body for body in of_the_note.values())
    # Empty, the note takes no room.
    assert re.sub(r"\s+", " ", of_the_note[".language__note:empty"]).strip() == "margin: 0;"


SCRIPT_TOKEN = re.compile(
    r"""(?s)/\*.*?\*/|//[^\n]*|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`"""
)
"""A comment or a string of a script, whichever starts first."""

TWO_WORDS = re.compile(r"[^\W\d_]{2,}(?: \$\{[^}]*\})* [^\W\d_]{2,}")
"""Two words with a space between them, or with values that the script puts between them."""

NAMES_NOT_SENTENCES = re.compile(r"""(?:\bclass|"aria-describedby"):[^,;{}]*$""")
"""What stands before a string that lists class names or the ids of other elements."""

CODE_WITH_SPACES: frozenset[str] = frozenset({"Authorization: Bearer <token>"})
"""Strings of two words that are code, and so the same in every language."""

SENTENCES_OF_A_SCRIPT: dict[str, str] = {
    "The text of the page could not be loaded. Reload the page.": (
        "shown when the English file cannot be read, and then no file can say it"
    ),
}
"""The sentences that a script may hold, each with the reason."""


def script_sentences(source: str) -> list[str]:
    """The strings of a script that read as a sentence: two words with a space between."""
    found = []
    for token in SCRIPT_TOKEN.finditer(source):
        text = token.group()
        if text.startswith(("/*", "//")):
            continue
        value = text[1:-1]
        if not TWO_WORDS.search(value) or value in CODE_WITH_SPACES:
            continue
        if value in SENTENCES_OF_A_SCRIPT:
            continue
        line_start = source.rfind("\n", 0, token.start()) + 1
        if NAMES_NOT_SENTENCES.search(source[line_start : token.start()]):
            continue
        found.append(value)
    return found


def test_a_sentence_in_a_script_is_found() -> None:
    """The search sees a sentence, and passes over a comment, a class list and code."""
    planted = """
      // A comment may say "two words" freely.
      /* So may "this one". */
      el("p", { class: "message level-warning", text: "Nothing to show" });
      el("textarea", { "aria-describedby": led ? `${id}-hint message-${id}` : id });
      const header = "Authorization: Bearer <token>";
      const address = "https://example.org/a b";
      const told = `Loaded ${count} entries`;
    """
    assert script_sentences(planted) == ["Nothing to show", "Loaded ${count} entries"]


def test_the_scripts_hold_no_sentence() -> None:
    """Every sentence is in a language file, so no state of the page is left in English."""
    scripts = sorted(WEB_DIR.rglob("*.js"))
    assert len(scripts) >= 7
    left = {
        script.relative_to(WEB_DIR).as_posix(): sentences
        for script in scripts
        if (sentences := script_sentences(script.read_text(encoding="utf-8")))
    }
    assert left == {}


def test_the_sentence_that_a_script_may_hold_is_in_the_script_that_starts_the_page() -> None:
    """The list of allowed sentences names what app.js holds, once, and nothing else."""
    scripts = {
        script.relative_to(WEB_DIR).as_posix(): script.read_text(encoding="utf-8")
        for script in sorted(WEB_DIR.rglob("*.js"))
    }
    for sentence in SENTENCES_OF_A_SCRIPT:
        holders = {name: source.count(f'"{sentence}"') for name, source in scripts.items()}
        assert {name: count for name, count in holders.items() if count} == {"app.js": 1}


def test_a_token_and_a_note_are_typed_in_their_own_direction() -> None:
    """A token is code, typed left to right; a note takes the direction of its text."""
    markup = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    token_input = re.search(r"(?s)<input\b[^>]*\bid=\"token-input\"[^>]*>", markup)
    assert token_input is not None
    assert 'dir="ltr"' in token_input.group()
    board = (WEB_DIR / "views" / "board.js").read_text(encoding="utf-8")
    note = re.search(r"(?s)el\(\"textarea\", \{(.*?)\}\)", board)
    assert note is not None
    assert 'dir: "auto"' in note.group(1)


def test_the_styles_mirror_and_download_no_font() -> None:
    """Logical properties only, so that a right-to-left page mirrors."""
    styles = (WEB_DIR / "app.css").read_text(encoding="utf-8")
    physical = re.findall(
        r"(?m)^\s*(?:(?:margin|padding|border)-(?:left|right)[\w-]*|left|right|float)\s*:"
        r"|text-align:\s*(?:left|right)",
        styles,
    )
    assert physical == []
    assert "@font-face" not in styles
    assert "url(" not in styles
    for language in ("ar", "hi", "th"):
        assert f":lang({language})" in styles, language
    # A badge shows a name in the language, which a fixed-pitch face breaks up.
    rules = dict(re.findall(r"(?s)([^{}]+)\{([^{}]*)\}", re.sub(r"(?s)/\*.*?\*/", "", styles)))
    own_face = [
        selector.strip()
        for selectors, body in rules.items()
        if re.search(r"font-family:\s*inherit", body)
        for selector in selectors.split(",")
    ]
    for language in ("ar", "hi", "th", "zh-Hans", "ja"):
        assert f":lang({language}) .badge" in own_face, language
    # A slanted letter of these scripts is a distortion, not an emphasis.
    upright = [
        selector.strip()
        for selectors, body in rules.items()
        if re.search(r"font-style:\s*normal", body)
        for selector in selectors.split(",")
    ]
    for language in ("ar", "hi", "th", "zh-Hans", "ja"):
        assert f":lang({language}) .empty" in upright, language


JAPANESE_FONTS = (
    "Hiragino Sans",
    "Hiragino Kaku Gothic ProN",
    "Yu Gothic UI",
    "Yu Gothic",
    "Meiryo",
    "Noto Sans CJK JP",
    "Noto Sans JP",
)
"""The Japanese fonts that the systems bring: macOS, Windows, Linux and Android."""

GENERAL_FAMILIES = frozenset(
    {
        "system-ui",
        "ui-sans-serif",
        "ui-serif",
        "ui-rounded",
        "-apple-system",
        "BlinkMacSystemFont",
        "sans-serif",
        "serif",
    }
)
"""Names that a system answers with a font of its own language, whatever the page is in."""

CHINESE_FONT = re.compile(
    r"\b(?:SC|TC|HK|CN|TW)\b|PingFang|YaHei|JhengHei|SimSun|SimHei|DengXian|Heiti|Songti|WenQuanYi"
)
"""A font that draws a character shared by Chinese and Japanese in its Chinese shape."""


def font_families(value: str) -> list[str]:
    """The names of a font list, in their order and without their quotes."""
    return [name.strip().strip("\"'") for name in value.split(",")]


def before_the_japanese_fonts(families: list[str]) -> list[str]:
    """The names that may draw Chinese shapes and stand before the first Japanese font."""
    first = min(
        (families.index(font) for font in JAPANESE_FONTS if font in families),
        default=len(families),
    )
    return [
        name for name in families[:first] if name in GENERAL_FAMILIES or CHINESE_FONT.search(name)
    ]


def test_a_japanese_page_names_japanese_fonts_before_any_that_may_draw_chinese_shapes() -> None:
    """Japanese and Chinese share characters that each language draws in its own shape.

    A general family name is answered by the system with the font of its own
    language, and a Chinese font draws the Chinese shape. So the Japanese page
    has a font list of its own, where the Japanese fonts stand before both. A
    font that holds Latin letters only may stand first.
    """
    styles = re.sub(r"(?s)/\*.*?\*/", "", (WEB_DIR / "app.css").read_text(encoding="utf-8"))
    rules = {
        selector.strip(): body
        for selectors, body in re.findall(r"(?s)([^{}]+)\{([^{}]*)\}", styles)
        for selector in selectors.split(",")
    }

    # The list of every other language, with a Japanese font at its end, is what fails.
    common = re.search(r"font:\s*16px/1\.5\s+([^;]+);", rules["body"])
    assert common is not None, "the page no longer sets its font on body"
    assert before_the_japanese_fonts([*font_families(common.group(1)), "Meiryo"]) == [
        "system-ui",
        "-apple-system",
        "Noto Sans CJK SC",
        "PingFang SC",
        "Microsoft YaHei",
        "sans-serif",
    ]

    assert "body:lang(ja)" in rules, "the Japanese page has no font list of its own"
    # The family alone: the size and the line height stay those of the page.
    own = re.fullmatch(r"\s*font-family:\s*([^;]+);\s*", rules["body:lang(ja)"])
    assert own is not None, rules["body:lang(ja)"]
    families = font_families(own.group(1))
    for font in JAPANESE_FONTS:
        assert font in families, font
    assert before_the_japanese_fonts(families) == []
    assert not any(CHINESE_FONT.search(name) for name in families), families
    assert families[-1] == "sans-serif"
