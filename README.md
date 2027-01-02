# OtherPOV

**See your Valorant plays from the other side.** OtherPOV finds the streamers in your matches and jumps straight to your kills, aces and clutches in their stream.

![OtherPOV showing a match on Bind, with the streamer's video, a list of highlights and the rounds](docs/main.png)

- **Your highlights, from their screen.** Pick an ace, a clutch or a round, and the stream opens at that moment.
- **Finds streamers by name or by score.** It can spot someone even if their Twitch name is nothing like their Riot ID. If it isn't certain a stream is your match, you can confirm it.
- **Keep the good ones.** Save any moment as an MP4, up to 5 minutes long, before Twitch deletes the stream. Keep it in OtherPOV to watch from any device, or download it.
- **See what chat said.** Chat replays beside the stream, and is saved with your clips.
- **Your best plays in one list**, from every match, aces first.
- **Ready to post.** Make a clip vertical with the streamer's camera on top, or join several into a montage. Ask the streamer first.
- **Runs in the background.** It scans on a timer and tells you when it finds something.
- **Doesn't touch your game.** It only looks at matches that have finished.

## Get started

You need Windows and some free keys.

1. Download **OtherPOV-Setup.exe** from the [latest release](https://github.com/2kweef/OtherPOV/releases/latest) and run it. Windows may say it doesn't recognise the app, because it isn't signed. Click **More info**, then **Run anyway**.
2. Choose **On this PC**.
3. Add your Riot ID and your keys, then click **Check and start**.

![The first screen, asking whether to scan on this PC or on a server](docs/setup.png)

### Getting your keys

| Key | Where to get it |
| --- | --- |
| HenrikDev key | Join the HenrikDev Discord, then get a free Basic key from the [dashboard](https://api.henrikdev.xyz/dashboard/). |
| Twitch Client ID and Client Secret | Turn on two-factor authentication for your Twitch account, then register an app in the [Twitch console](https://dev.twitch.tv/console/apps). Set the redirect URL to `http://localhost` and the client type to Confidential. The secret is under **Manage**, then **New Secret**. |

Use your own keys and don't share them. They're kept in Windows Credential Manager. Everything else is in `%LOCALAPPDATA%\OtherPOV`.

## Run it on a server

If you have a machine that's always on, it can do all the scanning, so your PC doesn't have to stay awake. The app on your PC then just shows what it found.

**On Proxmox**, open the shell of your Proxmox host and paste:

```
bash -c "$(curl -fsSL https://github.com/2kweef/OtherPOV/releases/latest/download/install-server.sh)"
```

It makes a small container (2 cores, 3 GB of memory, 16 GB of disk) that gives way to your other containers when the processor is busy. On Ubuntu 24.04 or Debian 12, run the same line as root and it installs there instead.

At the end it shows an address and a password. In the app, open **Settings**, click **Use a server instead** and enter them. If you were already scanning on your PC, it offers to move your keys, matches and progress over.

### On your phone, Mac or any other computer

Open the server's address in a browser, such as `http://192.168.1.50:8765`, and log in with its password. You get the same list, highlights and scoreboards, and picking a moment opens it on Twitch at the right second. On a phone, use **Add to Home Screen** to keep it like an app.

### Looking after it

- **Update it:** paste the same line again, or turn on **Update the server automatically** in Settings and it checks every hour. It finishes the clip, streamer check or match it's on first, for up to 30 minutes, and carries on with the rest afterwards. If a new version won't start, it goes back to the one before.
- **Change its password:** `pct exec 102 -- /usr/local/bin/otherpov-password`, with your container's number.
- **Don't forward its port.** The home address isn't encrypted. To use it away from home, see below.
- **Give it a fixed address** in your router, or the app will lose it when the address changes.

### Encrypted, and away from home

This uses [Tailscale](https://tailscale.com), which is free for personal use. Run one of these in your Proxmox shell, with your container's number, and follow the links it shows:

| Who it's for | Command |
| --- | --- |
| Your own devices, with Tailscale installed on each | `pct exec 102 -- /usr/local/bin/otherpov-https` |
| Anyone with the link and the password | `pct exec 102 -- /usr/local/bin/otherpov-https public` |

It gives you an `https://` address. Twitch's player works there, so clips play on the page. Everybody shares the one password and can change the settings, so only give it to people you trust.

Add `only` instead of `public` to close the unencrypted home address as well, or `off` to undo it all.

## What you see for each match

![The scoreboard with both teams, their agents and ranks, next to a map of kills and deaths](docs/match.png)

Both teams with their agents and ranks, and where each fight happened. The **Everything** tab lists all your kills and deaths, not just the highlights. Click a player's name to copy their Riot ID.

If you already know who was streaming, click **Check a streamer by name** at the bottom of the list and OtherPOV checks them straight away.

<sub>The players and matches in these screenshots are made up.</sub>

## What to expect

- **Most matches won't have a streamer in them.** That's normal.
- **Old streams disappear.** Twitch keeps them for 60 days for Partners and Prime or Turbo users, 14 for Affiliates and 7 for everyone else. OtherPOV can look back up to 30 days.
- **The first search is slow.** Names come first and are quick. Then it searches saved streams for matches it wasn't open for, in the background, which can take hours and use tens of GB. You can turn that off in Settings, or stop it for one account in the sidebar.
- **It works best left open in the tray.** While it's running it watches the score in live streams, which finds more than looking back does.
- **Watching live streams uses data:** very roughly 400 MB an hour on a busy evening, and less when fewer people are streaming. In Settings you can check half as often for half the data, which misses a few more, or turn it off.

<details>
<summary><b>How searching by score works</b></summary>

OtherPOV saves the strip with the score and clock from the preview image of each live Valorant stream, every 5 minutes, or every 10 if you choose that in Settings. It downloads only the top of the picture, and deletes the strips after 12 hours. They take up around 1 GB.

For matches played while it wasn't running, it collects a list of channels that stream Valorant, finds which had a stream saved from when you were playing, and looks at the score in a frame or two of each.

Once one of your matches has finished, it compares those scores with it. Streams that fit are checked in the saved broadcast, where the score and the round clock both have to match yours in at least 4 rounds. About 15 minutes after the match, it also opens the saved streams that the pictures couldn't rule out.

It remembers the streamers it finds. When one of the players from that match turns up in another of yours, their channel is checked first.

It doesn't touch the game or the Riot client, and it doesn't check whether they're running.

</details>

<details>
<summary><b>Build it yourself</b></summary>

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
