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
    nativeBuildInputs = [ unstable.makeWrapper ];
    dontBuild = true;
    dontFixup = true; # patching breaks the program, so it needs a normal Linux (not NixOS)
    installPhase = ''
      install -Dm755 kimi $out/libexec/kimi
      makeWrapper $out/libexec/kimi $out/bin/kimi \
        --set KIMI_CODE_NO_AUTO_UPDATE 1 --set KIMI_DISABLE_TELEMETRY 1
    '';
    meta.platforms = [ "x86_64-linux" ];
  };
in {
  home.packages = [ kimi ];
}
