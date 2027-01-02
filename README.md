<p align="center">
  <img src="icon.png" alt="MudaRemote" width="120">

  <h1 align="center">⚡ MudaRemote</h1>

  <p align="center">
    Mudae automation without babysitting config files all day
  </p>
</p>

<p align="center">
  <a href="https://github.com/misutesu-desu/MudaRemote/releases/latest"><img src="https://img.shields.io/badge/Download-Windows_.exe-0078D6?style=for-the-badge&logo=windows&logoColor=white"></a>
  <a href="https://discord.gg/4WHXkDzuZx"><img src="https://img.shields.io/badge/Discord-Join-5865F2?style=for-the-badge&logo=discord&logoColor=white"></a>
  <a href="https://github.com/misutesu-desu/MudaRemote/stargazers"><img src="https://img.shields.io/github/stars/misutesu-desu/MudaRemote?style=for-the-badge&logo=github&color=f5c518"></a>
  <a href="https://github.com/sponsors/misutesu-desu"><img src="https://img.shields.io/badge/Support-%E2%9D%A4-EA4AAA?style=for-the-badge&logo=githubsponsors&logoColor=white"></a>
</p>

<p align="center">
  <a href="README.fr.md">Français</a> •
  <a href="README.ja.md">日本語</a> •
  <a href="README.ko.md">한국어</a> •
  <a href="README.tr.md">Türkçe</a> •
  <a href="README.zh-CN.md">简体中文</a> •
  <a href="README.pt-BR.md">Português Brasileiro</a>
</p>

<p align="center">
  <img src="screenshots/editor.png" alt="MudaRemote editor" width="820">
</p>

---

MudaRemote handles the repetitive parts of Mudae for you.

Rolls, claims, Kakera, wishlists, `$mk`, `$rt`, multiple accounts and a bunch of the annoying little cases that come with trying to automate Mudae reliably.

If you're on Windows you can just download the `.exe`, open it and set everything up from the interface. You don't need Python and you don't need to edit JSON files just to get started.
Want to use the cloud version? [Try MudaRemote Pro for 14 days](https://mudaremote.misutesu.com/pro.html).
Don't want to leave your PC on all day? There's also an optional cloud version, **MudaRemote Pro**, that runs the bot on a server for you. More about it [further down](#mudaremote-pro-%EF%B8%8F).

> [!WARNING]
> MudaRemote is a self-bot. Self-bots are against Discord's Terms of Service and using one can get your account banned.
>
> There is no magic "safe mode" that makes a self-bot undetectable. Use it at your own risk and preferably not on an account you aren't willing to lose.

## Free, Pro and project support

**Free** runs on your own device. The open source app has no time limit.

**[Try Pro for 14 days](https://mudaremote.misutesu.com/pro.html)** with one cloud bot. After the trial, choose a plan on [GitHub Sponsors](https://github.com/sponsors/misutesu-desu) if you want to keep using cloud features.

| Plan | Price | What's included |
| --- | --- | --- |
| Pro | $5/month | Up to 5 cloud bots while your sponsorship is active |
| Pro | $10/month | Up to 10 cloud bots while your sponsorship is active |
| [Founder](https://github.com/sponsors/misutesu-desu?frequency=one-time) | $99 once | Pro access for as long as the service is available |

For a custom monthly amount starting at $5, each dollar covers one cloud bot, up to 20. [Compare plans](https://mudaremote.misutesu.com/pricing.html).

### [❤️ Support development](https://github.com/sponsors/misutesu-desu)

The $2 monthly Supporter tier and the $5 and $20 one-time gifts help me maintain the app, fix bugs and ship updates. These contributions don't include Pro. Sponsors can ask for the **Donator** role on Discord.

<details>
<summary>Prefer crypto?</summary>

<br>

That's fine too.

| Asset    | Network    | Address                              |
| :------- | :--------- | :----------------------------------- |
| Litecoin | Litecoin   | `LM16i4Sf34zmnGU35AuCmtyMSL3M4Nfutt` |
| USDT     | TRON TRC20 | `TQWeEprEbJyk1EcSHDk1pnn7rkgcsTBazp` |

If you want the Donator role after sending crypto, DM me on Discord with the transaction ID or a screenshot.

You can hide unrelated wallet information.

Never send anyone your seed phrase or private key.

</details>

---

## So what does it actually do?

A lot at this point 😅

The short version:

* 🎲 rolls automatically
* 💍 claims characters based on your rules
* 🎯 watches wishlists and series
* 💎 collects the Kakera you want
* 🔋 keeps track of Kakera power
* ♻️ handles `$dk`, `$rt`, `$us`, `$mk` and related flows
* 👥 can run and coordinate multiple presets
* 🕒 supports schedules and different roll timings
* 💤 can stay inactive during configured hours
* 💬 can wait when people are actively talking in the channel
* 🖥️ most settings are available through the desktop interface
* 🔄 checks for updates when the app starts

There are a lot more settings than that but you don't need to understand all of them before using the app.

---

## 🚀 Getting started on Windows

The easiest way to use MudaRemote is the standalone Windows build.

### 1. Download it

**[⬇️ Download the latest MudaRemote.exe](https://github.com/misutesu-desu/MudaRemote/releases/latest)**

You don't need to install Python for this version.

### 2. Put it somewhere

Create a folder for MudaRemote and put the `.exe` inside it.

Desktop is fine.

### 3. Open it

Double click `MudaRemote.exe`.

Quick Setup will ask for the important stuff first.

You'll mainly need:

* your Discord token
* the channel you want to use
* what kind of rolls you want
* what you want MudaRemote to claim
* which Kakera you want it to collect

### 4. Save and start

Check the summary and hit:

**▶ Save & Start Bot**

That's basically it.

You can mess with all the more specific settings later.

---

## 🎯 Claims

MudaRemote doesn't just click every character it sees.

You can decide what is worth claiming.

It supports things like:

* wishlist characters
* specific series
* minimum Kakera value
* rank filters
* ownership filters
* avoid lists
* own-roll-only rules
* instant matching claims
* end of window fallback claims
* event cards

It can also use `$rt` as part of configured claim flows when another claim right is needed.

---

## 💎 Kakera

You can choose which Kakera MudaRemote should collect and when.

It keeps track of power instead of blindly clicking until you're empty.

There is support for:

* Kakera priority
* separate power thresholds
* `$dk`
* `$mk`
* MK-only collection
* Chaos Mode
* sphere detection
* `$oh`
* `$oc`
* `$oq`
* `$ot`

If multiple eligible Kakera show up together, MudaRemote can use your configured priority instead of just clicking randomly.

Paid Kakera filters support **All** or **Any** matching across Wish/Starwish, OP Perk 5, MK, Chaos Key, Perk 8 and Shop 7. Chaos Key, Perk 8 and Shop 7 have separate controls. Free green Kakera and free bonus clicks remain eligible when paid filters do not match.

---

## 🎲 Rolls

You can use normal text rolls or supported slash commands.

Examples:

```text
$wa
$ha
$ma
/wa
```

Custom roll commands are supported too.

Roll batches can run:

* immediately
* on a schedule
* around claim resets
* after waiting for channel activity to calm down
* with configurable delays

You can also keep rolling for keys even when claiming isn't available.

---

## 👥 Multiple accounts

MudaRemote can run multiple presets at once.

Each preset keeps its own state but configured accounts can coordinate things like claim reservations and reset information.

This is useful if you're already managing multiple Mudae accounts and don't want to run completely separate copies of everything.

An alt can also give its harem pages to your main account with `$give` once its harem is big enough. The main account has to be running in the same app, and it only confirms gifts that are free and come from that alt.

---

## 🕒 Timing stuff

There are quite a few timing controls because Mudae automation gets messy very quickly once you stop assuming everything happens at exactly the expected second.

MudaRemote supports:

* random waits
* scheduled rolls
* sleep hours
* channel activity checks
* claim reset timing
* maintenance detection
* slash command fallback

These settings exist to control when the bot acts.

The first `$tu` status query runs promptly. Later queries can use a configurable random wait (default 0–40 minutes). Eligible rolls start after the response once the channel is quiet, without another random wait.

They do **not** make self-botting safe and they do not guarantee protection from Discord bans.

---

## MudaRemote Pro ☁️

MudaRemote Pro is for people who'd rather not keep their PC running all day just for Mudae.

Instead of running on your computer, your bot runs on a server. You open the same MudaRemote app, sign in, and check what it's doing from there.

What you get:

* ☁️ your bot keeps rolling and claiming while your PC is off
* 📜 an activity feed in plain words: what it claimed, what it missed, Kakera it collected, roll rounds and resets
* 🤖 an AI assistant that sets up your preset: tell it what you want in normal words, it shows you the changes and nothing is applied until you approve them
* 🔁 if the connection to Discord drops or the bot crashes, it reconnects or restarts by itself
* 🖥️ Local and Cloud live side by side in the same app, and using MudaRemote locally works exactly like before

The bot itself is still the open source MudaRemote. Pro is the hosted part on top of it.

### Start a trial or activate Pro

1. Open **Account** in the [Windows app](https://mudaremote.misutesu.com/pro.html) and select **Create account**. Your 14-day trial starts at signup and includes one cloud bot and the preset assistant.
2. To keep using Pro after the trial, choose a [monthly Pro tier or the one-time Founder tier](https://github.com/sponsors/misutesu-desu). Local use stays free.
3. For monthly Pro, run `/pro` in `#pro-request` on [Discord](https://discord.gg/4WHXkDzuZx), sign in with the GitHub account you used to sponsor, then paste the key into **Account**.

If something breaks, `#pro-support` is the place. Bugs and ideas go in `#pro-feedback` and `#pro-status` tells you whether the server is up.

A few honest things:

* it's a beta, so expect some rough edges. Tell me what you run into and I'll fix it
* the Windows installer isn't signed yet, so SmartScreen might warn you. Click **More info** and then **Run anyway**
* your Discord token is stored encrypted on the server
* a self-bot is still a self-bot. Running it on a server doesn't make it safe or undetectable, the warning at the top applies to Pro too

---

## 🔄 Updates

The Windows app checks for updates when it starts.

If a new version exists you'll see the changelog first.

You can install it or keep using your current version.

I don't like apps silently replacing themselves behind your back so the update is still your choice.

MudaRemote also verifies published builds and protects your presets while updating.

Windows and Android offer a stable/beta update toggle and a target version picker. You can upgrade, reinstall or return to a chosen release. Android keeps an active session on its current Python engine until you restart it to activate a staged update.

---

## 🧑‍💻 Running from source

If you're on Mac/Linux or you just prefer running the Python version:

```bash
git clone https://github.com/misutesu-desu/MudaRemote.git
cd MudaRemote
pip install -r requirements.txt
python mudae_preset_editor.py
```

Python 3.8+ is required.

You can also start a preset directly:

```bash
python mudae_preset_editor.py --preset "MyAccount"
```

---

## 🔑 About your Discord token

Your Discord token is basically your Discord password.

Treat it like one.

Don't post it in issues.

Don't send it to people in the Discord server.

Don't send it to me either.

MudaRemote stores tokens separately from your normal preset configuration.

On Windows it uses DPAPI encryption.

macOS and Linux use the system keyring where available.

Termux uses app-private storage with restricted permissions.

If you're not sure how to get your token or set things up, check the wiki or ask in the Discord server.

---

## 💬 Discord

There are **400+ people** in the MudaRemote Discord now.

People use it for:

* setup help
* reporting bugs
* comparing settings
* requesting features
* testing beta versions
* figuring out why Mudae decided to do something weird again

### [💬 Join the MudaRemote Discord](https://discord.gg/4WHXkDzuZx)

If something is broken, reporting it properly helps me much more than just saying "bot doesn't work" 😭

Useful links:

* 📖 [Troubleshooting & FAQ](https://github.com/misutesu-desu/MudaRemote/wiki/Troubleshooting)
* ⚙️ [Configuration Guide](https://github.com/misutesu-desu/MudaRemote/wiki/Configuration-Guide)
* 🐛 [Report a Bug](https://github.com/misutesu-desu/MudaRemote/issues)

---

## ⭐ Help other people find it

GitHub stars aren't money but they actually do help.

More stars means more people find the repo, more people test it and more bugs get found before they hit everyone else.

So if you've been using MudaRemote for a while:

### [⭐ Star MudaRemote](https://github.com/misutesu-desu/MudaRemote)

And if the project has saved you enough time that you want to throw a couple bucks my way:

### [❤️ Sponsor me on GitHub](https://github.com/sponsors/misutesu-desu)

No pressure either way.

I'm just glad people are actually using this thing.

---

## 📜 License

MudaRemote is released under the MIT License.

You're free to use, modify and redistribute it under the terms of the license.

See [LICENSE](LICENSE).

---

## ⚠️ One last reminder

MudaRemote is a self-bot.

Self-bots violate Discord's Terms of Service.

Using one can result in things like:

* your Discord account being banned
* removal from servers
* losing access to your Mudae progress

I can't guarantee your account will be safe and I can't take responsibility for what happens to an account using MudaRemote.

Use it because you understand the risk, not because somebody told you it's undetectable.

---

<p align="center">
  ⭐ If MudaRemote saved you some time, a star on GitHub helps other people find it.
</p>

<p align="center">
  made by someone who got tired of doing repetitive Mudae stuff manually ❤️
</p>
