**🆕 MudaRemote v5.3.10**

### ✨ New Features
- **One Log File per Preset:** Logs now go into a `logs` folder, one file per preset each time it starts, like `Remote1-2026-11-30_23-59-59_log.txt`. Old logs are no longer deleted at 5 MB, so you can always send the log from when something happened.
- **Snipe Chat Delay:** Choose how long the bot waits before sending its chat message after a snipe with Snipe Chat Delay Min and Max. A long wait no longer holds up the next claim or Kakera click.
- **Memory Report in Expert Logs:** With Expert Logs on, the bot writes a short memory summary once an hour.

### ⚡ Improvements
- **Lower Memory Use Over Time:** The bot no longer keeps a record of every slash command and button click it sends, and it gives freed memory back to the system once an hour. Cloud bots that stay on for a long time should use less RAM.
- **Quieter Cloud Logs:** On installs that can't save files, the bot no longer retries saving the Kakera button image on every roll.

Restart the bot after updating.
