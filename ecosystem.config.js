// pm2 config: starts the bot AND the dashboard with one command.
//   pm2 start ecosystem.config.js
// Capital and all other settings come from bot/config.py.
// Linux server paths. On Windows change script to ".venv\\Scripts\\python.exe".
module.exports = {
  apps: [
    {
      name: "gold-bot",
      script: ".venv/bin/python",
      args: "-m bot.runner --orders",
      interpreter: "none",
      cwd: __dirname,
      autorestart: true,
      restart_delay: 10000,
    },
    {
      name: "gold-dashboard",
      script: ".venv/bin/python",
      args: "-m bot.dashboard --host 127.0.0.1 --port 8012",
      interpreter: "none",
      cwd: __dirname,
      autorestart: true,
      restart_delay: 5000,
    },
  ],
};
