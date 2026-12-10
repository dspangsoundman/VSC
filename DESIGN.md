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

`vsc/dlive.py` opens one short read-only session with a dLive MixRack (TCP 51321) and returns the virtual soundcheck patch (port → input) with the input names. The session is a short part of what the console maker's editor sends at connect, in the same order: hello, find "DR Box Identification" and read its name, read which input pairs are stereo from the same object, find "Channel Mapper" and ask for its state, find "Input Channel Name Colour Manager" and ask for its state, goodbye. The request bytes are pinned in `tests/test_dlive.py`; change them only against a capture of the console's own apps.

Rules built into the module, because a MixRack that gets malformed messages can lock its network control until power cycled: one attempt per call and no retry; stop at the first unexpected answer and send nothing more; a failure after anything was sent writes `dlive-latch.json` and every later call refuses until it is cleared; the state requests are only sent to firmware in `KNOWN_FIRMWARE`; 30 s between attempts; every byte logged to `dlive-sessions/`. The service adds: the address must be a private IPv4 address, and no read while recording or playing.

Stereo inputs: a stereo channel takes two inputs, n and n+1, and the console keeps an old name on n+1. "DR Box Identification" holds 65 flag bytes (its value `0x1003`); byte i (0–63) is 1 when inputs 2i+1 and 2i+2 are one stereo channel, and the last byte is not understood. The reader asks for it with one "send me this value" message (param 6: reply handle, the number to answer under, the value's number), which the console answers at once under the number asked for. Both rows of a pair are named from the first input, with " L" and " R". If the flags are not laid out like that, the names are left as read and a note says so. The maker's editor and Mixing Station both read this value right after connecting; the request is pinned against the editor's bytes. Added 2026-12-09 and read live the same day: every stereo pair on the console came back flagged, 10 ms for the whole session.

First live reads: 2026-12-09, dLive on V2.12, patch then patch + names, 7–8 ms each, no effect on the console's other clients.

## Where recordings are kept

Recording always goes to `sessions/` in VSC's own folder. The optional "kept" folder (`archive_path`) may be on the same Mac, an external drive or a NAS share; offload copies, verifies, then removes the recorded copy. Choosing the folder in Setup (typed, or `POST /api/pick_folder`, which opens Finder's chooser through `osascript` and only answers a browser on the same computer) writes a marker file `.vsc-archive` into it. `archive_ready()` refuses a folder without the marker unless it is a mount point (then it marks it), so a plain folder left where an unplugged drive used to be is never filled.

## Pause, notes, meters, delete (0.3.1)

- **Pause:** `POST /api/record {"action": "pause" | "resume"}`. The stream keeps running; the writer drops blocks captured between the two moments (by capture time), closes the open segment at the pause and starts a new one at the resume. `session.json` gets `pauses: [{"at": seconds into the audio, "from", "to"}]`. Slide and note times are seconds into the audio (clock time minus time paused), so they line up with the files, which have no gap.
- **Notes:** `POST /api/note {"text"}` appends to `notes.jsonl` in the session (`t` = seconds into the audio). Returned in the state while recording and in `/api/catalog/<id>`; offloaded with the session.
- **Meters:** `GET /api/meters` (page `/meters`). While idle, asking opens an input-only stream with the recording's settings and closes it 5 s after the last ask; a recording or playback closes it first. While recording, levels come from the recording's stream.
- **Delete:** `POST /api/delete {"session"}`, only when `allow_delete` is on, never a kept, recording or playing session; removes the session from the Mac and the kept folder.
- **Quit:** the Mac app answers `applicationShouldTerminate` and asks while a recording is running.
- **Remote control:** `control: {enabled, port}` (off by default). A line-based TCP port (`control_do`), same private-network allow-list as the page, status pushed every second. `GET /companion/vsc.companionconfig` builds a Companion 5 page export (`companion_page`, from `ui/companion_template.json`, a blank button taken from a 5.0.1 export) using the Generic TCP/UDP module 2.1.3 (`send` action, `id_send`/`id_end`; variable `tcp_response`).
- **Calendar (0.4.0):** `calendar: {items, pco, pco_default, lead_min, tail_min}` in config. `calendar_entries()` merges hand-made items with one entry per Planning Center plan time (`pco.Client.plan` now reads `/plan_times`; plans are read 35 days ahead); `auto_tick` asks `calendar_at(now)` before the weekly windows and starts the recording with the entry's label/plan. `GET/POST /api/calendar`, page `/calendar`. The version lives in `vsc/__init__.py` (`VSC.spec` must match; a test checks) and shows in the menu bar menu and `/api/state`.

## Heatmap and the loop lane

`vsc/levels.py`. One channel's level along a recording: a segment's file is reduced once to one peak per 0.1 s (whole dB, one byte each) and kept under `<sessions>/levels/<id>/segNNNN-chNN.u8`, outside the recording so offload and its checks never see it. `GET /api/levels/<id>?ch=&a=&b=&n=` returns n values for a stretch plus the hot stretches; it reads for at most about 6 s per request and answers `pending` so the page asks again, and it reads nothing new while a recording runs. Hot = within 15 dB of the channel's loudest peak in the whole recording (from each segment's `peaks_db`, no audio read); hot moments less than 2.5 s apart are one stretch, padded 0.3 s, and anything under 1.5 s is dropped. `GET /api/catalog/<id>` lists `channels` (those with audio). On the page the current section's scrubber is painted with the levels and a lane under it holds the hot stretches (click to loop) and takes a drag to loop any stretch; both use the existing regions playback. Levels are not worked out while recording yet: the first look at a channel reads its files.

**Playing or background (0.5.1).** The line is per channel, from every level of that channel worked out so far in the recording (`levels.signal_stats`): levels at or below -80 dBFS are left out; Otsu's method on the histogram gives a first line (something vs the quiet room); if the loud side is itself two heaps with a dip between them no higher than 0.6 of the smaller heap's peak (each heap at least 5 %), the line moves up to that dip (source vs stage bleed). One heap only: playing when within 25 dB of the channel's loudest moment. The answer carries `thr_db`, `floor_db`, `top_db`; the page colours from floor to top. On a real 64-channel service this gave kick -24, snare -26, lead vocal -28, keys -35, a guitar DI -43. Stretches are still joined across gaps under 2.5 s. The loop's ends are handles in the lane (`data-lh`); dragging one changes the loop without moving the playhead.

**Waveform window (0.5.1).** `levels.segment_wave` keeps the lowest and highest sample of every 10 ms as int16 pairs (`segNNNN-chNN.w16` beside the levels, about 170 KB per channel for seven minutes at any sample rate) and writes the 0.1 s levels from the same read when ten of its steps make one of theirs. `GET /api/wave/<id>?ch=&a=&b=&n=` gives n columns of lo/hi for a stretch, with the same budget and `pending` as the levels. The page asks for one column per pixel of the visible range (again 140 ms after a zoom or pan settles, drawing the old data stretched meanwhile) and once for the whole section for the strip on top; heights are scaled to the channel's loudest moment in the recording, so zooming never changes the scale. A loop made there is saved: `loops.json` beside the recording (every copy; offload carries it) holds `[{id, a, b, ch}]`, `POST /api/loops {session, action: add | move | remove, id, a, b, ch}` changes it and the catalog view carries `loops`. The loop bar draws those of the heatmap's channel as green buttons above the yellow stretches (none while the heatmap is off); the one that is looping (`S.wid`, while the loop still equals `S.wloop`) gets the outline and handles, and moving an end saves the move.

## Changed sections

`sections.json` beside the recording (every copy: this computer and the archive; offload carries it) holds the whole list `[{t, title, kind}]` once someone changes it, and `build_parts(custom=)` uses it in place of the slide log or timeline; lyric lines fall into whichever section holds their time, and parts (services) are cut as before. `POST /api/sections {session, action: split | join | rename | reset, t, title, kind}` returns the new catalog view. Reset deletes the file.

## The archive never holds the page up

`archive_watch` looks at the archive folder every 5 s from its own thread (is it there, can it be listed), giving up after 4 s. `archive_dir()` is what the recordings list and `catalog_dirs` use: the folder when the last look worked, else None, so a share that hangs (dropped, or macOS waiting on its permission question after an update changed the app's signature) costs the list nothing; `archive_ready()` raises "not answering" instead of waiting. `/api/state` has `archive: {set, ok, answering}`; the page says so above the list and reloads it when that changes.

## Updates

`vsc/update.py`. `GET /api/update` (state), `POST /api/update {action: check | install | auto}`. The check reads the project's GitHub releases (drafts and pre-releases skipped), once 20 s after start and then daily unless `update_check` is off. Install: the Mac zip is downloaded to `~/VSC/update/`, its size and the sha256 GitHub publishes are checked (no checksum, no install), `ditto` unpacks it, the bundle id and version are checked, then the running bundle is moved to `~/VSC/update/VSC-previous.app` and the new one moved into its place (put back if that fails). A detached shell waits for the process to end and opens the app again, carrying `VSC_HOME`; the menu bar loop sees `upd["quit"]` and quits. Refused while recording or playing, and checked again right before the swap. Only the frozen Mac app on Apple silicon installs in place; anything else gets the link. Unsigned builds change signature every version, so macOS asks for the microphone and network-folder permissions again after each update.

