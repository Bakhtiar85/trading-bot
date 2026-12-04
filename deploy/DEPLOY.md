# Server runbook (Linux)

Two small programs run side by side. Neither needs instructions once started.

| Service | What it does | Port |
|---|---|---|
| `gold-bot` | the trading bot (Binance DEMO, fake money) | none |
| `gold-dashboard` | read-only page for the trader | 8012, local only |
| Caddy | HTTPS in front of the dashboard | 80 and 443, public |

## One-time setup

```bash
sudo useradd -r -m goldbot
sudo mkdir -p /opt/gold-bot && sudo chown goldbot: /opt/gold-bot
# copy the project folder into /opt/gold-bot (without .venv, data, .env)
sudo -u goldbot bash -c 'cd /opt/gold-bot && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt'
```

Create `/opt/gold-bot/.env` (owner goldbot, `chmod 600`):

```
BINANCE_API_KEY=...        # Binance DEMO key (trading on, withdrawals off)
BINANCE_API_SECRET=...
DASH_USER=trader
DASH_PASSWORD=choose-a-long-password
```

Install and start:

```bash
sudo cp deploy/gold-bot.service deploy/gold-dashboard.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now gold-bot gold-dashboard
sudo apt install caddy            # then put deploy/Caddyfile in /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

Open ports 80 and 443 only. Never open 8012.

## Daily health check (30 seconds)

| Check | Command | Healthy |
|---|---|---|
| Bot alive | `curl -s https://YOUR-HOST/healthz` | `{"ok":true,...}` and HTTP 200 |
| Services | `systemctl is-active gold-bot gold-dashboard caddy` | three lines `active` |
| Recent log | `journalctl -u gold-bot -n 30 --no-pager` | lines like `no trade: no setup` every ~15 s |
| Disk | `df -h /opt/gold-bot` | not full |
| Clock | `timedatectl` | `System clock synchronized: yes` |

`/healthz` returns 503 when the bot has not reported for 90 seconds. Point an uptime
monitor (UptimeRobot, Better Stack) at it and have it message you.

## When something is wrong

| Symptom | What to do |
|---|---|
| Dashboard says "Bot is NOT responding" | `sudo systemctl restart gold-bot`, then read the log. Tell the developer the last 30 log lines |
| Log shows `Binance error -2015` | the API key is wrong, expired or IP-restricted: replace it in `.env`, restart |
| Log shows `Binance error` with another code | copy the line to the developer |
| Dashboard 401 / password lost | change `DASH_PASSWORD` in `.env`, `sudo systemctl restart gold-dashboard` |
| Server rebooted | nothing: both services start by themselves. The daily counters are kept on disk |

## Update the code

```bash
# copy the new files over /opt/gold-bot (keep .env and data/), then:
sudo systemctl restart gold-bot gold-dashboard
```

Data (trades, status) is in `/opt/gold-bot/data/`. Back it up if the history matters.

## Alternative: pm2 (one command for both)

`ecosystem.config.js` in the project root starts the bot and the dashboard together.

```bash
cd /opt/gold-bot
pm2 start ecosystem.config.js     # starts gold-bot and gold-dashboard
pm2 save                          # remember them
pm2 startup                       # run the printed command once: they start again after a reboot
pm2 status                        # both should say "online"
pm2 logs gold-bot --lines 30      # recent bot log
pm2 restart all                   # after copying new code
```

Use either pm2 or the two systemd services, not both. Caddy (HTTPS) is still needed in front of port 8012.
