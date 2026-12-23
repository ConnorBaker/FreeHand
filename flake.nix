{
  description = "Freehand: an agent harness that leaves the decisions to the model";

  # Built from uv.lock rather than from nixpkgs' Python packages: Freehand needs the 1.x Anthropic SDK (see
  # pyproject.toml), and nixpkgs has moved to 2.x.
  inputs = {
    nixpkgs.url = "https://channels.nixos.org/nixos-26.11/nixexprs.tar.xz";

    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
    };

    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      pyproject-nix,
      uv2nix,
      pyproject-build-systems,
    }:
    let
      inherit (nixpkgs) lib;

      forAllSystems =
        f:
        lib.genAttrs [
          "x86_64-linux"
          "aarch64-linux"
          "aarch64-darwin"
        ] (system: f nixpkgs.legacyPackages.${system});

      workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };

      pythonSetFor =
        pkgs:
        # The newest version CI tests; named, so that updating nixpkgs does not move to an untested one.
        (pkgs.callPackage pyproject-nix.build.packages { python = pkgs.python314; }).overrideScope (
          lib.composeManyExtensions [
            pyproject-build-systems.overlays.wheel
            (workspace.mkPyprojectOverlay { sourcePreference = "wheel"; })
            (_: prev: {
              # runtime/run.sh is copied into task containers, which have no /nix/store for a patched shebang.
              freehand-ai = prev.freehand-ai.overrideAttrs { dontPatchShebangs = true; };
            })
          ]
        );
    in
    {
      packages = forAllSystems (
        pkgs:
        let
          pythonSet = pythonSetFor pkgs;

          # extras: the optional dependencies of pyproject.toml, for example
          #   freehand.override { extras = [ "vertex" ]; }
          freehand = lib.makeOverridable (
            {
              extras ? [ ],
            }:
            # Puts only `freehand` on PATH, not the environment's python. It is not wrapped with git and bash: the
            # model's commands inherit this PATH, which should be the person's own.
            (pkgs.callPackage pyproject-nix.build.util { }).mkApplication {
              venv = pythonSet.mkVirtualEnv "freehand-env" { freehand-ai = extras; };
              package = pythonSet.freehand-ai;
            }
          ) { };
        in
        {
          inherit freehand;
          default = freehand;
          install-astra-profile = pkgs.writeShellScriptBin "install-astra-profile" ''
            exec ${pkgs.python314}/bin/python3 -IB ${self}/scripts/install-astra-profile.py "$@"
          '';
        }
      );

      checks = forAllSystems (
        pkgs:
        let
          testEnv = (pythonSetFor pkgs).mkVirtualEnv "freehand-test-env" { freehand-ai = [ "dev" ]; };
        in
        {
          package = self.packages.${pkgs.stdenv.hostPlatform.system}.freehand;

          # The lint and the core suite of docs/ci.md. The browser suite needs Chrome and stays in GitHub CI.
          tests =
            pkgs.runCommand "freehand-tests"
              {
                nativeBuildInputs = [
                  testEnv
                  pkgs.gitMinimal
                  pkgs.nodejs
                  pkgs.ps
                ];
                # stdenv points this at a file that does not exist, and the Anthropic SDK's HTTP client will not start
                # without it. The tests still talk only to fake servers.
                SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
              }
              ''
                cp -r ${self} source
                chmod -R u+w source
                cd source
                export HOME="$TMPDIR/home"
                mkdir "$HOME"
                pyflakes src tests .github/scripts
                python .github/scripts/ci.py parallel --shards 3 -- pytest -q --suite=core -p no:cacheprovider
                touch "$out"
              '';
        }
      );

      formatter = forAllSystems (pkgs: pkgs.nixfmt-tree);
    };
}
