# VSC — design

The standalone version of a church's in-house multitrack recorder (the "parent" below). The parent stays as it is; VSC takes its engine and replaces everything site-specific with settings a stranger can fill in.

## What carries over unchanged

| Module | What it does |
|---|---|
| `vsc/session.py` | One recording on disk: a mono 24-bit FLAC per channel, 15-minute segments cut at exact sample boundaries, a channel with no signal in a segment gets no file, `session.json` beside them. |
| `vsc/offload.py` | Copies a finished session to the archive, reads every file back past the OS cache and compares SHA-256, and only then removes the local audio. Writes `checksums.sha256` and `archive.json`. |
| `vsc/player.py` | Streams a session from the archive back out of the device, channel N on output N, with read-ahead, 48↔96 kHz conversion, loops and regions. |

Rules the engine already keeps, which VSC must not lose:
- **Never set the device.** Rate and channel count are read at every start. A rate change starts a new segment.
- **The archive must be a mounted volume**, never a plain folder that happens to sit at the mount point.
- **Nothing local is deleted until the archive's copy is verified.**
- **The audio callback must never raise.** An empty read-ahead (after a jump, or a slow read from the NAS) plays silence until the read catches up. In the parent, a slip here once killed the output stream on every jump during playback. If the stream stops by itself anyway, playback stops properly and says so.
- The recorder runs at low priority with a relaxed buffer (`latency="high"`), because the same Mac may be processing live audio.

## What the parent has that VSC replaces

| Parent | VSC |
|---|---|
| Channel names pushed every 2 minutes from a server that reads them from the console through Mixing Station | **Channel map** set by hand on the setup page (recorded channel → console channel → name), saved as presets. Mixing Station is an optional source of names later. |
| Fixed offset between console card ports and driver channels | Part of the channel map. |
| Planning Center plans pushed from a server that holds the church's PCO credentials (who played, song list, linking a recording to its plan) | **Planning Center connection in Settings**: VSC reads PCO directly with the church's own Personal Access Token (an existing one, or one made at api.planningcenteronline.com for VSC), read only, Services scope. Optional: without it, recordings are named by hand. The token is stored on the Mac only (the login keychain, never `config.json`), and Settings shows it as set/not set, never its value. |
| ProPresenter address hard-coded | Setting with a Test button. |
| Auto-stop when ProPresenter shows a presentation named "Walkout" | Setting: the presentation name (blank = stop at the window's end only). |
| Access allowed only from one subnet | Setting, defaulting to this Mac plus its own subnet. |
| LaunchAgent and `ctl.sh` driven over SSH from a maintainer machine | An installer that sets up the LaunchAgent; everything else is done from the page. |
| Archive share and password set up by hand | Setup page: the share's address; the user mounts it once in Finder to save the password in the keychain. |

## Setup page (first run)

1. Audio engine: list of input devices with their channel counts and current rate; pick one and how many channels to record.
2. Channel map table.
3. ProPresenter address and port, Test.
4. Planning Center (optional): Application ID + secret of a Personal Access Token, which service type(s) to follow, Test.
5. Archive.
6. Schedule: day, start, stop, optional stop-after time and stop presentation.

Settings live in one `config.json` beside the sessions.

## Platform

macOS first (the parent runs on macOS with SoundGrid). macOS gives silence to audio capture started outside the logged-in session, so the recorder must run as a LaunchAgent in the user's session, not as a daemon or over SSH. The Mac app (`vsc/macapp.py`, built by `tools/build_mac.sh` with PyInstaller from `VSC.spec`) is that session process: a Dock icon and a menu bar item (rumps) around the same service, which runs in a thread. Every way out (menu, Dock, Cmd-Q, log-out, SIGTERM) goes through one hook that stops the service so recordings close properly. The build is ad-hoc signed: a downloaded copy will be stopped by Gatekeeper until it is signed with an Apple Developer ID and notarized. `python -m vsc.service` still runs the service alone.

## Repo

LEFC Git `lefc/vsc` (primary, private), push-mirrored to GitHub `dspangsoundman/VSC`. Licence PolyForm Noncommercial 1.0.0.

## dLive reader (experimental)

`vsc/dlive.py` opens one short read-only session with a dLive MixRack (TCP 51321) and returns the virtual soundcheck patch (port → input) with the input names. The session is a short part of what the console maker's editor sends at connect, in the same order: hello, find "DR Box Identification" and read its name, find "Channel Mapper" and ask for its state, find "Input Channel Name Colour Manager" and ask for its state, goodbye. The request bytes are pinned in `tests/test_dlive.py`; change them only against a capture of the console's own apps.

Rules built into the module, because a MixRack that gets malformed messages can lock its network control until power cycled: one attempt per call and no retry; stop at the first unexpected answer and send nothing more; a failure after anything was sent writes `dlive-latch.json` and every later call refuses until it is cleared; the state requests are only sent to firmware in `KNOWN_FIRMWARE`; 30 s between attempts; every byte logged to `dlive-sessions/`. The service adds: the address must be a private IPv4 address, and no read while recording or playing. Not read yet: which inputs are stereo (the second slot of a pair keeps a stale name).

First live reads: 2026-12-09, dLive on V2.12, patch then patch + names, 7–8 ms each, no effect on the console's other clients.
