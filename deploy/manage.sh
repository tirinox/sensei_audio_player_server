#!/bin/sh
# manage.py inside the running API container. As root: /srv/sensei/app/deploy/manage.sh <command>
exec /srv/sensei/app/deploy/compose.sh exec api python manage.py "$@"
