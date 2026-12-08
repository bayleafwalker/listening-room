{
  description = "Listening Room: a quiet GTK4 room for radio, music libraries and ambience";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { self, nixpkgs }:
    let
      lib = nixpkgs.lib;
      systems = [ "x86_64-linux" ];
      forSystems = f: lib.genAttrs systems f;

      # The application is GPL-3.0-or-later. The optional MTG model weights are
      # CC BY-NC-SA 4.0 (unfree); permit exactly those two for this flake.
      modelsFor =
        system:
        let
          pkgs = import nixpkgs {
            inherit system;
            config.allowUnfreePredicate =
              pkg:
              builtins.elem (lib.getName pkg) [
                "listening-room-voice-model"
                "listening-room-musicnn-model"
              ];
          };
        in
        pkgs.callPackage ./nix/models.nix { };

      build =
        pkgs:
        pkgs.callPackage ./nix/package.nix {
          inherit (modelsFor pkgs.stdenv.hostPlatform.system) voiceModel embeddingModel;
        };
    in
    {
      # Use as `nixpkgs.overlays = [ listening-room.overlays.default ];`, then
      # `pkgs.listening-hub.override { jellyfinUrl = "https://..."; }` to prefill
      # the packaged Jellyfin client.
      overlays.default = final: _prev: { listening-hub = build final; };

      packages = forSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          package = build pkgs;
          # The MCP service (docs/plans/listening-room-mcp.md): `listening-mcp serve|token|identity|bridge`,
          # and its OCI image for appservice (`nix build .#listening-mcp-image`, then `docker load < result`).
          mcp = pkgs.callPackage ./nix/mcp.nix { };
        in
        {
          default = package;
          listening-hub = package;
          listening-mcp = mcp;
          listening-mcp-image = mcp.image;
        }
      );

      # `nix run` opens the window; `nix run .#listening-hub` is the menu CLI.
      apps = forSystems (system: {
        default = {
          type = "app";
          program = "${self.packages.${system}.default}/bin/listening-room";
        };
        listening-hub = {
          type = "app";
          program = "${self.packages.${system}.default}/bin/listening-hub";
        };
        listening-mcp = {
          type = "app";
          program = "${self.packages.${system}.listening-mcp}/bin/listening-mcp";
        };
      });

      checks = forSystems (system: {
        listening-hub = self.packages.${system}.default;
        listening-mcp = self.packages.${system}.listening-mcp;
      });

      devShells = forSystems (
        system:
        let
          p = nixpkgs.legacyPackages.${system};
          package = self.packages.${system}.default;
        in
        {
          default = p.mkShell {
            packages = [
              package.python
              p.xvfb-run
              p.dbus
              p.mpv
              p.gitleaks
              p.ffmpeg
              p.openssl
            ];
            nativeBuildInputs = [
              p.gobject-introspection
              p.wrapGAppsHook4
            ];
            # Watch plays in the window through libmpv (embedded_video), as in the package.
            LISTENING_LIBMPV = "${p.mpv.unwrapped or p.mpv}/lib/libmpv.so.2";
            # The package's own GStreamer plugins: the suites and acceptance play scene
            # loops like the installed window (the setup hook sets GST_PLUGIN_SYSTEM_PATH_1_0).
            buildInputs = [
              p.gtk4
              p.libadwaita
            ]
            ++ package.gstPlugins;
          };
        }
      );
    };
}
