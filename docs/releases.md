# Releases

A release is a tag `vX.Y.Z` on `main` with a section in the
[changelog](../CHANGELOG.md) and these files on its
[page](https://github.com/NishikawaButterfly/critical-facilities-manager/releases):

| File | What it is |
| --- | --- |
| `critical_facilities_manager-X.Y.Z.tar.gz` | The source archive: the application, its migrations, `alembic.ini`, the scripts, and the guides |
| `critical_facilities_manager-X.Y.Z-py3-none-any.whl` | The package alone, with the web pages and the migrations |
| `critical-facilities-manager-X.Y.Z-requirements.txt` | The packages that it needs, in the versions that CI tests, with their hashes |
| `critical-facilities-manager-X.Y.Z.cdx.json` | The same packages with their licenses: a software bill of materials in the CycloneDX format |
| `SHA256SUMS` | The SHA-256 of the other four |

Version 0.3.1 and earlier have none of them. A
[workflow](../.github/workflows/release.yml) builds the files from the tagged
commit, so they do not depend on anybody's computer.

## Install a release

It needs Python 3.12 or later. Download the files into one directory, and put the
number of the release in place of `X.Y.Z`:

```bash
tar --extract --file critical_facilities_manager-X.Y.Z.tar.gz
cd critical_facilities_manager-X.Y.Z
python -m venv .venv
.venv/bin/python -m pip install --require-hashes --requirement ../critical-facilities-manager-X.Y.Z-requirements.txt
.venv/bin/python -m pip install --no-deps ../critical_facilities_manager-X.Y.Z-py3-none-any.whl
```

On Windows the programs of the environment are in `.venv\Scripts`. The directory is
then what the [administrator guide](admin-guide/README.md) calls a checkout, with the
tested versions of every package. Go on with its chapter on
[configuration](admin-guide/02-configuration.md). For a newer release of an
installation, read [Upgrades](admin-guide/13-upgrades.md) first.

The package is not on PyPI, so do not install it from there by its name.

## Check a release

The checksums show that a download is complete:

```bash
sha256sum --check SHA256SUMS
```

They come from the same page as the files, so they do not show who made them. The
signed provenance does. With the [GitHub CLI](https://cli.github.com/):

```bash
gh attestation verify critical_facilities_manager-X.Y.Z.tar.gz --repo NishikawaButterfly/critical-facilities-manager
```

It passes only if a workflow of this repository built that very file, and it names the
workflow and the tag. Each of the five files has one.

## Make a release

1. In a pull request, raise the version in every place that `tests/test_release.py`
   checks, and run `uv lock`. Give the changelog section its version, date and link.
   The test fails while they disagree.
2. Merge it, and wait for CI on `main`.
3. Push an annotated tag `vX.Y.Z` on the merge commit. The workflow refuses a tag that
   is not the version of the package. It installs the files in an empty environment,
   migrates a new database, creates the first administrator, starts the application,
   and leaves the files in a draft release.
4. Write the notes of the draft, with what an operator of the earlier version has to
   know, and publish it.

A tag and its files do not change after that. A mistake gets a new version.
