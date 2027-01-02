# Contributing

Reports of wrong results, questions and pull requests are welcome.

Do not put the details of a security problem in an issue. Open one that says only
that there is a problem, and a private report will be opened for you.

## Report a wrong result

Open an issue with the requests in their order, what each one answered, the version,
the database (SQLite or PostgreSQL), and what you expected. Leave the tokens out. Use made-up data. Do not send data of a real facility or client.

## Set up and check

The [README](README.md#local-development) says how to install the application for
development. CI runs these checks:

```bash
ruff format --check .
ruff check .
mypy
python -m pytest
```

It also runs the tests against PostgreSQL, the web pages in Chromium, and the
language logic and the order board of the page in Node
(`node --test "tests/js/*.test.mjs"`).

## Propose a change

- Open an issue first for a change of an answer of the API, of the database or of who may do what. It is cheaper to agree on it before it is written.
- Write the test first, and see it fail without your change.
- A change of a table needs a migration that works on SQLite and on PostgreSQL. Never change a migration that has been released.
- A check that leads to a write takes its lock first, in the order of [Locks](docs/architecture/locks.md).
- The [user guide](docs/user-guide/README.md) and the [administrator guide](docs/admin-guide/README.md) show what the application answers.
- A sentence of the web page goes into `src/cfm/web/locales/en.json`, under a key that says where it is used, and into the file of each other language. The markup and the scripts hold no sentence. The browser job keeps a picture of every view in every language, in the artifact `pages-in-each-language` of its run: look at them after a change of a sentence or of the styles. The artifact `narrow-pages-in-pairs` shows six languages at 320 and 375 pixels, each view without and with the rules that break a word longer than its line.
- A new language of the web page is a row at the end of `LANGUAGES` in `src/cfm/web/i18n.js` and a file `src/cfm/web/locales/<code>.json` with the keys of `en.json` and the plural forms of its own language. A script other than Latin and Cyrillic also touches `src/cfm/web/app.css`: its fonts, its line height where its letters stand taller, no italics, and a badge in the face of the page. The tests list the languages in `tests/js/i18n.test.mjs`, in `tests/test_web_languages.py`, which also holds the plural forms and the sentences that a language writes as English does, and in `tests/test_browser_smoke.py`; `.github/try-package.sh` asks the built package for each file. The README, chapters 15 and 19 of the user guide, chapter 8 of the administrator guide and the changelog name or count the languages.
- After a change of the requirements run `uv lock`.
- Add a line under *Unreleased* in the [changelog](CHANGELOG.md), for the people who use the program and do not read its code.
- Keep one subject in each pull request. Say what was wrong, what changes, how you checked it, and what it does not cover.

Contributions are published under the [license](LICENSE) of the project.
