#!/bin/sh
set -e
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -m pip install -q --disable-pip-version-check -U -r requirements.txt || echo "Nie udało się zaktualizować bibliotek, próbuję uruchomić obecne."
exec .venv/bin/python app.py
