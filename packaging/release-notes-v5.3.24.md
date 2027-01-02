**🆕 MudaRemote v5.3.24**

### ✨ New Features
- **Edit One Token At A Time:** The Accounts page lists every account of a preset by name. Show, change or remove one without pasting the others again.

### 🐛 Bug Fixes
- **Kakera After The Key Limit:** On your own rolls, the bot keeps taking kakera from characters it has seen with 10 or more keys, even when the card shows the limit message.
- **Smart Timing Keeps Your Minimum:** A claim that just came back now uses the minimum value of the first round, not the one of the round that ended.
- **Fewer `$tu` Messages:** With no rolls left, the bot now waits for the next roll reset instead of sending an extra `$tu` every 30 minutes.
- **Correct Perk 8 Power Cost:** After your 40 half-power kakera, the bot now counts the normal power for Perk 8 kakera.
- **Auto Perk 10 Finds Your List:** The bot now reads your `$mmz-` list when its title has no apostrophe. It also ignores messages edited by other users.
- **Key Counts Are Not Starwishes:** A character with a key count next to its series no longer passes the Wish/Starwish filter by mistake.
- **Better Brazilian Portuguese Support:** The bot now reads the claim timer, the new marriage message, the `$us` refusal and the `$lk` card.
- **Preset List Follows Your Order:** The preset list at the top now uses the order you picked in Sort by.

Restart the bot after updating.
