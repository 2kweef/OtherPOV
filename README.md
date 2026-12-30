# OtherPOV

**See your Valorant plays from the other side.** OtherPOV finds the streamers in your matches and jumps straight to your kills, aces and clutches in their stream.

![OtherPOV showing a match on Bind, with the streamer's video, a list of highlights and the rounds](docs/main.png)

- **Your highlights, from their screen.** Pick an ace, a clutch or a round, and the stream opens at that moment.
- **Finds streamers by name or by score.** It can spot someone even if their Twitch name is nothing like their Riot ID.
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

## What you see for each match

![The scoreboard with both teams, their agents and ranks, next to a map of kills and deaths](docs/match.png)

Both teams with their agents and ranks, and where each fight happened. The **Everything** tab lists all your kills and deaths, not just the highlights.

<sub>The players and matches in these screenshots are made up.</sub>

## What to expect

- **Most matches won't have a streamer in them.** That's normal.
- **Old streams disappear.** Twitch keeps them for 60 days for Partners and Prime or Turbo users, 14 for Affiliates and 7 for everyone else. OtherPOV can look back up to 30 days.
- **The first scan is slow.** Later ones only check new matches.
- **Searching by score only covers matches played while OtherPOV was running**, so leave it open in the tray.
- **Searching by score uses data:** roughly 1 GB an hour while Valorant is open and half that when it's closed, so at least 12 GB if it runs all day. In Settings you can limit it to when Valorant is open, or turn it off.

<details>
<summary><b>How searching by score works</b></summary>

OtherPOV saves the strip with the score and clock from the preview image of each live Valorant stream, every 5 minutes while Valorant is open on your PC and every 10 minutes when it isn't. It keeps nothing else from the picture, and deletes the strips after 12 hours. They take up around 500 MB.

Once one of your matches has finished, it compares those scores with it. Streams that fit are checked in the saved broadcast, where the score and the round clock both have to match yours in at least 4 rounds.

It doesn't touch the game or the Riot client. It checks whether Valorant is in Windows' list of running programs, and nothing more.

</details>

<details>
<summary><b>Build it yourself</b></summary>

Install [Python 3.12](https://www.python.org/downloads/release/python-31210/) and double-click `build.bat`. Python 3.13 and newer don't work, because the text reader has no build for them. To get an installer as well, install Inno Setup first with `winget install JRSoftware.InnoSetup`.

To run the tests: `pip install -e ".[dev]"`, then `pytest`.

**Publishing a version**

1. Raise the version in `otherpov/__init__.py`, `pyproject.toml` and `installer.iss`.
2. Run `build.bat`.
3. Make a GitHub release and attach `dist\OtherPOV-Setup.exe`, keeping that exact name.
4. Set the tag to the same version number, such as `0.3.3`. The **Update** button compares the tag with the app's own version, so they have to match.

</details>

<details>
<summary><b>Run the scanner on a server</b></summary>

Any machine with Python 3.12, ffmpeg and yt-dlp:

```
pip install -e .
CLIPS_PASSWORD=choose-one python -m clipsvalorant serve --host 0.0.0.0 --no-open
```

It reads its keys from a `.env` file in this folder: `HENRIK_API_KEY`, `RIOT_NAME`, `RIOT_TAG`, `RIOT_REGION`, `TWITCH_CLIENT_ID` and `TWITCH_CLIENT_SECRET`.

Then choose **On a server** in the app and enter its address and password. Keep it on your home network and don't forward its port. The server scans when asked, and only finds streamers by name. Timed scans and searching by score aren't built for it yet.

</details>

## Credits and licence

Built on [clipsvalorant](https://github.com/omer-khawar/clipsvalorant) by Omer Khawar, which does the match lookup and stream matching. Match data comes from [HenrikDev](https://api.henrikdev.xyz/dashboard/), and artwork from [valorant-api.com](https://valorant-api.com).

MIT, including clipsvalorant's copyright notice. See `LICENSE` and the `licenses` folder.

OtherPOV isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Valorant artwork belongs to Riot Games. Clips belong to the streamers who made them, so ask before reposting one.
