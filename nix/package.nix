{
  lib,
  stdenvNoCC,
  makeWrapper,
  python3,
  mpv,
  playerctl,
  pulseaudio,
  rofi,
  libnotify,
  xdg-utils,
  systemd,
  flatpak,
  feishin,
  gtk4,
  libadwaita,
  adwaita-icon-theme,
  gsettings-desktop-schemas,
  dconf,
  gst_all_1,
  gobject-introspection,
  wrapGAppsHook4,
  ffmpeg,
  chromaprint,
  wireplumber,
  hyprland,
  yt-dlp,
  xvfb-run,
  dbus,
  openssl,
  # Optional Jellyfin address for the packaged Feishin launcher. Empty leaves
  # the server for the user to add in the app.
  jellyfinUrl ? "",
  jellyfinName ? "Jellyfin music",
  # Optional MTG model weights (CC BY-NC-SA 4.0), see nix/models.nix.
  voiceModel,
  embeddingModel,
}:
let
  assetPython = python3.withPackages (ps: [
    ps.pygobject3
    ps.pycairo
    ps.pillow
    ps.pyyaml
    ps.numpy # the spatial presentation of the sound beds (render_atmospheres.py)
  ]);
  python = python3.withPackages (ps: [
    ps.pygobject3
    ps.pycairo
    ps.pillow
    ps.pyyaml
    ps.numpy
    ps.onnxruntime
    ps.librosa
    ps.soundfile
    ps.segno # the QR code of "Continue on phone"
  ]);
  # Programs the launchers may start; every entry point gets the same PATH.
  runtimePath = lib.makeBinPath [
    mpv
    playerctl
    pulseaudio
    rofi
    libnotify
    xdg-utils
    systemd
    flatpak
    feishin
    wireplumber
    hyprland
    yt-dlp
    ffmpeg
    chromaprint
  ];
  # One launcher for a Python entry point in $out/share/listening-hub.
  wrapPython = name: script: ''
    makeWrapper ${python}/bin/python3 "$out/bin/${name}" \
      --add-flags "$out/share/listening-hub/${script}" \
      --set LISTENING_HUB_CATALOG "$out/share/listening-hub/catalogue.json" \
      --set LISTENING_HUB_ASSETS "$out/share/listening-hub/assets" \
      --set LISTENING_LIBMPV "${mpv.unwrapped or mpv}/lib/libmpv.so.2" \
      --set LISTENING_VOICE_MODEL "$out/share/listening-hub/models/voice-instrumental.onnx" \
      --set LISTENING_EMBED_MODEL "$out/share/listening-hub/models/msd-musicnn.onnx" \
      --prefix PATH : "$out/bin:${runtimePath}"
  '';
  # GStreamer for the scene loops. The dev shell takes this same list (passthru), so the
  # dev loop and acceptance play loops exactly as the package does.
  gstPlugins = [
    gst_all_1.gstreamer
    gst_all_1.gst-plugins-base
    gst_all_1.gst-plugins-good
    gst_all_1.gst-plugins-bad
    gst_all_1.gst-libav
  ];
  # The rendered scene loops and sound beds, built from src/artwork and
  # src/scene_tuning only (see assets.nix).
  rendered = import ./assets.nix {
    inherit lib stdenvNoCC ffmpeg;
    python = assetPython;
  };
  # The render plus every poster pre-scaled to card size (NAME.card.jpg), so opening the
  # window never decodes a full poster for a card. Kept apart from the render so changing
  # the card size does not re-render the scenes.
  assets = stdenvNoCC.mkDerivation {
    pname = "listening-room-scene-assets";
    version = "1";
    dontUnpack = true;
    nativeBuildInputs = [ assetPython ];
    buildPhase = ''
      runHook preBuild
      cp -r --no-preserve=mode ${rendered} assets
      python3 ${../src/poster_cards.py} assets
      runHook postBuild
    '';
    installPhase = ''
      runHook preInstall
      cp -r assets "$out"
      runHook postInstall
    '';
    dontFixup = true;
  };
in
stdenvNoCC.mkDerivation {
  pname = "listening-hub";
  version = "2.16.0";
  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../src
      ../tests
      ../experiments/lr_t07   # offline pixel comparison tests, excluded from the installed player
      ../experiments/lr_t08   # offline critic trials and test fixtures only
      ../experiments/lr_t09   # temporal prediction fixtures
      ../CHANGELOG.md   # the CHANGELOG oracles (o11h C1/C2) read it
      ../README.md      # the O13W documentation oracle reads it, and the scene runbook
      ../docs/runbooks
      ../docs/plans/listening-room-visuals.md   # the O14L documentation oracle (C11) reads its Living light note
      ../scripts/weather-masks.py   # the weather unit test checks the committed maps against their derivation (not installed)
      ../scripts/pixel-scene.py   # round-trip a second scene with the authoring CLI
      ../scripts/hosted-ambience.py   # offline authoring CLI contract checks (not installed)
      ../scripts/ambience-intake.py   # offline intake CLI contract checks (not installed)
      ../docs/plans/listening-room-accessibility.md   # the O16A oracles read it (the system's screen reader key)
      ../docs/plans/listening-room-mcp.md         # the O18M documentation oracles read the plan, the programme's P4
      ../docs/plans/listening-room-programme.md   # note and the flake's listening-mcp output
      ../docs/plans/listening-room-public-mcp.md  # the O19O plan oracle reads it
      ../docs/plans/listening-room-jellyfin-quick-connect.md   # the JQC oracles check the plan travels with them
      ../docs/plans/listening-room-station-starts.md   # the STS oracles check the plan travels with them
      ../flake.nix
      ../docs/plans/listening-room-arrival.md     # the O16R oracles read its own plan and the programme's P1 note
      ../docs/plans/listening-room-history.md     # the O19H oracles check that their plan travels with them
      ../docs/plans/listening-room-stations.md    # the O18S oracles read the plan (the interface they call)
      ../docs/plans/listening-room-christmas-rooms.md   # the XMAS oracles read its criteria and review records
      ../scripts/listening-dev.sh   # the XMAS R1 oracle checks the probes' June pin there (not installed)
    ];
  };
  nativeBuildInputs = [
    makeWrapper
    python
    gobject-introspection
    wrapGAppsHook4
    ffmpeg
  ];
  # libadwaita draws the next window. GStreamer lets it play a room's reviewed
  # scene loop (muted); without it the window falls back to still art.
  buildInputs = [
    gtk4
    libadwaita
    adwaita-icon-theme
    # org.gnome.desktop.a11y.applications: captions follow the system's screen reader (wrapped into XDG_DATA_DIRS)
    gsettings-desktop-schemas
    # the dconf GIO module: without it Gio reads settings from memory and the screen reader always looks off
    dconf
  ]
  ++ gstPlugins;

  buildPhase = ''
    runHook preBuild
    ln -s ${assets} assets
    runHook postBuild
  '';

  doCheck = true;
  # The window smoke test builds the real window on a private Xvfb with its own D-Bus.
  nativeCheckInputs = [
    xvfb-run
    dbus
    openssl # the O18M TLS oracles make a throwaway certificate
  ];
  checkPhase = ''
    runHook preCheck
    export LISTENING_HUB_SOURCE="$PWD/src/listening_hub.py"
    export LISTENING_HUB_CATALOG="$PWD/src/catalogue.json"
    export LISTENING_AMBIENCE_SOURCE="$PWD/src/ambience.py"
    export PYTHONPATH="$PWD/src:$PWD/tests"
    export PYTHONDONTWRITEBYTECODE=1
    # A start stores the audio routing under the config home; the sandbox's own HOME cannot be written.
    export HOME="$TMPDIR/home"
    mkdir -p "$HOME"
    export XDG_DATA_DIRS="${gsettings-desktop-schemas}/share/gsettings-schemas/${gsettings-desktop-schemas.name}''${XDG_DATA_DIRS:+:$XDG_DATA_DIRS}"
    # Every tests/test_*.py runs unless tests/suites-manual.txt names it; the window suites and
    # station EOF below need their own environment and run after.
    export LISTENING_LIBMPV="${mpv.unwrapped or mpv}/lib/libmpv.so.2"
    python3 tests/run_suites.py --except test_listening_window_smoke.py test_listening_o10_control.py test_listening_uxq_l.py test_listening_online_window.py test_listening_station_eof.py
    # The sandbox has no /etc/dbus-1, so the private bus gets its config explicitly; the test sees
    # it is already isolated (LISTENING_PROBE_ISOLATED) and does not re-execute itself. A window suite that stops
    # making progress fails the build after 15 minutes rather than holding a CI runner for hours.
    for window_suite in test_listening_window_smoke.py test_listening_o10_control.py test_listening_uxq_l.py test_listening_online_window.py; do
      smoke_runtime=$(mktemp -d)
      chmod 700 "$smoke_runtime"
      XDG_RUNTIME_DIR="$smoke_runtime" GDK_BACKEND=x11 GDK_DEBUG=no-portals GSK_RENDERER=cairo \
        LISTENING_PROBE_ISOLATED=1 LISTENING_HUB_ASSETS="$PWD/assets" \
        timeout --kill-after=30 900 \
        xvfb-run -a -s '-screen 0 1440x1000x24' \
        dbus-run-session --config-file=${dbus}/share/dbus-1/session.conf \
        python3 tests/$window_suite
    done
    LISTENING_TEST_MPV=${mpv}/bin/mpv python3 tests/test_listening_station_eof.py
    python3 src/validate_vistas.py assets
    python3 -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1'); from gi.repository import Gtk, Adw"
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p "$out/share/listening-hub" "$out/bin"
    cp src/*.py src/catalogue.json "$out/share/listening-hub/"
    cp scripts/pixel-scene.py "$out/share/listening-hub/"
    cp src/author_proof.html "$out/share/listening-hub/"
    cp -r assets "$out/share/listening-hub/"
    cp -r src/scene_tuning "$out/share/listening-hub/"
    # The rooms' weather maps (open air and depth), derived by scripts/weather-masks.py from src/weather/rooms.json.
    cp -r src/weather "$out/share/listening-hub/"
    # Bundled scenes ship with the source tree, not the rendered assets, so changing one
    # never invalidates the expensive room render.
    cp -r src/bundled_scenes "$out/share/listening-hub/"
    cp -r src/pixel_scenes "$out/share/listening-hub/"
    mkdir -p "$out/share/listening-hub/models"
    ln -s ${voiceModel} "$out/share/listening-hub/models/voice-instrumental.onnx"
    ln -s ${embeddingModel} "$out/share/listening-hub/models/msd-musicnn.onnx"
    cp src/models/README.md "$out/share/listening-hub/models/README.md"
    ${wrapPython "listening-hub" "listening_hub.py"}
    ${wrapPython "listening-room" "listening_room.py"}
    ${wrapPython "listening-pixel" "pixel-scene.py"}
    ${wrapPython "listening-author" "author_cli.py"}
    ${wrapPython "listening-session" "session_service.py"}
    ${wrapPython "listening-roomctl" "roomctl.py"}
    ${wrapPython "listening-session-client" "session_client.py"}
    ${wrapPython "listening-desktop-link" "desktop_link.py"}
    # The desktop link as a user unit (it reads ~/.config/listening-room/desktop-link.json).
    mkdir -p "$out/share/systemd/user"
    cat > "$out/share/systemd/user/listening-desktop-link.service" <<UNIT
    [Unit]
    Description=Listening Room desktop link (outbound to the MCP service; listens nowhere)
    PartOf=graphical-session.target
    After=graphical-session.target listening-session.service

    [Service]
    ExecStart=$out/bin/listening-desktop-link
    Restart=on-failure
    RestartSec=5
    UMask=0077

    [Install]
    WantedBy=graphical-session.target
    UNIT
    makeWrapper ${feishin}/bin/feishin "$out/bin/listening-hub-jellyfin" \
      --set SERVER_TYPE jellyfin \
      ${lib.optionalString (jellyfinUrl != "") ''
        --set SERVER_NAME ${lib.escapeShellArg jellyfinName} \
        --set SERVER_URL ${lib.escapeShellArg jellyfinUrl} \
      ''}--unset SERVER_LOCK
    runHook postInstall
  '';

  # Lets scripts/listening-dev.sh reuse the reviewed scene render without
  # rebuilding or re-testing the whole package, and the dev shell reuse the
  # package's Python environment and GStreamer plugins.
  passthru = { inherit assets python gstPlugins; };

  meta = {
    description = "Native listening menu for desktop players, internet radio and music discovery";
    mainProgram = "listening-hub";
    platforms = lib.platforms.linux;
    license = lib.licenses.gpl3Plus;
  };
}
