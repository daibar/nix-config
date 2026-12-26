# Kimi Code CLI (Moonshot AI's coding agent). Not imported by home.nix: a machine that wants it imports
# this file next to home.nix. It is Moonshot's own release, because nixpkgs has no package for it.
# To update: change the version, then the hash ("digest" of kimi-code-linux-x64.tar.gz in
# https://github.com/MoonshotAI/kimi-code/releases, tag @moonshot-ai/kimi-code@<version>).
# Sign in with `kimi login`, which uses the Kimi membership. No API key.
{ unstable, ... }: let
  version = "2.11.0";
  kimi = unstable.stdenvNoCC.mkDerivation {
    pname = "kimi-code";
    inherit version;
    src = unstable.fetchurl {
      url = "https://github.com/MoonshotAI/kimi-code/releases/download/%40moonshot-ai%2Fkimi-code%40${version}/kimi-code-linux-x64.tar.gz";
      sha256 = "1de24a5bee0aa92459ff7a9e00a41043cf6f3e1b84e7e624b5c7dcfd866cefba";
    };
    sourceRoot = ".";
    dontBuild = true;
    dontFixup = true; # patching breaks the program, so it needs a normal Linux (not NixOS)
    installPhase = "install -Dm755 kimi $out/libexec/kimi";
    meta.platforms = [ "x86_64-linux" ];
  };
in {
  # `kimi` always runs in the sandbox (kimi/sandbox.py). It needs the system's own bwrap, which Ubuntu
  # allows to make sandboxes (apt install bubblewrap), and python3. Test: tests/kimi-sandbox.sh
  home.packages = [
    (unstable.writeShellScriptBin "kimi" ''
      exec /usr/bin/python3 -I ${./kimi/sandbox.py} ${kimi}/libexec/kimi "$@"
    '')
  ];
}
