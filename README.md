# OtherPOV

**See your Valorant plays from the other side.** OtherPOV finds the streamers in your matches and jumps straight to your kills, aces and clutches in their stream.

![OtherPOV showing a match on Bind, with the streamer's video, a list of highlights and the rounds](docs/main.png)

- **Finds streamers by name or by score,** even if their Twitch name is nothing like their Riot ID.
- **Jumps to your highlights,** or to any round, kill or death.
- **Saves clips** before Twitch deletes the stream, with the chat from that moment.
- **Makes vertical clips and montages,** ready to post.
- **Runs by itself,** on your PC or on a server you can open from your phone.
- **Doesn't touch your game.** It only looks at matches that have finished.

**Contents:** [Get started](#get-started) · [Getting the best out of it](#getting-the-best-out-of-it) · [Features](#features) · [Run it on a server](#run-it-on-a-server) · [Settings](#settings) · [What to expect](#what-to-expect) · [If something isn't working](#if-something-isnt-working)

## Get started

You need Windows and some free keys. Get the keys first, as they take the longest.

### 1. Get your keys

| Key | Where to get it |
| --- | --- |
| HenrikDev key | Join the HenrikDev Discord, then get a free Basic key from the [dashboard](https://api.henrikdev.xyz/dashboard/). |
| Twitch Client ID and Client Secret | Turn on two-factor authentication for your Twitch account, then register an app in the [Twitch console](https://dev.twitch.tv/console/apps). Set the redirect URL to `http://localhost` and the client type to Confidential. The secret is under **Manage**, then **New Secret**. |

Use your own keys and don't share them. They have limits, so two people on one key slow each other down.

### 2. Install it

Download **OtherPOV-Setup.exe** from the [latest release](https://github.com/2kweef/OtherPOV/releases/latest) and run it. Windows may say it doesn't recognise the app, because it isn't signed. Click **More info**, then **Run anyway**.

### 3. Choose where it runs

![The first screen, asking whether to scan on this PC or on a server](docs/setup.png)

| | On this PC | On a server |
| --- | --- | --- |
| Good for | Trying it out, or if you don't have a server | Anyone with a machine that's always on |
| Works when your PC is off | No | Yes |
| Open it from a phone or Mac | No | Yes |
| Uses your PC while you play | A little | No |

For a PC, choose **On this PC**, add your Riot ID and keys, and click **Check and start**. For a server, see [Run it on a server](#run-it-on-a-server). You can start on your PC and move to a server later without losing anything.

## Getting the best out of it

**Have it running before you play.** This matters more than anything else. While it's open, it keeps the score from live Valorant streams, so it can find a streamer soon after your match. Matches it wasn't open for need a much slower search.

- **Turn on Start with Windows** in Settings, and close the window to the tray instead of quitting.
- **Leave it open for about half an hour after your last match** so it can finish looking. If you can't, open it again within 12 hours. After that, the live scores are deleted.
- **Keep live streams on every 5 minutes.** Twitch redraws its previews about that often, so checking every 10 misses roughly half of them. If you updated from a version before 0.6.1, check this in Settings, as it keeps what you had before.
- **Save the clips you like within a week.** Many streams are deleted after 7 days. Saved clips stay until you delete them.
- **Confirm the ones it isn't sure about.** If a stream says **Not certain** and it's your match, click **Yes, this is my match**. It then works out the exact timing.
- **Know who was streaming?** Use **Check a streamer by name** at the bottom of the sidebar instead of waiting.
- **If it affects your game,** turn on **Search one stream at a time** and leave **Go easy on the processor** on.

## Features

### Highlights, kills and deaths

Pick a match, then an ace, clutch or round, and the stream opens at that moment. The **Everything** tab lists all your kills and deaths. Below it are both teams with their agents and ranks, and a map of where each fight happened. Click a player's name to copy their Riot ID.

![The scoreboard with both teams, their agents and ranks, next to a map of kills and deaths](docs/match.png)

### Best plays

Your highlights from every match in one list, aces first.

![The Best plays page, listing aces and clutches with their map, round and streamer](docs/best.png)

### Saving clips

Click **Save a clip** under the video and choose a start and end. Clips are MP4s, from 3 seconds to 5 minutes long, in the quality they were streamed in. You choose where each one goes:

- **OtherPOV or Server** keeps it under **Saved clips** with its chat. On a server, you can watch it from any device. There's room for 5 GB.
- **This PC or This device** downloads it. On Windows it goes in `Downloads\OtherPOV`.

### Vertical clips and montages

Open a saved clip and click **Make it vertical**, then drag a box around the streamer's camera. The camera goes on top with the game underneath.

To join clips together, open **Saved clips** and click **Make a montage**. It takes 2 to 20 clips, up to 15 minutes in total.

Ask the streamer before you post their stream.

### Chat

The **Chat** tab replays what chat said, in time with the video.

## Run it on a server

A machine that's always on can do all the scanning, so your PC doesn't have to. The app on your PC then shows what it found.

**On Proxmox**, open the shell of your Proxmox host and paste:

```
bash -c "$(curl -fsSL https://github.com/2kweef/OtherPOV/releases/latest/download/install-server.sh)"
```

It makes a small container (2 cores, 3 GB of memory, 16 GB of disk) that gives way to your other containers when the processor is busy. On Ubuntu 24.04 or Debian 12, run the same line as root and it installs there instead.

At the end it shows an address and a password. In the app, open **Settings**, click **Use a server instead** and enter them. If you were already scanning on your PC, it offers to move your keys, matches and progress over.

### Straight after installing

1. **Give it a fixed address** in your router. Otherwise the app loses it when the address changes.
2. **Turn on Update the server automatically** in Settings.
3. **Open it on your phone** at its address, such as `http://192.168.1.50:8765`, and use **Add to Home Screen**. Picking a moment opens it on Twitch at the right second.

**Don't forward its port in your router.** The home address isn't encrypted. To use it away from home, see below.

### Updating and passwords

- **Updates:** with automatic updates on, it checks every hour. It finishes the clip, streamer check or match it's on first, for up to 30 minutes, and carries on with the rest afterwards. If a new version won't start, it goes back to the one before. To update by hand, paste the install line again.
- **Password:** to choose your own, run `pct exec 102 -- /usr/local/bin/otherpov-password`, with your container's number in place of 102.

### Encrypted, and away from home

This uses [Tailscale](https://tailscale.com), which is free for personal use. Run one of these in your Proxmox shell, with your container's number, and follow the links it shows:

| Who it's for | Command |
| --- | --- |
| Your own devices, with Tailscale installed on each | `pct exec 102 -- /usr/local/bin/otherpov-https` |
| Anyone with the link and the password | `pct exec 102 -- /usr/local/bin/otherpov-https public` |

It gives you an `https://` address. Twitch's player works there, so streams play on the page. Everybody shares the one password and can change the settings, so only give it to people you trust.

Add `only` instead of `public` to close the unencrypted home address as well, or `off` to undo it all.

## Settings

| Setting | Recommended | Why |
| --- | --- | --- |
| Scan automatically | Every hour | It also scans about 10 minutes after each match, unless this is set to Never. |
| Find streamers who use another name | Every 5 minutes | Finds the most. Uses very roughly 400 MB an hour on a busy evening; every 10 minutes uses half. |
| Look back | 14 days | 30 finds a few more, but the first search takes longer. |
| Search saved streams | On | Covers matches it wasn't open for. Turn it off if you have a data limit. |
| Go easy on the processor | On | Uses up to 2 cores. |
| Search one stream at a time | Off | Turn it on if the search affects your game. |
| Start with Windows | On, if it runs on your PC | It has to be open while you play. |
| Install updates automatically | Up to you | It waits until the window is closed and nothing is being scanned. |

## What to expect

- **Most matches won't have a streamer in them.** That's normal.
- **Some streamers can't be found.** If they don't save their streams, there's nothing to open.
- **Old streams disappear.** Twitch keeps them for 60 days for Partners and Prime or Turbo users, 14 for Affiliates and 7 for everyone else. OtherPOV can look back up to 30 days.
- **The first search is slow.** Names come first and are quick. Then it searches saved streams for matches it wasn't open for, in the background, which can take hours and use tens of GB. You can stop it for one account in the sidebar.

## If something isn't working

- **"Live watching is off" in the sidebar:** click **Turn it on**. Without it, most streamers take much longer to find.
- **A streamer hasn't shown up:** give it about half an hour after the match, then try **Check a streamer by name**.
- **The app can't reach your server:** check you're on your home network and that the server's address hasn't changed.
- **Your antivirus blocks it:** the app isn't signed, which some scanners distrust. Only download it from this page. You can check the file on [VirusTotal](https://www.virustotal.com) or [build it yourself](#build-it-yourself).
- **Anything else:** open **Settings** and click **Copy log**. Your keys are left out, so you can paste it into an [issue](https://github.com/2kweef/OtherPOV/issues). It can include your Riot ID and other players' names, so check it first.

Your keys are kept in Windows Credential Manager, or in a private file on a server. Everything else on a PC is in `%LOCALAPPDATA%\OtherPOV`.

<sub>The players and matches in these screenshots are made up.</sub>

## How it finds people

<details>
<summary><b>Searching by score</b></summary>

OtherPOV saves the strip with the score and clock from the preview image of each live Valorant stream, every 5 minutes, or every 10 if you choose that in Settings. It downloads only the top of the picture, and deletes the strips after 12 hours. They take up around 1 GB.

Once one of your matches has finished, it compares those scores with it. Streams that fit are checked in the saved broadcast, where the score and the round clock both have to match yours in at least 4 rounds. About 15 minutes after the match, it also opens the saved streams that the pictures couldn't rule out.

It remembers the streamers it finds. When one of the players from that match turns up in another of yours, their channel is checked first.

For matches played while it wasn't running, it collects a list of channels that stream Valorant, finds which had a stream saved from when you were playing, and looks at the score in a frame or two of each.

It doesn't touch the game or the Riot client, and it doesn't check whether they're running.

</details>

## Build it yourself

<details>
<summary><b>Steps</b></summary>

Install [Python 3.12](https://www.python.org/downloads/release/python-31210/) and double-click `build.bat`. Python 3.13 and newer don't work, because the text reader has no build for them. To get an installer as well, install Inno Setup first with `winget install JRSoftware.InnoSetup`.

To run the tests: `pip install -e ".[dev]"`, then `pytest`.

**Publishing a version**

1. Raise the version in `otherpov/__init__.py`, `pyproject.toml` and `installer.iss`.
2. Upload the code to the repository.
3. Make a GitHub release with the same version number as its tag, such as `0.6.1`, and attach nothing. GitHub builds the three files and adds them, which takes about 15 minutes. The **Update** button compares the tag with the app's own version, so they have to match.

To build them yourself instead, run `build.bat` and attach all three files from `dist`, keeping their names: `OtherPOV-Setup.exe`, `OtherPOV-Server.tar.gz` and `install-server.sh`. GitHub's own build compiles the app's launcher from source, which virus scanners are less likely to object to than the ready-made one `build.bat` uses.

</details>

## Credits and licence

Built on [clipsvalorant](https://github.com/omer-khawar/clipsvalorant) by Omer Khawar, which does the match lookup and stream matching. Match data comes from [HenrikDev](https://api.henrikdev.xyz/dashboard/), and artwork from [valorant-api.com](https://valorant-api.com).

MIT, including clipsvalorant's copyright notice. See `LICENSE` and the `licenses` folder.

OtherPOV isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Valorant artwork belongs to Riot Games. Clips belong to the streamers who made them, so ask before reposting one.
