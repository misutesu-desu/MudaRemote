**🆕 MudaRemote v5.3.13**

### ✨ New Features
- **Claims Made By Hand:** When you claim a character yourself while the bot runs, the bot sees it and stops trying to claim until your next reset.

### 🐛 Bug Fixes
- **Auto-Divorce While Others Roll:** When other players rolled in the same channel, the bot could miss Mudae's confirmation question and the divorce quietly stopped. It now catches the question and the result as they arrive, and says in the log when a divorce did not go through.
- **Your Own `$tu` From Any Channel:** A `$tu` you type in any channel of the bot's server is now used by the bot instead of it sending another one right after.
- **Scheduled `$dk` After A Cooldown:** If your last `$tu` showed `$dk` still on cooldown, the scheduled time could pass and the `$dk` waited for the next reset. The bot now checks `$tu` at the scheduled minute and uses the `$dk` if it is ready.
- **Panic Hour Claims Good Rolls Right Away:** With Hybrid Smart Panic Claim on, a roll that meets your minimum is claimed at once instead of waiting for the end of the batch. Rolls older than Mudae's longest claim time are skipped.
- **Saving Settings On Windows:** Saving could fail with "Access is denied" when another program, like an antivirus or the running bot, was reading your presets at that moment. The editor now waits a moment and tries again.

Thanks to YoRu72 for the hand claim and panic hour changes.

Restart the bot after updating.
