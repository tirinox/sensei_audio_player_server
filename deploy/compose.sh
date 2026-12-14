#!/bin/sh
# docker compose of the app with the server's settings. As root: /srv/sensei/app/deploy/compose.sh ps|logs -f|...
# The API listens on BIND from the env file (quizdev: 172.18.0.1:8010, where nginx_proxy looks for it).
export SENSEI_HOME=/srv/sensei
export SENSEI_UID="$(id -u sensei)" SENSEI_GID="$(id -g sensei)"
export SENSEI_BIND="$(sed -n 's/^BIND=//p' "$SENSEI_HOME/env")"
exec docker compose -p sensei -f "$SENSEI_HOME/app/docker-compose.yml" "$@"
