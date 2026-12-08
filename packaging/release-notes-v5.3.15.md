**🆕 MudaRemote v5.3.15**

### 🐛 Bug Fixes
- **Scheduled `$dk` On Time With Timing Variation:** With Timing Variation on, a time in Auto $dk Daily Schedule could wait until the next roll reset. The `$dk` now goes out at the time you set.
- **No `$dk` Right After A Restart:** Starting the bot used to spend a stored `$dk` at once for a schedule time that passed hours earlier. Now only a time from the last 10 minutes still counts.
- **Hybrid Instant Claim Max Rank Limit Can Be Turned Off:** Setting it to 0 used to bring back 200. 0 now turns the rank rule off.

### ⚡ Improvements
- **Why Auto `$rolls` Was Skipped:** When your rolls run out with a claim ready and the bot does not use `$rolls`, the log now names the setting that held it back.

Restart the bot after updating.
