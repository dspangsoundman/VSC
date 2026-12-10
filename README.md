# VSC

Records every channel of your console's virtual soundcheck to disk during a service, names each track, marks where the songs and slides were, copies the recording to a NAS, and plays it back into the console for a virtual soundcheck.

What it does:

- **Records** by hand, on a weekly schedule, or from a [calendar](#calendar) that fills itself from Planning Center.
- **Names and marks** every recording: channel names from your channel map, songs and slides from ProPresenter, the plan and team from Planning Center, and notes you type while it records.
- **Plays back** into the console: pick a session, pick a song, loop a section.
- **Finds the part you want to work on:** a [heatmap](#loops-and-the-heatmap) shows where one channel is really playing, a waveform window lets you loop from one hit to another, and loops you make there are saved with the recording.
- **Lets you fix the sections** afterwards: rename, split or join them.
- **Shows live meters** for every input, for line checks and patch checks, without recording.
- **Keeps recordings** on the Mac, an external drive or a NAS, and clears old ones when the space you allow is full.
- **Takes remote control** from Bitfocus Companion, with a ready-made button page.
- **Updates itself** from this page's releases when you press Update.

Free for churches and other non-commercial use. Nobody may sell it or make money from it (see [License](#license)).

**Status: early (0.5.1).** The recording, offload and playback engine comes from a recorder that has run at one church since November 2026. The Mac app has been tested at that church: recording, playback, offload to a NAS and Planning Center. It has not yet run anywhere else, so expect rough edges and please report them.

![The sessions list, a service split into its songs, and playback](docs/sessions.png)

*Pick a session, pick a song, press play: the recording goes back into your console. (Demo data.)*

![One channel's waveform with a saved loop](docs/waveform.png)

*Waveform of one channel: zoom in, drag a loop from hit to hit, and it is saved in green. Yellow marks where the channel is playing. (Demo data.)*

![Recording a service](docs/recording.png)

*While recording: who is scheduled, notes, the sections so far from ProPresenter, and the time.*

![Live meters for every input](docs/meters.png)

*Meters: every input with its name, recorded channel and console channel, sized to fit the screen.*

![The calendar of planned recordings](docs/calendar.png)

*Calendar: service and rehearsal times arrive from Planning Center; green ones will record by themselves.*

![The setup page](docs/setup.png)

*Setup: audio device, channel map, ProPresenter, Planning Center, where recordings are kept, schedule and remote control.*

## What you need

- A Mac on the same network as your console's audio, with the audio device your console's virtual soundcheck appears as (Waves SoundGrid, Dante Virtual Soundcard, an audio interface…).
- Somewhere to keep recordings: a NAS share (SMB) or a large disk. A one-hour service at 48 kHz is about 15 GB for 43 channels.
- Optional: a Planning Center Services account, to link each recording to its plan.
- Optional: ProPresenter 7.9 or later with its Network API turned on, to mark songs and slides in each recording and to stop recording at the end of the service.

## The Mac app

VSC is an ordinary Mac program. Open **VSC** and its page opens in your web browser; a **VSC** item appears in the menu bar and shows when it is recording or playing. The menu also shows which version you have.

- **Open the page again:** click VSC in the Dock, or VSC › Open VSC in the menu bar. Other computers on your network can open the same page at this Mac's address.
- **Quit:** VSC › Quit VSC, or right-click the Dock icon. If a recording is running VSC asks first, then stops it and closes its files.
- The first time you record, macOS asks to let VSC use the microphone. Allow it: that is how macOS describes every audio input.
- VSC keeps the Mac awake while it is open.

**Download:** get `VSC-…-mac-apple-silicon.zip` from the [Releases](https://github.com/dspangsoundman/VSC/releases) page, unzip it and drag VSC to Applications. It runs on Macs with an Apple chip (M1 or later), macOS 12 or later. The first time, macOS blocks it; see "Open Anyway" below.

Or build it yourself (on the Mac, with Python 3.10 or later; this is the way for an Intel Mac):

    tools/build_mac.sh

The app is written to `dist/VSC.app`. Drag it to Applications.

If you downloaded the app instead of building it, macOS blocks it the first time ("Apple could not verify…"), because it is not yet signed with an Apple developer account. Press Done, open System Settings › Privacy & Security, scroll to the line about VSC, press **Open Anyway** and enter the Mac's password. That is needed once. To start it at login, add it in System Settings › General › Login Items.

## Updating

VSC looks for a newer version once a day (it asks GitHub; switch that off in Setup › Updates if you prefer). When there is one, the menu bar item says **Update to …** and Setup › Updates shows what is new. Press **Update and reopen**: VSC downloads the new version, checks the download against the checksum GitHub publishes for it, replaces itself and opens again. It will not update while recording or playing.

- Only the app is replaced. Recordings, settings and the Planning Center sign-in live outside it and are kept.
- The version you had is kept in `~/VSC/update/VSC-previous.app` until the next update, in case you need to go back.
- After an update macOS may ask again to let VSC use the microphone or a network folder. Allow it: until VSC is signed by Apple, each version counts as a new program.
- On an Intel Mac, or a copy you built yourself and run from source, VSC tells you a new version is out and links to the download page.

## How setup works

1. **Audio engine.** Pick the audio device and how many channels to record. VSC reads the sample rate from the device and never changes it, so it can't disturb a system already running on it.
2. **Channel map.** For each recorded channel, the console channel that feeds it and its name ("VSC 1 = channel 24, Kick In"). Save maps as presets. On a dLive the map can be read from the console ([experimental](#reading-the-map-from-a-dlive-experimental)).
3. **ProPresenter.** Enter the ProPresenter computer's address and port, with Network API turned on in ProPresenter's settings. Press Test.
4. **Planning Center (optional).** Paste a Personal Access Token (Application ID and secret) from your Planning Center account, new or one you already have, and pick your service type. Each recording is then linked to that day's plan: the song list and who was on the team. VSC only reads from Planning Center.
5. **Where recordings are kept.** Press **Choose folder…** and pick a folder in Finder: on the Mac itself, on an external drive, or on a NAS share. Each finished recording is copied there and checked file by file before it is removed from where it was recorded. Leave it empty and recordings simply stay on the Mac. If that drive or share stops answering, the page says so above the list and still shows the recordings that are on the Mac; when macOS asks whether VSC may use the drive or network volume, choose Allow.
6. **Schedule.** Record automatically at the same times every week. For single dates, and for times taken from Planning Center, use the [Calendar](#calendar).
7. **Remote control and deleting (optional).** Turn on [remote control](#remote-control-bitfocus-companion) for Companion, and choose whether recordings may be [deleted](#deleting-a-recording) from the page.

Setup also has the silence threshold (a channel that stays below it is treated as having no input and is not kept) and the page's port.

## Playing a recording back

Pick a session on the left. A service that was split by ProPresenter shows its parts and sections: pick a song and press play, and the recording goes back out of the same device into your console. Right-click a section to play from there or loop it, **Songs only** skips the talking, and the star keeps a session from ever being cleared. A session with no sections (not split by ProPresenter, or ProPresenter never changed) shows one timeline across the full width of the page instead.

## Loops and the heatmap

To work on one instrument you usually want a short stretch where it is playing, going round and round.

- **Loop a section:** the loop button under the title loops the section you are in. Right-click a section for **Loop this section** or **Loop from the playhead to here**.
- **Loop any stretch:** under the timeline of the section you are in is a thin bar. Drag across it and that stretch loops. Drag either end of the loop to adjust it while it plays. Click the bar to stop looping.
- **Heatmap:** press **Heatmap** and pick a channel. The timeline is coloured by how strong that channel was: nothing at its own background level, blue to red up to its own loud. The bar under it marks the stretches where the channel is **playing**. Click one and it loops. So for the snare: pick Snare, click a marked stretch, press play.
- **Waveform:** with a heatmap channel picked, right-click a section and choose **Show waveform**. That channel's waveform opens across the whole window. Click to move the playhead, scroll to zoom in until each hit stands on its own, and drag across it to loop exactly that stretch; drag either end to adjust. The strip on top shows the whole section and moves the view. A loop made here is **saved with the recording**: it stays in the loop bar in green, on top of the yellow stretches, whenever that channel's heatmap is on, for next time and for anyone else who opens the recording. Click a green one to loop it again, drag its ends to change it, right-click it to remove it. Space plays and pauses, Esc closes.

A microphone that is not being played still hears the stage, so "playing" is judged per channel, not by one fixed level. VSC looks at how often each level occurs on that channel: the source itself, the bleed from the stage under it and the hiss of a quiet room each form a heap, and the line is put in the dip between the source and what lies under it. A quiet keyboard and a loud kick each get their own line; the hint under the bar says where it is. It gets more sure as you look at more of the recording on that channel.

The first time you pick a channel VSC reads its audio to work out the levels (a few seconds for a song when the recording is on a NAS) and keeps the result, so it is instant after that. The waveform does the same at finer detail. It does not read anything new while a recording is running.

## Fixing the sections afterwards

Sections come from ProPresenter and Planning Center, and sometimes they are wrong: two songs in one section, a section cut in the middle, or a recording made with no sections at all. Right-click a section (or press and hold on a touch screen):

- **Rename…** gives it a new name, and says whether it is a song, a talk or something else (Songs only plays the songs).
- **Split at the playhead** starts a new section where the playhead is. Put the playhead inside the section first.
- **Join with the section before** makes one section of two.
- **Back to the automatic sections** undoes all of it.

Only the list of sections changes; the audio is never touched. The changes are kept with the recording, also in the archive.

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

The **Meters** page shows a live level meter for every input, with its name, its recorded channel number and the console channel that feeds it. It is the one place for levels: use it for line checks and to confirm patching without recording anything, and during a recording to watch what is coming in. When no recording is running VSC listens to the device only while the page is open.

- **Size.** The meters size themselves so every channel fits on the screen. Turn off **Fit to screen** to set the size yourself with the slider; the choice is remembered on that device.
- **Filters.** Show only the channels in your channel map, or only the ones with signal.
- **Silence threshold.** A line on each meter marks it (Setup › Audio engine). A channel that stays below it during a recording is treated as having no input and is not kept.
- **Status.** Under the meters are the status cards: automatic recording, the archive and the recorder.
- **dLive.** If a dLive MixRack is set in Setup, the page also has **Pull live VSC patch from dLive** ([experimental](#reading-the-map-from-a-dlive-experimental)), which replaces the channel map with what the console has now.

## Calendar

The **Calendar** page sets up recordings ahead of time. A planned recording that is switched on starts and stops by itself at its times, with its name and Planning Center plan already attached.

- **From Planning Center:** every service and rehearsal time in your plans (five weeks ahead) appears on the calendar by itself. Click one to switch it on or change its times. **Record Planning Center times by default** switches them all on unless you turn one off. VSC starts a little early and runs a little past the end; set both in minutes at the top of the page.
- **By hand:** click a day, or **Plan a recording**, and give it a name, times and, if you like, a plan and tags.
- The weekly times from Setup › Schedule still work and show on the calendar as dashed entries. When both cover the same moment, the calendar entry is the one used. A recording you start by hand is never stopped by either.
- A planned recording cannot cross midnight.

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

## Looking at it without audio gear

`tools/demo_server.py` runs VSC with made-up data (a pretend device, moving meters, sample plans) so you can click through every page at `http://127.0.0.1:8799`; the screenshots above were made with it. The sessions and recording screens also have a built-in demo at `/?demo=1` and `/?demo=auto`.

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md). You may use, copy and change VSC for any non-commercial purpose. Use by a church or other charitable organization is permitted. Selling it, or using it to make money, is not.

Copyright © 2026 Daniel Spangler.
