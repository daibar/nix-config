# A small NixOS server, a starting point for a new droplet or VM: sign-in with an SSH key only, no root login and no
# password that anyone could know. Steps are in the README under "Install on a server".
#
# hardware-configuration.nix and networking.nix describe one machine, so they aren't in this repo. Copy them from the
# server's /etc/nixos to this folder and `git add` them there; this repo is public, so never push them.
{ config, lib, pkgs, ... }: let
  user = "daibar";
in {
  imports =
    lib.optional (builtins.pathExists ./hardware-configuration.nix) ./hardware-configuration.nix
    ++ lib.optional (builtins.pathExists ./networking.nix) ./networking.nix;

  # Change this for each server.
  networking.hostName = lib.mkDefault "server";

  users.users.${user} = {
    isNormalUser = true;
    extraGroups = [ "wheel" ];
    shell = pkgs.zsh;
    # Required: your public key, for example "ssh-ed25519 AAAA... laptop". The build stops without one.
    openssh.authorizedKeys.keys = [
    ];
    # No password here on purpose. Set one on the server with `passwd`; sudo asks for it, SSH never does.
  };

  assertions = [
    {
      assertion = config.users.users.${user}.openssh.authorizedKeys.keys != [];
      message = "nixos/configuration.nix: add your SSH public key for ${user} first, or nobody can sign in to this server.";
    }
  ];

  # Port 22 is opened by the SSH service; the firewall is on by default and blocks the rest.
  services.openssh = {
    enable = true;
    settings = {
      PermitRootLogin = "no";
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
    };
  };

  programs.zsh.enable = true;
  environment.systemPackages = with pkgs; [
    git
    home-manager
    neovim
    wget
  ];

  nix.settings = {
    experimental-features = [ "nix-command" "flakes" ];
    auto-optimise-store = true;
  };

  # The release this server was first installed with. Don't raise it on a running server.
  # https://nixos.wiki/wiki/FAQ/When_do_I_update_stateVersion
  system.stateVersion = "26.11";
}
