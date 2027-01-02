#!/usr/bin/env bash
# Install the built package in an environment with nothing else, and use it there
# without the checkout.
#
# try-package.sh <directory with the wheel and its *-requirements.txt> <new directory> <version>
set -euo pipefail
dist="$(realpath "$1")"
version="$3"
mkdir "$2"
cd "$2"

python -m venv --without-pip .venv
install() { python -m pip --python .venv install --disable-pip-version-check --quiet "$@"; }
install --require-hashes --requirement "${dist}"/*-requirements.txt
install --no-deps --no-index "${dist}"/*.whl
python -m pip --python .venv check

test "$(.venv/bin/cfm --version)" = "cfm ${version}"
.venv/bin/cfm db upgrade head
.venv/bin/cfm db check
.venv/bin/cfm bootstrap first-admin > /dev/null

.venv/bin/uvicorn cfm.main:app &
trap 'kill %1' EXIT
get() { curl --fail --show-error --silent "$@"; }
get --retry 30 --retry-delay 1 --retry-connrefused http://127.0.0.1:8000/api/v1/health | tee health.json
grep --fixed-strings --quiet "\"version\":\"${version}\"" health.json
get http://127.0.0.1:8000/ui/ | grep --fixed-strings '<title>'
# The page in each of its languages: the files are in the package and are served.
for language in en es zh-Hans ar de hi th pl fr ru ja; do
  get "http://127.0.0.1:8000/ui/locales/${language}.json" | grep --fixed-strings --count '"nav.tree"'
done
