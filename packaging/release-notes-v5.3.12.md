**🆕 MudaRemote v5.3.12**

### 🐛 Bug Fixes
- **No More `$tu` Spam:** The bot could mistake its own `$tu` for one you sent by hand, check again right away, and keep going in a loop. It now only reacts to a `$tu` you actually sent.
- **No More Rolling With 0 Rolls Left:** That same loop could make the bot roll on old status info after your rolls were already used up. That's gone too.
- **Other Servers Are Ignored:** A `/tu` you use in another server no longer changes what the bot thinks about the server it plays in.
- **Kakera Wait On Portuguese And French Servers:** When Mudae said you couldn't react to kakera yet, the bot could read the wrong time from `$tu` and wait hours instead of minutes. It now reads the right line.

Restart the bot after updating.
