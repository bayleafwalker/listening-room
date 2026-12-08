# The MCP service for the cluster (docs/plans/listening-room-mcp.md): `listening-mcp serve|token|identity|bridge`.
# It runs the app's own station, room and source code (src/*.py) on a plain Python: no GTK, GStreamer,
# models or third-party packages. Station streams (O18S) decode and encode with ffmpeg (headless), the image's
# one program beside Python. The oracle suite runs in the main package's checkPhase.
{
  lib,
  stdenvNoCC,
  makeWrapper,
  python3,
  dockerTools,
  cacert,
  ffmpeg-headless,
}:
let
  version = "2.12.0";
  package = stdenvNoCC.mkDerivation {
    pname = "listening-mcp";
    inherit version;
    src = lib.fileset.toSource {
      root = ../src;
      fileset = lib.fileset.unions [
        (lib.fileset.fileFilter (file: file.hasExt "py") ../src)
        ../src/catalogue.json
      ];
    };
    nativeBuildInputs = [ makeWrapper ];
    doCheck = true;
    nativeCheckInputs = [ python3 ];
    checkPhase = ''
      runHook preCheck
      export HOME=$(mktemp -d)
      # Everything the service and the link import loads without GTK.
      python3 -c 'import mcp_service, station_stream, desktop_link, importlib.util as u, sys; assert u.find_spec("gi") is None; assert "gi" not in sys.modules'
      python3 mcp_service.py token add phone --state "$HOME/state" --listener | python3 -c 'import json, sys; assert json.loads(sys.stdin.read().splitlines()[-1])["kind"] == "listener"'
      python3 mcp_service.py token add check --state "$HOME/state" --grants read | python3 -c 'import json, sys; assert len(json.loads(sys.stdin.read().splitlines()[-1])["token"]) >= 22'
      python3 mcp_service.py identity add check --state "$HOME/state" --resource claude --subject sub --grants read | python3 -c 'import json, sys; assert json.loads(sys.stdin.read())["resource"] == "claude"'
      runHook postCheck
    '';
    installPhase = ''
      runHook preInstall
      mkdir -p "$out/share/listening-mcp" "$out/bin"
      cp ./*.py catalogue.json "$out/share/listening-mcp/"
      makeWrapper ${python3}/bin/python3 "$out/bin/listening-mcp" \
        --add-flags "$out/share/listening-mcp/mcp_service.py" \
        --set LISTENING_HUB_CATALOG "$out/share/listening-mcp/catalogue.json" \
        --prefix PATH : ${lib.makeBinPath [ ffmpeg-headless ]}
      runHook postInstall
    '';
    passthru.image = image;
    meta = {
      description = "Listening Room MCP service: library, stations and rooms for Claude, with per-client grants";
      mainProgram = "listening-mcp";
      platforms = lib.platforms.linux;
      license = lib.licenses.gpl3Plus;
    };
  };
  # The cluster image: the service alone, as nobody. Mount the volume at /var/lib/listening-mcp; the service
  # keeps its state in /var/lib/listening-mcp/state, which it creates 0700 (a mount point may belong to root).
  # Jellyfin comes from JELLYFIN_URL, JELLYFIN_TOKEN and JELLYFIN_USER_ID; the station presenter, when wanted, from
  # PRESENTER_LLM_URL and PRESENTER_VOICE_URL. Station streams keep the track being played in /tmp.
  # The public listener (docs/plans/listening-room-public-mcp.md) is off in the image: the deployment adds
  # --public-listen and --public-config to the command, and the client secrets to the environment.
  image = dockerTools.buildLayeredImage {
    name = "listening-mcp";
    tag = version;
    # The package in contents puts /bin/listening-mcp on PATH for `kubectl exec ... listening-mcp token add`.
    contents = [
      cacert
      package
    ];
    extraCommands = ''
      mkdir -m 1777 tmp
      mkdir -p var/lib/listening-mcp
    '';
    fakeRootCommands = ''
      chown 65534:65534 var/lib/listening-mcp
      chmod 0700 var/lib/listening-mcp
    '';
    config = {
      Entrypoint = [ "${package}/bin/listening-mcp" ];
      Cmd = [
        "serve"
        "--listen"
        "0.0.0.0:8080"
        "--state"
        "/var/lib/listening-mcp/state"
      ];
      User = "65534:65534";
      WorkingDir = "/tmp";
      Env = [
        "HOME=/tmp"
        "PYTHONUNBUFFERED=1"
        "PYTHONDONTWRITEBYTECODE=1"
        "SSL_CERT_FILE=${cacert}/etc/ssl/certs/ca-bundle.crt"
      ];
      ExposedPorts."8080/tcp" = { };
      Volumes."/var/lib/listening-mcp" = { };
    };
  };
in
package
