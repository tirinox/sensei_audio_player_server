# Deploy

One server, Ubuntu/Debian: nginx in front, gunicorn under systemd, SQLite, everything under `/srv/sensei`:

```
/srv/sensei/          home of the `sensei` user
  app/                this repository
  data/               DATA_DIR: db.sqlite3, media/ (audio), static/, mapping.csv
  audio_db/           copy of the old audio DB, only for import_audio
  env                 environment (see env.example)
```

**quizdev (japplayer.znatokia.ru):** nginx there is the Docker container `nginx_proxy`, configured from the
`znatokia-ingress` repo (`nginx/conf.d/japplayer.conf`, `/srv/sensei/data` mounted at `/var/www/sensei`).
So skip the nginx/certbot steps below; in `/srv/sensei/env` set `BIND=172.18.0.1:8010` (gateway of the `web`
network) and allow it: `ufw allow from 172.18.0.0/16 to 172.18.0.1 port 8010 proto tcp`.

Replace `example.com` below with the domain. Its DNS A record must point to the server before certbot.

## First setup (as root)

```bash
apt update && apt install -y nginx certbot python3-certbot-nginx git sqlite3

useradd --system --create-home --home-dir /srv/sensei --shell /bin/bash sensei
chmod 755 /srv/sensei   # nginx reads data/static and data/media
sudo -iu sensei sh -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
sudo -iu sensei git clone https://github.com/tirinox/sensei_audio_player_server.git app
sudo -iu sensei sh -c 'cd app && ~/.local/bin/uv sync --frozen --no-dev'

cp /srv/sensei/app/deploy/env.example /srv/sensei/env
nano /srv/sensei/env    # SECRET_KEY, ALLOWED_HOSTS=example.com
chown root:sensei /srv/sensei/env && chmod 640 /srv/sensei/env

sudo -u sensei /srv/sensei/app/deploy/manage.sh migrate
sudo -u sensei /srv/sensei/app/deploy/manage.sh collectstatic --noinput

cp /srv/sensei/app/deploy/sensei.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now sensei

sed 's/example.com/YOUR.DOMAIN/' /srv/sensei/app/deploy/nginx.conf > /etc/nginx/sites-available/sensei
ln -s /etc/nginx/sites-available/sensei /etc/nginx/sites-enabled/
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx
certbot --nginx -d YOUR.DOMAIN
```

## Data

From the Mac (the old audio DB and the edited mapping):

```bash
rsync -av SenseiAudioPlayer/audio_db/ root@SERVER:/srv/sensei/audio_db/
rsync -av sensei_audio_player_server/data/mapping.csv root@SERVER:/srv/sensei/data/
```

On the server:

```bash
chown -R sensei:sensei /srv/sensei/audio_db /srv/sensei/data
sudo -u sensei /srv/sensei/app/deploy/manage.sh import_audio /srv/sensei/audio_db /srv/sensei/data/mapping.csv
sudo -u sensei /srv/sensei/app/deploy/manage.sh createsuperuser
```

Then in `https://YOUR.DOMAIN/admin/`: add a Student, give it the textbooks, copy its code.

Check: `curl -c /tmp/c -H 'Content-Type: application/json' -d '{"code":"CODE"}' https://YOUR.DOMAIN/api/login`,
then `curl -b /tmp/c https://YOUR.DOMAIN/api/library`.

## Updates

```bash
/srv/sensei/app/deploy/update.sh   # as root: pull, sync, migrate, collectstatic, restart
```

Logs: `journalctl -u sensei -f`, `/var/log/nginx/error.log`.
