# VSC

Records every channel of your console's virtual soundcheck to disk during a service, names each track, marks where the songs and slides were, copies the recording to a NAS, and plays it back into the console for a virtual soundcheck.

Free for churches and other non-commercial use. Nobody may sell it or make money from it (see [License](#license)).

**Status: early (0.3.1).** The recording, offload and playback engine comes from a recorder that has run at one church since November 2026. The Mac app has been tested at that church: recording, playback, offload to a NAS and Planning Center. It has not yet run anywhere else, so expect rough edges and please report them.

![The sessions list, a service split into its songs, and playback](docs/sessions.png)

*Pick a session, pick a song, press play: the recording goes back into your console. (Demo data.)*

![Recording a service](docs/recording.png)

*While recording: who is scheduled, the sections so far from ProPresenter, and the time.*

![The setup page](docs/setup.png)

*Setup: audio device, channel map, ProPresenter, Planning Center, archive and schedule.*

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

**Download:** get `VSC-…-mac-apple-silicon.zip` from the [Releases](https://github.com/dspangsoundman/VSC/releases) page, unzip it and drag VSC to Applications. It runs on Macs with an Apple chip (M1 or later), macOS 12 or later. The first time, macOS blocks it; see "Open Anyway" below.

Or build it yourself (on the Mac, with Python 3.10 or later; this is the way for an Intel Mac):

    tools/build_mac.sh

The app is written to `dist/VSC.app`. Drag it to Applications.

If you downloaded the app instead of building it, macOS blocks it the first time ("Apple could not verify…"), because it is not yet signed with an Apple developer account. Press Done, open System Settings › Privacy & Security, scroll to the line about VSC, press **Open Anyway** and enter the Mac's password. That is needed once. To start it at login, add it in System Settings › General › Login Items.

## How setup works

1. **Audio engine.** Pick the audio device and how many channels to record. VSC reads the sample rate from the device and never changes it, so it can't disturb a system already running on it.
2. **Channel map.** For each recorded channel, the console channel that feeds it and its name ("VSC 1 = channel 24, Kick In"). Save maps as presets. On a dLive the map can be read from the console ([experimental](#reading-the-map-from-a-dlive-experimental)).
3. **ProPresenter.** Enter the ProPresenter computer's address and port, with Network API turned on in ProPresenter's settings. Press Test.
4. **Planning Center (optional).** Paste a Personal Access Token (Application ID and secret) from your Planning Center account, new or one you already have, and pick your service type. Each recording is then linked to that day's plan: the song list and who was on the team. VSC only reads from Planning Center.
5. **Where recordings are kept.** Press **Choose folder…** and pick a folder in Finder: on the Mac itself, on an external drive, or on a NAS share. Each finished recording is copied there and checked file by file before it is removed from where it was recorded. Leave it empty and recordings simply stay on the Mac.
6. **Schedule.** Record automatically at service times, or by hand from the page.

## While recording

- **Pause.** Press Pause for a stretch of dead time. The recording stays open and nothing is written until you press Resume; the gap is simply left out of the files, and song and slide times still line up.
- **Notes.** Type a note and press Enter at any moment. It is saved with the point in the recording where you typed it, and when you play the recording back the notes are listed: click one to jump there.
- **Quitting.** If you quit VSC while it is recording (menu bar, Dock or Cmd-Q) it asks first.

## Remote control (Bitfocus Companion)

VSC can take plain text commands over TCP, so a button box such as Bitfocus Companion can run it. Turn on **Accept remote control** in Setup (it is off by default; the port is 8772 unless you change it).

- **Ready-made page:** with remote control on, Setup offers **Download the Companion page**. In Companion 5 use Import / Export › Import, choose the file and import the page onto an empty page. Under **Import Connections Behavior** choose **[ Create new connection ]** (if you already have a Generic TCP/UDP connection, Companion offers to link to that one instead, which would send VSC's commands to the wrong device). It adds a Generic TCP/UDP connection named `vsc` pointed at your VSC, and buttons for Record, Pause, Resume, Stop and save (hold for one second, so a stray press cannot end a recording), three ready notes, Stop playback, and a display of VSC's status. The buttons light up: Record is bright red while recording, Pause is amber while paused, Stop playback is green while playing, and the status display follows the same colours.
- **Building your own, or an older Companion:** add a Generic TCP/UDP connection to the Mac's address and the control port, with "Save TCP Response" on and converted to a string. Each button sends one command ending in a line feed:

| Command | What it does |
|---|---|
| `record` or `record Sunday AM` | Start a recording, with an optional name |
| `stop` | Stop and save the recording |
| `pause`, `resume`, `pause_toggle` | Pause or carry on |
| `record_toggle` | Start if idle, stop and save if recording |
| `note Check the kick` | Add a note at this moment |
| `play_stop` | Stop playback |
| `status` | Ask for the status |

VSC answers every command with its status (`READY`, `RECORDING 0:12:03`, `PAUSED 0:12:03`, `PLAYING`, `SAVING`) or `ERR` and the reason, and sends the status again every second, so `$(vsc:tcp_response)` on a button always shows it. There is no password: anyone on your network who can reach the port can send commands, which is why it is off until you turn it on.

## Deleting a recording

Right-click a recording in the list and choose Delete; VSC asks before it deletes, and removes it from the Mac and from the folder where recordings are kept. A recording marked Keep cannot be deleted. To make sure nobody deletes anything by accident, turn off **Allow deleting recordings from the page** in Setup.

## Meters

The **Meters** page shows a live level meter for every input, with its recorded channel number, the console channel that feeds it and its name, without recording anything. Use it for line checks and to confirm patching. VSC listens to the device only while the page is open. A line on each meter marks the silence threshold (Setup › Audio engine): a channel that stays below it during a recording is treated as having no input and is not kept. If a dLive MixRack is set in Setup, the page also has **Pull live VSC patch from dLive** (experimental), which replaces the channel map with what the console has now.

The page is called **Meters and status**, and it is the one place for levels, also during a recording. The meters size themselves to fit the screen; turn off **Fit to screen** to set the size yourself with the slider (remembered on that device). Under the meters are the status cards: automatic recording, the archive and the recorder. Automatic recording is switched on and off in Setup, under Schedule.

## Calendar

The **Calendar** page sets up recordings ahead of time. A planned recording that is switched on starts and stops by itself at its times, with its name and Planning Center plan already attached.

- **From Planning Center:** every service and rehearsal time in your plans (five weeks ahead) appears on the calendar by itself. Click one to switch it on or change its times. **Record Planning Center times by default** switches them all on unless you turn one off. VSC starts a little early and runs a little past the end; set both in minutes at the top of the page.
- **By hand:** click a day, or **Plan a recording**, and give it a name, times and, if you like, a plan and tags.
- The weekly times from Setup › Schedule still work and show on the calendar as dashed entries. When both cover the same moment, the calendar entry is the one used. A recording you start by hand is never stopped by either.
- A planned recording cannot cross midnight.

A session with no sections (not split by ProPresenter, or ProPresenter never changed) shows its timeline across the full width of the page, with the transport and roster underneath.

## If the port is taken

VSC's page uses port 8770. If another program on the Mac already uses that port, the Mac app moves to the next free port by itself, tells you the new address, and remembers it. You can choose the port yourself at the bottom of Setup ("This page's address"); the change applies the next time VSC is opened. If VSC is already open, opening it again just shows its page.

## Reading the map from a dLive (experimental)

If your console is an Allen & Heath dLive, Setup has an optional panel that asks the MixRack directly for its virtual soundcheck patch and channel names and offers them as your channel map. Enter the MixRack's IP address, press **Read from the console**, check the result, then **Put these in the channel map** and **Save map**.

**This is experimental. Read this before using it.**

- It is not made, supported or approved by Allen & Heath. It talks to the MixRack the way the console's own remote apps do when they connect, and it only reads: nothing on the console is changed.
- It has been tried on one dLive, on firmware **V2.12**. On any other firmware it says goodbye without reading.
- A MixRack that receives messages it does not like can shut off its network control until it is power cycled. So: **never during a service or rehearsal**, and expect that you might have to power cycle the MixRack.
- It makes one attempt and never retries. If an attempt fails after talking to the console, the panel goes **on hold** until you have checked the console and cleared the hold.
- Every byte sent and received is saved under `dlive-sessions/` in VSC's folder. If something goes wrong, that file is what to send with a report.
- A stereo channel uses two inputs. Both get the channel's name, with L and R.

Typing or pasting the map by hand always works and needs none of this.

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md). You may use, copy and change VSC for any non-commercial purpose. Use by a church or other charitable organization is permitted. Selling it, or using it to make money, is not.

Copyright © 2026 Daniel Spangler.
