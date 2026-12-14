#!/bin/sh
# Deploy the latest main: pull, rebuild the image, restart (migrate and collectstatic run at start).
# Run as root: /srv/sensei/app/deploy/update.sh
set -e
sudo -u sensei git -C /srv/sensei/app pull --ff-only
/srv/sensei/app/deploy/compose.sh up -d --build
docker image prune -f > /dev/null
echo "Deployed $(sudo -u sensei git -C /srv/sensei/app log --oneline -1)"
