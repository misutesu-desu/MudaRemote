**🆕 MudaRemote v5.3.17**

### 🐛 Bug Fixes
- **Event Cards For Every Account:** The bot already clicked free event cards like the Christmas ones, but with several accounts only one of them did. Now each account clicks, and the bonus rolls get used sooner.
- **Checks `$tu` After A Reconnect:** When Discord drops and comes back, the bot now checks your rolls and claim again instead of waiting quietly for the next reset.
- **No Double Rolling After A Reconnect:** If Discord reconnected while the bot was starting, one account could run twice at the same time and send extra commands. It now runs once.
- **Light And Dark Kakera In Other Languages:** The bot now reads these results when Mudae is not set to English, so its power estimate stays right.
- **Fewer `$tu` With A `$dk` Schedule:** If the bot already knows your `$dk` is not ready yet, it waits for it instead of checking at the scheduled time.
- **Portuguese Wishes:** Wishes are now recognized when Mudae is set to Brazilian Portuguese.
- **Sphere Colours You Turn Off Stay Off:** If you took purple, blue and teal out of Target Sphere Emojis, the bot could still click them. It now only clicks the colours in your list. If you have a very old preset and want those three, check that `spP`, `spB` and `spT` are in the list.

Thanks to raiomarco for the contributions! ❤️

Restart the bot after updating.
