# OpenCode, a coding agent that works with many model providers. Not imported by home.nix: a machine that
# wants it imports this file next to home.nix. It is the makers' own release, because the pinned nixpkgs has
# no built copy of its version and building it needs about 9 GB of disk.
# To update: change the version, then the hash ("digest" of opencode-linux-x64.tar.gz at
# https://api.github.com/repos/anomalyco/opencode/releases/tags/v<version>).
# No keys here: run `opencode`, then /connect, on the machine itself.
{ unstable, ... }: let
  version = "2.6.7";
  opencode = unstable.stdenvNoCC.mkDerivation {
    pname = "opencode";
    inherit version;
    src = unstable.fetchurl {
      url = "https://github.com/anomalyco/opencode/releases/download/v${version}/opencode-linux-x64.tar.gz";
      sha256 = "528ca8f31e1260ac12e3a1898227637fec5254fd0286f0b56dbe740b8ba87217";
    };
    sourceRoot = ".";
    nativeBuildInputs = [ unstable.makeWrapper ];
    dontBuild = true;
    dontFixup = true; # the program is appended to the binary: stripping or patching breaks it
    installPhase = ''
      install -Dm755 opencode $out/lib/opencode/opencode
      # Updates come from this file, so its own updater is off.
      makeWrapper $out/lib/opencode/opencode $out/bin/opencode --set OPENCODE_DISABLE_AUTOUPDATE 1
    '';
    meta.platforms = [ "x86_64-linux" ];
  };
in {
  home.packages = [ opencode ];
}
