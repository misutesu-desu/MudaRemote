**🆕 MudaRemote v5.3.11**

### ✨ New Features
- **Automatic Perk 10 Upgrades:** Turn on "Upgrade perk 10 automatically" and the bot spends your spheres on `$oic` once its sphere games are done. It reads `$mmz-` to pick characters, checks Mudae's price before saying yes and answers no if anything looks off. There is also an "Upgrade perk 10 now" button.
- **Fast Setup:** One click sends a `$ta` message so your `$tu` shows everything the bot reads, including your kakera and sphere stock. It is sent once per account. This replaces your own `$tu` layout.
- **Key Limit Pause Choice:** Pause on Key Limit can now stop only rolls. `$tu`, `$daily`, `$dk` and sphere games keep running during the hour.
- **Your Own `$tu` Counts:** When you type `$tu` or `/tu` yourself, the bot reads Mudae's answer and uses it right away instead of sending another one. Extra rolls from `$us` and similar are picked up without waiting.
- **Press T For A Fresh `$tu`:** Press `t` in the bot window and every running bot checks `$tu` now.

### ⚡ Improvements
- **Typing Commands By Hand:** When you type a Mudae command yourself while the bot runs, the bot waits for Mudae's reply before its own setup or upgrade messages, so the questions do not get mixed up.

### 🐛 Bug Fixes
- **Scheduled `$dk` On Time:** A `$dk` set for a time of day could wait until the next roll reset. It now goes out at the minute you set.
- **No More `$tu` From Other Servers:** Someone using `$tu` in a different server could make the bot send `$tu` in yours. The bot now only listens to the server it rolls in.

Thanks to YoRu72 for the original versions of the perk 10, fast setup and key limit features.

Restart the bot after updating.
