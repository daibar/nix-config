{
  description = "Danny's nix config";

  inputs = {
    # Nixpkgs
    nixpkgs.url = "github:nixos/nixpkgs/nixos-23.05";
    # Newer packages (neovim stack, uv, visidata) without moving the main pin
    nixpkgs-unstable.url = "github:nixos/nixpkgs/nixpkgs-unstable";

    # The server config in nixos/ (the main pin above no longer gets security updates).
    # Move to a newer release before this one ends; update with: nix flake update nixpkgs-server
    nixpkgs-server.url = "github:nixos/nixpkgs/nixos-26.11";

    # Home manager
    home-manager.url = "github:nix-community/home-manager/release-23.05";
    home-manager.inputs.nixpkgs.follows = "nixpkgs";

    # Tarot reader for the terminal (gtarot), built in home-manager/gtarot.nix.
    # Update with: nix flake update go-the-tarot
    go-the-tarot.url = "github:daibar/go-the-tarot";
    go-the-tarot.flake = false;

    # Dice roller for the terminal (gdice), built in home-manager/gdice.nix.
    # Update with: nix flake update go-the-dice
    go-the-dice.url = "github:daibar/go-the-dice";
    go-the-dice.flake = false;

    # TODO: Add any other flake you might need
    # hardware.url = "github:nixos/nixos-hardware";

    # Shameless plug: looking for a way to nixify your themes and make
    # everything match nicely? Try nix-colors!
    # nix-colors.url = "github:misterio77/nix-colors";
  };

  outputs = {
    self,
    nixpkgs,
    nixpkgs-unstable,
    nixpkgs-server,
    home-manager,
    ...
  } @ inputs: let
    inherit (self) outputs;

    # The work Mac: home-manager switch --flake .#daibar@work-mac
    # Shared setup only, see home-manager/work-mac.nix.
    workMac.homeConfigurations."daibar@work-mac" = home-manager.lib.homeManagerConfiguration {
      pkgs = nixpkgs.legacyPackages.aarch64-darwin;
      extraSpecialArgs.unstable = import nixpkgs-unstable {
        system = "aarch64-darwin";
        config.allowUnfree = true;
      };
      modules = [./home-manager/work-mac.nix];
    };
  in nixpkgs.lib.recursiveUpdate workMac {
    # Importable home-manager module with the full terminal setup
    # (zsh, git, gh, atuin, neovim, nvim, tmux). Desk machines import this
    # for their `desk` user with `terminal.signInsOff = true`.
    homeManagerModules.terminal = import ./home-manager/terminal.nix;

    # A small server to start from, see "Install on a server" in the README:
    # nixos-rebuild switch --flake .#server
    nixosConfigurations.server = nixpkgs-server.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [./nixos/configuration.nix];
    };

    # Standalone home-manager configuration entrypoint
    # Available through 'home-manager --flake .#your-username@your-hostname'
    # FIXME replace with your username@hostname and system
    homeConfigurations = {
      "daibar@mac" = home-manager.lib.homeManagerConfiguration {

        # only pick one system below
        # wsl ubuntu, nixos and debian
#       # pkgs = nixpkgs.legacyPackages.x86_64-linux; # Home-manager requires 'pkgs' instance
        # macos
        pkgs = nixpkgs.legacyPackages.aarch64-darwin; # Home-manager requires 'pkgs' instance

        extraSpecialArgs = {
          inherit inputs outputs;
          unstable = import nixpkgs-unstable {
            system = "aarch64-darwin";
            config.allowUnfree = true;
          };
        };
        # > Our main home-manager configuration file <
        modules = [./home-manager/home.nix];
      };
    };
  };
}
