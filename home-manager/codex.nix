# Codex CLI (OpenAI's coding agent) and `offload`, which hands it one job without a prompt.
# This is OpenAI's own release, because nixpkgs runs months behind and old versions lose access to
# new models. To update: change the version, then the hashes ("digest" of codex-package-*.tar.gz at
# https://api.github.com/repos/openai/codex/releases/tags/rust-v<version>).
{ config, pkgs, unstable, ... }: let
  version = "0.180.0";
  builds = {
    x86_64-linux = { target = "x86_64-unknown-linux-musl"; sha256 = "2cb8bcc392ab7d5a18e767bbd7350fbd88d499ada25d6ba7baaf33dc10b70cb2"; };
    aarch64-darwin = { target = "aarch64-apple-darwin"; sha256 = "5f97f7d00c22de7823bfd2da5561a0f76c444749b7b0917fd6ffaa33831934b1"; };
  };
  build = builds.${pkgs.stdenv.hostPlatform.system};
  codex = unstable.stdenvNoCC.mkDerivation {
    pname = "codex";
    inherit version;
    src = unstable.fetchurl {
      url = "https://github.com/openai/codex/releases/download/rust-v${version}/codex-package-${build.target}.tar.gz";
      inherit (build) sha256;
    };
    sourceRoot = ".";
    dontBuild = true;
    dontFixup = true; # keep the signed binaries exactly as released
    installPhase = ''
      mkdir -p $out/lib/codex $out/bin
      cp -r bin codex-package.json codex-path codex-resources $out/lib/codex/
      ln -s $out/lib/codex/bin/codex $out/bin/codex
    '';
  };
in {
  home.packages = [
    codex
    (unstable.writeShellApplication {
      name = "offload";
      runtimeInputs = [ codex unstable.python3 config.programs.git.package ];
      text = ''
        exec python3 -I ${./codex/offload.py} "$@"
      '';
    })
  ];
}
