# Listening Room

![Now playing in the Midnight library room](docs/screenshots/01-now-playing.png)

**A quiet room for the radio and sounds you keep on.** Pick a room, press
Enter, and settle in. Nothing plays until you say so.

Listening Room is a small GTK4 / libadwaita app for Linux desktops. It
gathers internet radio, your music library and long ambient sounds into
nine rooms, each with its own art, a slow muted scene loop and a sound bed.
It keeps one session behind the window, so the mini player, a Waybar module,
media keys (MPRIS) and the command line all agree.

<p align="center"><img src="docs/rooms/preview.webp" alt="A short loop of the Midnight library scene" width="480"></p>

## A short tour

**The doorway.** The first time you open the app it proposes one room for the hour and the season ("Late at
night in winter: a quiet library keeps its lamps low."), with Enter and Skip. Nothing plays until you choose,
and it does not come back by itself; **Find me a room** in Rooms asks again whenever you like.

**Rooms.** Choose a room by mood. One click previews it at once and silently;
double-click or Enter, or Enter room in the preview, is the only thing that starts sound.

![Rooms, with the hero card for your last room](docs/screenshots/02-rooms.png)

![Previewing a room before entering](docs/screenshots/03-room-preview.png)

**Listen.** Search first. Radio, library albums, pasted links, live channels and
YouTube results sit on shelves and scopes; selecting one is inert, Tune in is the
action. New station opens on a few starts with artwork, no typing needed: what
you have been playing, your playlists, AudioMuse's mixes, a genre or an artist
(the last two play Jellyfin's Instant Mix). Pick one and a mood; Create station
starts it. Search, a stream link and the built-in radio are one press away. A
station from a song, an album or a playlist keeps going after its own tracks
with related music (AudioMuse's similar tracks, else Jellyfin's Instant Mix).
Library pages offer Start a station, which plays without saving; Save as station
keeps it. Your stations lists Rename and Delete beside each station.

![Listen, with shelves](docs/screenshots/04-listen.png)

![A station's detail page](docs/screenshots/05-station-detail.png)

**Now.** The room's scene, what is playing, the room volume and a timer. The
Mix sheet blends music, the room's sound bed and an optional layer. Change… on
Music or Ambience opens Listen to choose a source; for Ambience every result's
action is Play as ambience (offline sounds, radio, live channels, YouTube, the
library), and choosing one returns you to the Mix with an "Ambience: name"
toast and an Undo. With no ambience the row says "No ambience" with a Choose
ambience button, and the level and Mute controls stay hidden until one plays.
Try again appears in a row's menu only when that layer failed. Starting anything
(entering a room, Tune in, Play as ambience, the mini player) opens Now at once
with "Connecting to X…" and a spinner; if it fails, a plain-words card offers
Try again or Back and the previous state is kept.

**Watch.** Watch on a YouTube result plays the video with sound right in the
window: Now shows it above the room's title, with Play/Pause, a seek bar, Volume,
Stop and **Pop out**. Pop out (or Ctrl+Shift+P) moves the same playback into a
window of its own without restarting it; **Bring back**, the same key, or closing
that window puts it back in the main window, still playing. The choice is
remembered for the next video (Preferences > Scene and motion > Video placement).
The room pauses while you watch and offers Resume afterwards. Without the window
running (`listening-roomctl video URL` alone), the video opens in a separate
player window.

A room's **vista** shows in the window the same way: a local vista is Now's own
scene, and a vista from a pasted link plays above the room's title. Its controls
(Play/Pause, Seek, Stop and **Pop out**) sit on Now; Pop out (Ctrl+Shift+P when no
video plays) moves it into a "Vista · ‹name›" window, placed by the scene placement
(Workspace 9, Here, On top, Small). It shares Watch's remembered placement
(Preferences > Scene and motion > Video placement).

While music plays on Now, **Living light** lets the room's lamps, neon, candles
and firelight swell with the music's loudness and catch its onsets. It reads the
music player's own level, so the room's sound bed and the presenter never drive
it, and it brightens only the painted light zones. The switch is in Preferences
> Scene and motion (on by default); reduced motion turns it off. Changing rooms
cross-dissolves the scene and crosses the music over instead of cutting. Neither
animation runs under reduced motion.

![The Mix sheet](docs/screenshots/06-mix.png)

**The hour and the season.** A room keeps the time outside. Night deepens it,
the blue hour cools it, golden hour warms it, and by day it is left as painted.
The season falls where the painting shows open air, past its window frames,
railings and branches: snow in winter, falling leaves in autumn, petals in
spring, fireflies on summer nights. It falls in depth (far flakes small and
slow, near ones large and blurred), drifts with one gusting wind, and takes the
painting's own light, bright by a lamp and dim in shadow. A WorldWindow scene
uses its release's sky, envelope and depth maps beside its still; without a sky map it
uses an authored fallback or has no weather. A window that already shows rain gets none. The sun
is worked out on your computer from the clock and the time zone's reference
place, so nothing asks where you are or looks anything up; Rooms says it in
words ("Evening in Helsinki · sunset 15:19 · winter"). Reduced motion keeps
the light and stills the weather; Preferences → Scene and motion → Follow the
hour and season turns it off.

**Described for a screen reader.** Every room has a scene description, a written
account of what is on screen, which a screen reader such as Orca reads when it reaches the
scene on Now; entering another room replaces it at once. A scene imported from
a WorldWindow release uses the release's own text (see below), and a scene
without one is announced by its room's name, so a screen reader at least says
which scene it is. `listening-roomctl inspect` shows the same text under
`accessibility`.

**Captions.** While the presenter speaks, its words show on Now above the
controls, so they stay when the controls fade. Preferences → Scene and motion →
Captions is the switch: until you flip it, captions are on while the system's
screen reader (GNOME's "Screen Reader" setting) is on, off otherwise, and they
follow it live. Your own choice, on or off, wins from then on. A caption
belongs to the room it was spoken in and goes with it.

**A score for every room.** Each room has its own original music, composed by
code from a seed: its key, mode, tempo and instruments (felt piano in the
Midnight library, temple bells and chant in Long chant, kantele-like plucks at
the Finnish lakeside). It is made on your computer the first time you ask for
it, a few seconds, and kept in `~/.cache/listening-hub/scores/`. With no
ambience playing, the Mix offers **Room score**; Listen lists every room's score
with the offline sounds; and when a station cannot be reached, the card offers
**Play the room's score**, so a room still sounds like itself offline.

**Night ambience.** All six offline sounds come with separate speaker and
headphone mixes. Forest wind combines rustling leaves with a quiet brook.
The train has paired wheel sounds and the café has distant conversation.
The [Night masters](src/night/README.md) play entirely offline.

**Local ambience.** To try another version of a sound, put its WAV in
`~/.local/share/listening-hub/atmospheres/` (or `$XDG_DATA_HOME/listening-hub/atmospheres/`).
Use a 40-second stereo PCM loop, 16 or 24 bit at 24–48 kHz. The filenames are
`rain-glass.wav`, `fireplace.wav`, `distant-thunder.wav`, `forest-wind.wav`,
`train-carriage.wav` and `cafe-murmur.wav`. Each replaces just that sound the
next time it starts. Both presentations use the same local file unless you
put a separate copy in the `headphones/` subfolder. Move a file out to restore
the built-in version. Missing, truncated and unsupported files fall back
automatically. [Review tools](docs/runbooks/audio-review.md) can check levels
and loop joins before you listen.

**Arrival.** Entering a room rings a soft **arrival chime**, and when the sleep timer ends a **closing bell** rings
out and fades for a long time. Both are made on your computer in the room's key, quieter than the room's music
and never louder than the room volume allows; they are silent at volume 0 or with the music muted, and they ring
nothing for the room already on Now, a preview, a cancelled timer or Stop. `listening-roomctl chime arrival --out
FILE.wav` writes one to a file.

**Spatial sound.** The sound beds and room scores are stereo. Turn on **Headphones** (Preferences > Sound and
output) and the events of a bed (droplets, crackles, clacks, cups and talkers) sit left and right with a level and
a tiny time difference between the ears, and the whole scene drifts slowly, a whole number of times per loop;
the scores spread their voices wider. With it off, the default and what an unknown output gets, the image stays
almost mono (small level differences, no time cue), so loudspeakers in a room do not smear it; the speaker
scores are exactly the scores of version 2.9, while the beds are now stereo files in both presentations. Either way the mono fold-down (a phone speaker, a
mono bluetooth link) loses neither level nor events and has no comb filtering. Each presentation has its own
file (scores are cached once per presentation), the switch takes effect on a running bed or score within a few
seconds without stopping it, and nothing else about the session changes.

**Preferences.** Connections, sound and output, scene and motion (including Living light and the Arrival chimes switch, on by default), phone and desktop, and recordings, in the same window.

![Preferences](docs/screenshots/07-preferences.png)

**Glance.** A mini player for a corner of the screen, and a popover for Waybar.

<p>
<img src="docs/screenshots/08-mini-player.png" alt="The mini player" height="180">
<img src="docs/screenshots/09-waybar-popover.png" alt="The Waybar popover" height="180">
</p>

The window adapts down to narrow widths:

<img src="docs/screenshots/10-narrow.png" alt="A narrow layout" width="320">

## The nine rooms

| | | |
|---|---|---|
| ![Midnight library](docs/rooms/midnight-library.jpg)<br>Midnight library | ![Night drive](docs/rooms/night-drive.jpg)<br>Night drive | ![Northern quiet](docs/rooms/northern-quiet.jpg)<br>Northern quiet |
| ![Velvet circuit](docs/rooms/velvet-circuit.jpg)<br>Velvet circuit | ![After hours](docs/rooms/after-hours.jpg)<br>After hours | ![Atomic lounge](docs/rooms/atomic-lounge.jpg)<br>Atomic lounge |
| ![Finnish discoveries](docs/rooms/finnish-discoveries.jpg)<br>Finnish discoveries | ![Wizarding Valley](docs/rooms/wizard-valley.jpg)<br>Wizarding Valley | ![Long chant](src/bundled_scenes/long-chant-ritual/poster.png)<br>Long chant |

**Long chant.** A ritual circle of scholars under a stormy sky, with arcs of
light between the towers and glowing sigils in the dark. Radio Rivendell leans
to its dramatic side.

### Seasonal rooms

Some rooms come with the season and are offered only then (by your own local date); anything you save from one
stays yours all year.

| | |
|---|---|
| ![Advent window](docs/rooms/advent-window.jpg)<br>Advent window · first Sunday of Advent to 6 January | ![Jouluaatto](docs/rooms/jouluaatto.jpg)<br>Jouluaatto · Advent to 6 January, first 23-26 December |
| ![Blue hour](docs/rooms/blue-hour-snow.jpg)<br>Blue hour · 1 December to the end of February | |

**Advent window.** A window seat by the stove on an Advent evening, with snow
in the garden beyond the panes. The candles on the sill count the weeks of
Advent. SomaFM Christmas Lounge keeps the carols soft.

**Jouluaatto.** Christmas Eve from a Finnish farmhouse window: a himmeli, a
candle arch, the sauna lit by the frozen lake. Yle Klassinen, then Yle Radio
Suomi on the Christmas days.

**Blue hour.** A snowed-in village lane in the short northern afternoon, ice
lanterns in the banks. Orchestral carols until Epiphany, then slow winter
classical from Yle Klassinen.

The room art and scene inputs are **AI-generated** and released under
[CC0-1.0](LICENSES/CC0-1.0.txt) (see `src/artwork/LICENSE`); the prompts are in `src/artwork/`.

## Pixel scenes

![Talvisatama at blue hour, with a red waiting room and golden reflections on the harbour](src/pixel_scenes/talvisatama/plate.png)

**Talvisatama** looks out over a snowy harbour. A red beacon pulses at
the end of the pier, and its reflection flickers on the water.

![Kipinäkoski at dusk, with a waterfall and campfire beside a forest pool](src/pixel_scenes/kipinakoski/plate.png)

**Kipinäkoski** brings the view down to a forest pool. Water tumbles
over a mossy cliff while sparks lift from the fire. Watch the light
change on the copper kettle as the flames rise.

Choose either painting in **Mix → Scene → Change…**. If the scene is
closed, use **Open scene**. The music keeps playing. **Save as my room…**
remembers the combination. Reduced motion keeps the painting still.

Open **Scene editor…** from the app menu to [edit either painting](docs/runbooks/pixel-scenes.md#edit-a-scene-in-listening-room)
or start from an opaque PNG or JPEG. Drag a bend in the waterfall or change the
beacon's pulse and watch the result as you work. **Save copy…** adds a new
choice to **Mix → Scene**. The original and the playing room stay as they are.

Choose **Author…** to [draw motion and light directly on a painting](docs/runbooks/scene-authoring.md).
Try the Yösulku canal lock, compare the first and reviewed scores and
inspect the travelling lights. Insert new tracks into an existing scene
or start a separate drawing. Save the whole run to replay it offline.

In the editor choose **World** to [compare two histories](docs/runbooks/pixel-scenes.md#compare-histories).
Jump to **02:18** in Talvisatama and switch between **Ferry runs** and
**Cancelled**. At **11:30** in Kipinäkoski, see what one extra log did
to the fire and the light on the kettle. Each 16-minute history plays
over the original 24-second motion. The player follows the default history.
The editor lets you try another branch, daylight, season or weather privately.

Try [shore ice and a cold hearth](docs/runbooks/registered-artwork.md)
on separate copies of the paintings. The [shared clock](docs/runbooks/scene-room.md)
lets two offline viewers compare the same branch and instant using a
checkpoint from a local operator. Both tools are opt-in.

Choose **Explain** and click the wake to see which event put it there.
In **History**, fork the schedule and take the crossing out of just that
branch. [Start a review](docs/runbooks/pixel-reviews.md) first to keep the
proposal, scrub through your edits and compare the results pixel by pixel.
Reviews stay on this device, separate from the painting.

[Nine studies](experiments/lr_t07/README.md) compares one-shot authoring,
layout rules and fitting from simulated motion. Rebuild the three new
paintings, play all nine versions offline or inspect the automated repairs.
These studies open as scene folders in the editor.

[The critic trial](experiments/lr_t08/README.md) compares a small trained
motion critic with rules, a blind Jev-style ballot and graph refinement.
Try three more paintings, compare repairs and inspect a timing break in
the bubbles above an underwater station. The trial runs outside playback.

The desktop draws the moving pixels from an indexed painting and a
[scene file](src/pixel_scenes/talvisatama/scene.json). You can also
[work from the command line](docs/runbooks/pixel-scenes.md#look-at-talvisatama) or
[read how the engine works](docs/plans/listening-room-pixel-scenes.md).

## Bring in a scene

If you keep a promoted WorldWindow loop on this machine, you can make it a
room's scene. Import checks the recorded review decision and master digest
first, then keeps a playable copy, a poster and a still under your own data
folder. Nothing is uploaded or fetched.

```sh
listening-roomctl scene-import ~/worldwindow/releases/winter-lake.yaml \
  --master /media/worldwindow/winter-lake.mkv

# Use it as an existing room's view, ahead of that room's built-in scene:
listening-roomctl scene-import RELEASE --master MASTER --room midnight-library

# Or add a local room after the nine built-in rooms, with an existing source:
listening-roomctl scene-import RELEASE --master MASTER \
  --new-room "Winter lake" --source somafm-drone-zone
```

A release may carry one optional line `description: "What the scene shows"`
(plain text, kept up to 600 characters). It is the scene's description for a
screen reader; a release without one, or with a blank or non-text one, imports
as before and is announced by its room's name. The description never decides
whether an import is accepted.

Without `--room` or `--new-room` the scene is offered in Views. `scene-list`
shows imported scenes, their provenance and whether their files still verify;
`scene-remove SCENE` removes a scene and any room it added. The detailed steps
and the exact checks are in
[docs/runbooks/listening-room-scenes.md](docs/runbooks/listening-room-scenes.md).

## Quick start

You need Nix with flakes, on x86_64 Linux. Try it without installing:

```sh
nix run github:bayleafwalker/listening-room            # the Listening Room window
nix run github:bayleafwalker/listening-room -- --mini  # the mini player
nix run github:bayleafwalker/listening-room#listening-hub -- doctor   # the command-line tools
```

The first build renders the scene loops and runs the test suites, so it takes a
few minutes; later runs are cached. The package also provides `listening-hub`
(the command-line menu and controls), `listening-session` (the session service),
`listening-roomctl` and `listening-session-client`. `nix run` starts the app
directly; for the Waybar module and media keys the session service should run
as a user service (below).

### NixOS or Home Manager

Add the flake as an input and use its overlay:

```nix
{
  inputs.listening-room.url = "github:bayleafwalker/listening-room";
  inputs.listening-room.inputs.nixpkgs.follows = "nixpkgs";
  # ...
  nixpkgs.overlays = [ inputs.listening-room.overlays.default ];
}
```

Then, in a Home Manager module:

```nix
let
  hub = pkgs.listening-hub.override {
    # Optional: prefill your Jellyfin server in the packaged Feishin launcher.
    # jellyfinUrl = "https://jellyfin.example.org";
    # jellyfinName = "My music";
  };
in {
  home.packages = [ hub ];
  systemd.user.services.listening-session = {
    Unit = {
      Description = "Listening Room session";
      PartOf = [ "graphical-session.target" ];
      After = [ "graphical-session.target" ];
    };
    Service = { ExecStart = "${hub}/bin/listening-session"; Restart = "on-failure"; UMask = "0077"; };
    Install.WantedBy = [ "graphical-session.target" ];
  };
  # Waybar custom module:
  programs.waybar.settings.mainBar."custom/listening" = {
    # One long-running process: it prints a line whenever the room changes.
    exec = "${hub}/bin/listening-roomctl status --follow";
    return-type = "json";
    on-click = "${hub}/bin/listening-roomctl popover";
    on-click-right = "${hub}/bin/listening-room";
    on-scroll-up = "${hub}/bin/listening-roomctl volume +5";
    on-scroll-down = "${hub}/bin/listening-roomctl volume -5";
    escape = false;
  };
}
```

The package uses the application ids `app.kotona.ListeningRoom` and
`app.kotona.ListeningPopover` (a window rule can match on them).

## MCP service on your network

`listening-mcp` lets Claude Code and Claude Desktop read your library, compose
stations and rooms, and play on your desktop session. It runs beside Jellyfin
on a server (`nix build .#listening-mcp`, or the OCI image
`nix build .#listening-mcp-image`) and is reachable only from your LAN and VPN:

```sh
listening-mcp serve --listen 0.0.0.0:8080 --state /var/lib/listening-mcp/state \
  --allow 192.168.1.0/24 --allow 10.8.0.0/24 --trusted-proxy 10.0.0.0/8
# Jellyfin: JELLYFIN_URL, JELLYFIN_TOKEN (an API key) and JELLYFIN_USER_ID in the environment
# Optional AudioMuse-AI for station continuation: AUDIOMUSE_URL (and AUDIOMUSE_TOKEN for a proxy's bearer)
```

Without `--allow` only loopback is served. Behind a reverse proxy, name it with
`--trusted-proxy` so the client address comes from `X-Forwarded-For`. A request
carrying a Cloudflare header is always refused. The service speaks MCP over
plain HTTP on `POST /mcp`; put TLS in front of it.

**Three kinds of token.** Each is printed once by `token add` (as JSON) and kept on
the server only as a SHA-256 hash. `token revoke NAME` takes effect on the next
request, and adding a name again replaces its token.

- A *client token*, one per client, carries grants: `read` (list stations and
  rooms, search the library, session status, and the play history and taste of
  a desktop the token names), `compose` (create stations and rooms; plays
  nothing), `perform` (play and transport, only on the targets the token names)
  and `configure` (rename or delete stations; correct a play's mark or the
  taste on a desktop the token names).
- A *desktop token* names one desktop session and only opens its desktop link
  (hands a station over for Continue on phone, and reads, skips and stops that
  one handoff). The app gets one by pairing (below), with no file to write.
- A *listener token* only plays station streams; see below.

```sh
listening-mcp token add claude-code --state DIR --grants read,compose,perform --target desktop:workstation
listening-mcp token add workstation --state DIR --desktop workstation
listening-mcp token list --state DIR
```

Keep each token in a file of mode 0600 on the client; the bridge and the link
refuse a file that others can read, and refuse plain `http://` to anything but
loopback.

**Claude Code** connects over HTTP with the token in a header:

```sh
claude mcp add --transport http listening-room https://listening.example.lan/mcp \
  --header "Authorization: Bearer $(cat ~/.config/listening-room/claude-code.token)"
```

(It can also use the bridge below, which keeps the token in its 0600 file.)

**Claude Desktop** starts local stdio servers, so it uses the bridge, which
relays each JSON-RPC line to the service with the token:

```json
{"mcpServers": {"listening-room": {"command": "listening-mcp", "args": [
  "bridge", "--service", "https://listening.example.lan",
  "--token-file", "/home/me/.config/listening-room/claude-desktop.token"]}}}
```

**Pair a desktop.** In the app, open *Preferences > Phone and desktop > Play on
your phone*, enter the service's address (`https://listening.example.lan`) and
press *Pair*. The app shows a code. On the service, list what waits and approve
that code:

```sh
listening-mcp pair list --state DIR
listening-mcp pair approve ABCD-2345 --state DIR      # add --session NAME to choose the session's name
```

Within a few seconds Preferences says the desktop is paired, and *Continue on
phone*, Play here links and the desktop link work. Asking for a pairing grants
nothing: only `pair approve`, run by whoever can write the state directory,
does, and no request over the network can. The desktop then fetches its
desktop token once and keeps it in a 0600 file next to `desktop-link.json`,
which pairing writes for you. A code works for ten minutes, and at most 16 wait
at once. By default the desktop gets a session of its own, named after the
computer; give `--session NAME` when your clients already target
`desktop:NAME`. *Unpair* in Preferences revokes the token (`DELETE
/desktop/pair`) and removes it from the desktop; `token revoke` on the service
does the first half. Until a desktop is paired, *Continue on phone* offers *Set
up phone*, which opens that page.

**The desktop link** lets `play` and `transport` reach your session. It is an
outbound WebSocket from your desktop to the service, so nothing new listens on
your machine; it answers only play, transport, status and the four history
requests below, and sends a short status (room and layer states), never a
YouTube or Twitch locator, a setting or a credential. Pairing sets it up. To
set it up by hand instead, put the desktop token in a 0600 file and the service in
`~/.config/listening-room/desktop-link.json`:

```json
{"service": "https://listening.example.lan", "token_file": "~/.config/listening-room/desktop-link.token"}
```

Then run `listening-desktop-link` as a user unit (started before the desktop
is paired, it waits for the pairing and follows it); the package ships
`share/systemd/user/listening-desktop-link.service`, or in Home Manager:

```nix
systemd.user.services.listening-desktop-link = {
  Unit = { Description = "Listening Room desktop link"; PartOf = [ "graphical-session.target" ]; };
  Service = { ExecStart = "${hub}/bin/listening-desktop-link"; Restart = "on-failure"; UMask = "0077"; };
  Install.WantedBy = [ "graphical-session.target" ];
};
```

**Station streams.** The service can run a saved station by itself and publish
it as live MP3, so a phone on your LAN or VPN plays it in any player app:

- `https://listening.example.lan/stream/<station id>/full.mp3` is the music
  with the presenter between tracks;
- `https://listening.example.lan/stream/<station id>/music.mp3` is music only:
  the presenter's slots carry a quiet ambience bed, so both are the same
  programme on one clock (the same programme, not sample-aligned on two devices).

A client with `perform` and the target `station:<station id>` starts it with
`play` and ends it with `transport stop`; `session_status` shows what its
listeners hear. Only library sources reach a stream: YouTube, Twitch and radio
sources are skipped and named with the reason. A station nobody listens to
stops after `--idle-stop` seconds (default 900).

A listener needs a *listener token*, the third kind. It plays station streams
and nothing else:

```sh
listening-mcp token add phone --state DIR --listener                  # every station
listening-mcp token add car --state DIR --listener --station svc-station-0123456789abcdef
```

A player sends it as `Authorization: Bearer TOKEN`, or, because most phone
players only take a URL, as `…/full.mp3?token=TOKEN`. The service never logs a
query string; revoking the token ends its open streams within seconds. The
presenter speaks in a stream when the station enables it (`presenter` in
`create_station`) and the service has `PRESENTER_LLM_URL` and
`PRESENTER_VOICE_URL` (the same two OpenAI-compatible requests as on the
desktop); otherwise both variants are music.

**Continue on phone.** Whenever something plays, Now has a *Continue on phone*
button. Library music goes to the service: a station with its generation, the
playing track and its position, or, for music started from Listen without a
station, a generated station of what plays (the album, playlist or track; nothing
is saved on the desktop). The phone opens a page: the room's name and its
still, the station, the track, how many listen, a play button, and the choice
between the presenter and music only. The stream starts there at the place the
room had reached. Several phones may open the same link; they hear one
programme.

The link reaches the phone by KDE Connect or by QR code. When a phone paired
with KDE Connect is reachable, the app shares the link to it and says so (with
several, you pick one); otherwise, or when the share fails, the dialog says why
and shows the link as text and as a QR code to scan. KDE Connect is only asked
which phones are reachable and to share the link. Public radio goes by its own
public address instead, shared the same way (no service, no token); YouTube,
Twitch and private streams stay on this machine, and the dialog says why before
anything is attempted. An older service without the page answers the stream
link, for Full or Music only, as before.

The page is `BASE/stream/handoff-<session>/?token=…`, with `state.json` and
the room's still beside it. They take the same listener token as the streams
and nothing else, and that token can read them and change nothing: Next and
Stop stay on the desktop. The desktop sends the room's name with the handoff
and a still picture of its scene after it (`PUT /desktop/handoff/still`, JPEG
or PNG, at most 1 MiB), nothing else of the room, and both are gone when the
handoff ends.

A handoff is a move: the desktop's music pauses, while the room, its scene and
its ambience stay. *Also keep playing here* in the dialog keeps it playing too.
While the phone stream is on air, Now says *Playing on phone* with the station,
the track and how many listen, and offers *Next* and *Stop* (they act for
everyone listening) and *Bring back here*, which ends the phone stream and plays
its track here from where the phone was. When the stream ends, or the service
cannot be reached, Now says so in words. A station that played its last track on
the desktop says it ended, and *Continue on phone* still offers it: a generated
station resumes after its last track, a collection station from its start.

On the service a station continues instead of going silent when its listed tracks
run out, if its generation is *Keep adding similar tracks (AudioMuse)* (and
always for library music handed over without a station): first AudioMuse-AI's
similar tracks of a track that aired, each confirmed in the Jellyfin library as
audio before it airs, then Jellyfin's Instant Mix when AudioMuse is not set,
fails or finds nothing new. No track repeats within 40 aired tracks. When nothing
new is found the station ends and its reason says so; a collection station set
to stop ends after its last track and says it played its last track. Set
`AUDIOMUSE_URL` (and `AUDIOMUSE_TOKEN` when a proxy in front of AudioMuse wants
`Authorization: Bearer`) in the service's environment; without it the
continuation uses Instant Mix only.

The link carries a listener token for that one station
(`handoff-<session>` in `token list`); a new handoff replaces it, and it dies
when nobody has listened for `--idle-stop` seconds. The desktop token reads and
controls only its own handoff: `POST`, `GET` and `DELETE /desktop/handoff` and
`POST /desktop/handoff/next`. It needs the `desktop-link.json` above, and the
service started with `--public-url https://listening.example.lan` so the link
names the address your phone can reach.

A desktop that is off, or whose link is down, shows as unavailable. Stations
and rooms composed by a client come with a Play here link
(`listening-room://play?station=…`): opening it on the desktop asks first, and
plays only when you choose Play. Each station source reports `may_leave`: only
library sources may later reach a stream others hear; YouTube and Twitch stay on
your machine.

### Play history and taste

Every item that starts playing is kept as a play with one of three marks:

- **You chose** (`chosen`): you named the item, such as a library item, a
  stream or a track queued with Play next.
- **Station** (`station`): a station or a room picked it in a run you started.
- **Someone else** (`someone_else`): an MCP client started it over the desktop
  link, or it follows such a play in the same run. It carries the client
  token's name.

History on Listen lists the plays and lets you correct a mark. Your taste is
taken from chosen plays only: the artists you chose, each with Not my taste and
Restore, and the **From what I chose** list on Listen. A station's picks and
someone else's plays never count. Plays live in `play-history.json` in your
state folder; the station runs an older version kept are carried over as
station plays.

If `play-history.json` cannot be read it is never overwritten: the app sets it
aside as `play-history.json.bad-…` beside it, logs that, and starts an empty
history. Someone else's run ends when the app restarts: what you start or
resume afterwards is yours.

Over MCP, four tools reach a desktop the token names:

| Tool | Grant | What it does |
|---|---|---|
| `list_history` | `read` | the plays, newest first, each with its mark; 1000 at most per call, fewer with `truncated: true` when they would not fit one answer |
| `list_taste` | `read` | the chosen artists, From what I chose, and the count under each mark |
| `correct_history` | `configure` | changes one play's mark; recorded under the client's name |
| `correct_taste` | `configure` | removes an artist from the taste, or restores it |

Only `configure` corrects, and you can reverse any correction in History. No
tool deletes a play, and the service stores no history: a desktop that is off
is unavailable. A play from a source that may not leave your machine (a
stream, YouTube, Twitch) is listed without its name. A token that already has
`read` and a `desktop:` target can read that desktop's history after
upgrading, so revoke or reissue one that should not. For this the desktop link
answers `history`, `taste`, `history.correct` and `taste.correct`. On the
public route below, a resource whose grants include `read` offers `list_history`
and `list_taste` like every other read tool; the two corrections need
`configure`, which the public route never offers.

### A public route for claude.ai and ChatGPT

The service can also answer the hosted connectors of claude.ai and ChatGPT. It
does this on a **second listener**, which you start explicitly and publish
yourself (a tunnel or reverse proxy with TLS); nothing is public until you do:

```sh
LISTENING_OAUTH_SECRET_CLAUDE=… listening-mcp serve --listen 0.0.0.0:8080 --state DIR \
  --public-listen 0.0.0.0:8081 --public-config /etc/listening-mcp/public.json --trusted-proxy 10.0.0.0/8
```

The two listeners share the stations, rooms and desktop links, and no
credential. The public one serves only the resources in its configuration and
their metadata documents: no `/mcp`, no desktop link, no health check. It
refuses LAN tokens, and the LAN listener refuses access tokens.

Sign-in is OAuth at your own authorization server (written for Authentik), with
one pre-registered confidential client per connector. The configuration holds
no secret:

```json
{
  "resources": [
    {
      "name": "claude",
      "resource": "https://listen.example.org/claude/mcp",
      "issuer": "https://auth.example.org/application/o/listening-mcp-claude/",
      "introspection_endpoint": "https://auth.example.org/application/o/introspect/",
      "client_id": "listening-mcp-claude",
      "client_secret_env": "LISTENING_OAUTH_SECRET_CLAUDE",
      "scopes": ["openid"],
      "grants": ["read", "compose"]
    }
  ],
  "limits": {"failed_auth_per_minute": 10, "failed_auth_total_per_minute": 120,
             "requests_per_minute": 120, "anonymous_per_minute": 60}
}
```

- `resource` is the URL you enter in the connector; its path is what the
  listener serves. Use one resource, and one provider at the authorization
  server, per connector.
- `client_secret_env` names the environment variable that holds the client's
  secret. A `client_secret` in the file is refused, as are plain `http` (except
  introspection on loopback), two resources on one path, and an unknown grant.
- `audience` is what the token's `aud` must contain. It defaults to
  `client_id`, which is what Authentik issues; set it to the resource URL for a
  server that honours RFC 8707.
- `bearer_shape` is `jwt` by default: a bearer that is not three dot-separated
  base64url segments is refused without asking the server. Authentik's access
  tokens are JWTs and its refresh tokens are not, so this keeps a refresh token
  from working as a bearer. Set `any` only for a server with opaque access tokens.
- `grants` is the resource's ceiling and defaults to `["read"]`. It may add
  `compose` and `perform`. `configure` is never public: stations cannot be
  renamed or deleted from a cloud chat. `perform` lets a chat start sound at
  home, on the targets an identity names.
- `limits` is optional; the values shown are the defaults. A request over a
  budget gets `429` with `Retry-After`. An IPv6 address counts with its /64.
  `failed_auth_total_per_minute` bounds failed checks from all addresses
  together (default: twelve times the per-address value); past it an unknown
  token gets `503`. A token accepted within the last hour skips both failed
  budgets, and is still checked on every request.

Every request is checked with the authorization server (RFC 7662
introspection, never cached): the token must be active, from that resource's
issuer, for its audience and not expired. So a revocation there applies to the
next request, and the public route is closed whenever the server does not
answer within 10 s. The connectors find the server through
`/.well-known/oauth-protected-resource/<path>` (RFC 9728) and the `401`
challenge that points at it.

To withdraw access, run `identity revoke`, or end the tokens at the
authorization server. With Authentik, removing an application's binding does not
end tokens it has already issued.

**Identities.** A valid token is not enough. The account must be enrolled for
that resource, and what it may do is the identity's grants within the
resource's ceiling. No OAuth scope carries a grant.

```sh
listening-mcp identity add me-claude --state DIR --resource claude --subject SUB \
  --grants read,compose,perform --target desktop:workstation
listening-mcp identity list --state DIR
listening-mcp identity revoke me-claude --state DIR
```

`SUB` is the `sub` of the account's tokens; an account that signs in before it
is enrolled gets `403`, and the service's log names its subject. Such requests
count against the address's failed budget, as refused tokens do. Adding a name
again replaces it, and every change applies to the next request. With
`--public-config FILE`, `identity add` refuses a resource the configuration
does not name; the service also warns at start about identities on a resource
it does not serve.

**Connecting.** In both products add a custom connector with the resource URL,
and enter the client id and secret of that connector's provider.

- **claude.ai**: Settings > Connectors > Add custom connector, with the client
  id and secret under the advanced settings. Register the redirect URI
  `https://claude.ai/api/mcp/auth_callback` at the provider.
- **ChatGPT**: add the connector in developer mode with a predefined OAuth
  client, and register the redirect URI its page shows
  (`https://chatgpt.com/connector_platform_oauth_redirect`).

Behind a proxy, name it with `--trusted-proxy`: the client address is then the
right-most `X-Forwarded-For` hop that is not a trusted proxy. On the public
listener the address only keys the rate limits and the log (the first public
request logs the address the service resolved, so you can check the proxy
setting). It never grants anything, so restrict the connectors' source ranges at your edge. What the
tools return (library titles, saved stations, what a desktop plays) leaves
your home to the connector's provider. `list_history` and `list_taste` are not
offered on the public listener. An identity with a `desktop:` target still lets
the provider read what that desktop plays, so give it none unless you mean that.

## Requirements

GTK4, libadwaita, PyGObject, mpv, ffmpeg and yt-dlp, with `playerctl`,
`pulseaudio` tools and WirePlumber for desktop player and device control. GStreamer
plays the scene loops (without it a room shows still art). The Nix package brings
all of these. Optional: Hyprland (a Wayland compositor with its own workspace
commands), Waybar, rofi (for the command-line menu), Feishin, flatpak.

## Optional providers

Everything works without an account. Each provider adds a little:

| Provider | What it adds |
|---|---|
| Radio Browser, laut.fm, SomaFM, Yle | Radio stations in Listen, direct streams |
| YouTube | Search in Listen (no account, through yt-dlp), and audio from pasted links; Tune in, Play as ambience or Open elsewhere |
| Jellyfin | Your albums and playlists on a Library shelf, track details. Sign in with a password, or with Quick Connect when the account signs in through SSO |
| Music Assistant | Play on your speakers; room output follows |
| AudioMuse | Station mixes from your library's own sound |
| Home Assistant | Room lighting that follows the room |
| ListenBrainz | Listening history and recommendations, if you connect it |
| Twitch | Live channels as music or ambience (Music and ASMR) and a review of channels you follow. Saved channel names work without an account; seeing who is live needs a sign-in (Preferences > Connections > Twitch) |
| MusicBrainz / Chromaprint | Recording metadata and optional review of tracks |
| Voice/instrumental models (MTG) | Optional estimates of voice vs instrumental; weights are CC BY-NC-SA 4.0 |
| Presenter (OpenAI-compatible writing and speech endpoints) | Short spoken links between tracks on stations where you turn Presenter on |

Set them up under Menu > Preferences > Connections (all start as "Not set up"). See
[`docs/runbooks/`](docs/runbooks) for each one.

A server address may be typed without a scheme: `jellyfin.example.org` or `speakers.lan:8095` is saved as
`https://…`. HTTP is never guessed, so type `http://` yourself for a server without HTTPS. Whatever a Save, Test
or sign-in could not do is said beside the button you pressed and as a toast.

**Jellyfin with SSO (Quick Connect).** An account that signs in through SSO (Authentik, Keycloak and the like)
has no Jellyfin password, so the password sign-in cannot work for it. Use Quick Connect instead: enter the server
address under Preferences > Connections > Jellyfin and press **Get a code**. The page shows a short code. In
Jellyfin (web or app) open your profile, choose Quick Connect and enter the code. The app waits for up to five
minutes (Cancel, or leaving the page, stops it), then signs in, keeps the access token in its private token file
and checks the library. Quick Connect must be turned on in the Jellyfin server's settings.

### Presenter

A saved station can have a presenter: turn on **Presenter** in the station's detail. It
speaks at most once every few tracks, for no longer than the budget shown there. **Less
talking** spaces it out further and **Music only** turns it off; neither changes the
station. Speech has its own row in the Mix, with a level and Mute, and muting it never
moves the music on or holds it back.

The first link comes after the first track that ends on its own; skipping a track never
makes room for one. A link that is not ready in time is left out, and the music carries
on. Links only state facts from the track's captured metadata, and a track without any
gets none. While a podcast, live channel or speech station plays, the presenter stays
quiet. A station can also carry short prerecorded clips
(`preferences.presenter_clips`: a local `audio` file, its `source`,
`allowed_placement: "between_tracks"` and an optional `expires_at`), which use the same
slots.

Set two connections in Preferences > Connections: **Presenter writing**, an
OpenAI-compatible `/v1/chat/completions` endpoint, and **Presenter voice**, an
OpenAI-compatible `/v1/audio/speech` endpoint that returns WAV. In `connections.json`
they are `presenter_llm` and `presenter_voice`, each with an `endpoint` and an optional
`token_file`. If either is unavailable, the
station plays music only and says so quietly.

## Keyboard

| Keys | Action |
|---|---|
| Space | Pause or resume the room, in Now and the mini player, whatever button has focus (not in a text field or on a slider) |
| Enter, double-click | Enter the focused room (one click or Space only previews) |
| Ctrl+1, Ctrl+2, Ctrl+3 | Rooms, Listen, Now |
| Ctrl+F | Search (or just start typing) |
| Ctrl+L, Ctrl+V | Add a link |
| Ctrl+M | Mini player |
| Ctrl+Shift+P | Pop out the playing video (or the vista), or bring it back into the window |
| Ctrl+, | Preferences |
| Up, Down | Room volume in Now and the mini player |
| Esc | Close a sheet, then go back where you came from: Now returns to Rooms or Listen, Listen to Now or Rooms; leaves "choose an ambience" |
| Ctrl+? | Show all shortcuts |

## Privacy

- **Nothing autoplays.** Launching, browsing, searching and previewing never
  start sound. Entering a room or choosing Tune in does. A test enforces it.
- **Secrets stay private.** Provider tokens are kept in files only you can read
  (mode 600) and are not shown in the window.
- **No telemetry.** The app talks only to services you use (stations, your
  servers, the providers you connect) and never to its authors.
- **The presenter sends only captured metadata.** With Presenter on, the playing
  track's tags (title, artist, album) and any identifiers or features recorded for it go
  to your writing endpoint, and the written line goes to your speech endpoint. Prepared speech is kept in your runtime directory and
  deleted when its slot ends; stations never store it.
- **The hour stays here.** The hour and season come from your clock and time
  zone setting; no location is requested and nothing is sent. With Presenter on, only
  the part of the day and the season in words go with the track's metadata. Room scores are
  synthesised locally.
- Your listening state lives in `~/.local/state/listening-hub/`. Delete it to
  start over.

## Develop

```sh
scripts/listening-dev.sh test               # all test suites, isolated state, ~1 minute
scripts/listening-dev.sh probe [OUTDIR]     # real GTK on a private Xvfb + D-Bus
scripts/listening-dev.sh shell              # the dev shell
nix build                                   # the full package and its checks
scripts/showcase.sh                         # regenerate the images in this README
```

Probes see a fixed hour (a summer afternoon in Helsinki), so their screenshots
do not depend on when they run; `LISTENING_HOURS_AT="2026-12-04T17:30:00+02:00 Europe/Helsinki"`
shows another hour, and an empty value the real clock.

See [CONTRIBUTING.md](CONTRIBUTING.md).

## FAQ

**I do not use Hyprland or Waybar.** Neither is needed. `listening-room` is a
normal GTK window and works on GNOME, KDE and other compositors. Waybar is only
for the optional bar module; media keys use MPRIS, so they work anywhere. Only
scene placement (Workspace 9, Here, On top, Small) needs Hyprland: the window
detects it at runtime and, without it, says so beside the placement choices; the
room's scene still shows in the window itself. With Hyprland the scene opens on
the current workspace ("Here") unless you chose another placement.

**I do not use Jellyfin.** Skip it. Radio, links, rooms and layers work without
any account. If you do use it, connect it under Preferences > Connections, or
build with `jellyfinUrl` to prefill the Feishin launcher.

**My Jellyfin account signs in through SSO and has no password.** Use Quick
Connect: Preferences > Connections > Jellyfin > Get a code, then enter the code
in Jellyfin under your profile > Quick Connect. See
[Optional providers](#optional-providers). A password sign-in for such an
account fails with "did not accept this account or password".

**A station will not load.** Choose another, or open its website from the
station page. A failed load never opens a browser by itself. `listening-hub
doctor` lists the tools it found.

**The scenes are still pictures.** GStreamer's plugins were not found, or
reduced motion is on (Preferences > Scene and motion). If the room has a moving
scene but its lights do not follow the music, check that Living light is on
there and that the room is on Now.

**Can I use the art?** Yes, it is CC0 and AI-generated; see
[`LICENSES/CC0-1.0.txt`](LICENSES/CC0-1.0.txt).

## License

The code is GPL-3.0-or-later ([LICENSE](LICENSE)). The room art and scene
inputs (`src/artwork/`, `src/scene_tuning/`, `src/pixel_scenes/`) are CC0-1.0.
The paintings are AI-generated. The
optional MTG model weights fetched at build time are CC BY-NC-SA 4.0 and
separately attributed in [`src/models/README.md`](src/models/README.md).
