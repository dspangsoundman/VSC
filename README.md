# VSC

Records every channel of your console's virtual soundcheck to disk during a service, names each track, marks where the songs and slides were, copies the recording to a NAS, and plays it back into the console for a virtual soundcheck.

Free for churches and other non-commercial use. Nobody may sell it or make money from it (see [License](#license)).

**Status: early.** The recording, offload and playback engine comes from a recorder that has run at one church since November 2026. The recorder, the setup page and the Mac app are built and are being tested. There is no download yet: for now you build the app yourself (below).

## What you need

- A Mac on the same network as your console's audio, with the audio device your console's virtual soundcheck appears as (Waves SoundGrid, Dante Virtual Soundcard, an audio interface…).
- Somewhere to keep recordings: a NAS share (SMB) or a large disk. A one-hour service at 48 kHz is about 15 GB for 43 channels.
- Optional: a Planning Center Services account, to link each recording to its plan.
- Optional: ProPresenter 7.9 or later with its Network API turned on, to mark songs and slides in each recording and to stop recording at the end of the service.

## The Mac app

VSC is an ordinary Mac program. Open **VSC** and its page opens in your web browser; a **VSC** item appears in the menu bar and shows when it is recording or playing.

- **Open the page again:** click VSC in the Dock, or VSC › Open VSC in the menu bar. Other computers on your network can open the same page at this Mac's address.
- **Quit:** VSC › Quit VSC, or right-click the Dock icon. If a recording is running VSC stops it and closes its files first.
- The first time you record, macOS asks to let VSC use the microphone. Allow it: that is how macOS describes every audio input.
- VSC keeps the Mac awake while it is open.

To build it (on the Mac, with Python 3.10 or later):

    tools/build_mac.sh

The app is written to `dist/VSC.app`. Drag it to Applications.

If you were given a copy of the app instead of building it, macOS blocks it the first time ("Apple could not verify…"), because it is not yet signed with an Apple developer account. Press Done, open System Settings › Privacy & Security, scroll to the line about VSC, press **Open Anyway** and enter the Mac's password. That is needed once. To start it at login, add it in System Settings › General › Login Items.

## How setup works

1. **Audio engine.** Pick the audio device and how many channels to record. VSC reads the sample rate from the device and never changes it, so it can't disturb a system already running on it.
2. **Channel map.** For each recorded channel, the console channel that feeds it and its name ("VSC 1 = channel 24, Kick In"). Save maps as presets.
3. **ProPresenter.** Enter the ProPresenter computer's address and port, with Network API turned on in ProPresenter's settings. Press Test.
4. **Planning Center (optional).** Paste a Personal Access Token (Application ID and secret) from your Planning Center account, new or one you already have, and pick your service type. Each recording is then linked to that day's plan: the song list and who was on the team. VSC only reads from Planning Center.
5. **Archive.** Choose the NAS share or disk. Each finished recording is copied there and checked file by file before it leaves the Mac.
6. **Schedule.** Record automatically at service times, or by hand from the page.

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md). You may use, copy and change VSC for any non-commercial purpose. Use by a church or other charitable organization is permitted. Selling it, or using it to make money, is not.

Copyright © 2026 Daniel Spangler.
