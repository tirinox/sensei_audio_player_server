#!/bin/sh
# manage.py with the production environment. Run as the app user: sudo -u sensei /srv/sensei/app/deploy/manage.sh <command>
set -a
. /srv/sensei/env
set +a
cd /srv/sensei/app && exec .venv/bin/python manage.py "$@"
