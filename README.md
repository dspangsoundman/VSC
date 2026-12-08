# VSC

Records every channel of your console's virtual soundcheck to disk during a service, names each track, marks where the songs and slides were, copies the recording to a NAS, and plays it back into the console for a virtual soundcheck.

Free for churches and other non-commercial use. Nobody may sell it or make money from it (see [License](#license)).

**Status: early.** The recording, offload and playback engine comes from a recorder that has run at one church since November 2026. The recorder service and the setup page are built and are being tested. Not yet packaged for installing.

## What you need

- A Mac on the same network as your console's audio, with the audio device your console's virtual soundcheck appears as (Waves SoundGrid, Dante Virtual Soundcard, an audio interface…).
- Somewhere to keep recordings: a NAS share (SMB) or a large disk. A one-hour service at 48 kHz is about 15 GB for 43 channels.
- Optional: a Planning Center Services account, to link each recording to its plan.
- Optional: ProPresenter 7.9 or later with its Network API turned on, to mark songs and slides in each recording and to stop recording at the end of the service.

## How setup will work

1. **Audio engine.** Pick the audio device and how many channels to record. VSC reads the sample rate from the device and never changes it, so it can't disturb a system already running on it.
2. **Channel map.** For each recorded channel, the console channel that feeds it and its name ("VSC 1 = channel 24, Kick In"). Save maps as presets.
3. **ProPresenter.** Enter the ProPresenter computer's address and port, with Network API turned on in ProPresenter's settings. Press Test.
4. **Planning Center (optional).** Paste a Personal Access Token (Application ID and secret) from your Planning Center account, new or one you already have, and pick your service type. Each recording is then linked to that day's plan: the song list and who was on the team. VSC only reads from Planning Center.
5. **Archive.** Choose the NAS share or disk. Each finished recording is copied there and checked file by file before it leaves the Mac.
6. **Schedule.** Record automatically at service times, or by hand from the page.

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md). You may use, copy and change VSC for any non-commercial purpose. Use by a church or other charitable organization is permitted. Selling it, or using it to make money, is not.

Copyright © 2026 Daniel Spangler.
