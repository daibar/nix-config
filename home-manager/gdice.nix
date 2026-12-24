# gdice, from the go-the-dice flake input. The pinned version is read from flake.lock instead of
# `inputs`, because agent-box and term-box import home.nix directly and don't pass our inputs.
{ unstable, ... }: let
  pin = (builtins.fromJSON (builtins.readFile ../flake.lock)).nodes.go-the-dice.locked;
in {
  home.packages = [
    # unstable: needs Go 1.22+, newer than the main pin has
    (unstable.buildGoModule {
      pname = "gdice";
      version = builtins.substring 0 7 pin.rev;
      src = builtins.fetchTarball {
        url = "https://github.com/${pin.owner}/${pin.repo}/archive/${pin.rev}.tar.gz";
        sha256 = pin.narHash;
      };
      vendorHash = null; # no Go dependencies
      subPackages = [ "cmd/gdice" ]; # only the terminal program, not cmd/web
      meta.mainProgram = "gdice";
    })
  ];
}
