#!/bin/sh
# Deploy the latest main. Run as root: /srv/sensei/app/deploy/update.sh
set -e
sudo -iu sensei sh -c 'cd app && git pull --ff-only && ~/.local/bin/uv sync --frozen --no-dev'
sudo -u sensei /srv/sensei/app/deploy/manage.sh migrate
sudo -u sensei /srv/sensei/app/deploy/manage.sh collectstatic --noinput
systemctl restart sensei
echo "Deployed $(sudo -u sensei git -C /srv/sensei/app log --oneline -1)"
