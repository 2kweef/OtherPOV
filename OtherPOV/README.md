# OtherPOV

Finds the streamers in your Valorant matches and jumps to the moment you met them.

Built on [clipsvalorant](https://github.com/omer-khawar/clipsvalorant) by Omer Khawar, which does the match lookup and stream matching. OtherPOV adds the Windows app, timed scans, and connecting to a server.

## Install

Download **OtherPOV-Setup.exe** from the Releases page and run it. Windows may say it doesn't recognise the app, because it isn't signed. Click **More info**, then **Run anyway**.

On first launch, choose where the scanning happens:

- **On this PC.** You need a free [HenrikDev key](https://api.henrikdev.xyz/dashboard/) (join their Discord first) and a [Twitch app](https://dev.twitch.tv/console/apps) with two-factor authentication on your account, redirect URL `http://localhost`, and client type Confidential.
- **On a server.** You need the server's address and password.

Your keys are kept in Windows Credential Manager. Everything else is in `%LOCALAPPDATA%\OtherPOV`.

## What to expect

- It only finds matches where someone was streaming and their stream is still up. Twitch usually deletes streams after 7 to 14 days.
- It mostly finds streamers whose Twitch name is close to their Riot name, so it will miss some.
- The first scan is slow. Later ones only check new matches.

## Build it

**On GitHub:** every push to `main` builds the installer. Open the **Actions** tab, pick the latest run, and download `OtherPOV-Setup`. To publish a release, push a tag such as `v0.1.0`.

**On your PC:** install [Python 3.12](https://www.python.org/downloads/release/python-31210/) and double-click `build.bat`. Python 3.13 and newer don't work, because the text reader has no build for them.

**Tests:** `pip install -e ".[dev]"`, then `pytest`.

## Run the scanner on a server

Any machine with Python 3.12, ffmpeg and yt-dlp:

```
pip install -e .
CLIPS_PASSWORD=choose-one python -m clipsvalorant serve --host 0.0.0.0 --no-open
```

It reads its keys from a `.env` file in this folder: `HENRIK_API_KEY`, `RIOT_NAME`, `RIOT_TAG`, `RIOT_REGION`, `TWITCH_CLIENT_ID` and `TWITCH_CLIENT_SECRET`. Keep it on your home network and don't forward its port. It scans when asked; timed scans on the server aren't built yet.

## Licence

MIT, including clipsvalorant's copyright notice. See `LICENSE` and the `licenses` folder.

OtherPOV isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Clips belong to the streamers who made them, so ask before reposting one.
