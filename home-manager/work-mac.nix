# The work Mac: the shared setup only. No games, no personal AI tools, no personal git identity.
# This repo is public, so nothing about work goes in here.
#
# git's name and email live in a file on that Mac that is never committed:
#   git config --file ~/.config/git/work user.name "Your Name"
#   git config --file ~/.config/git/work user.email "you@work.example"
# Until it exists git refuses to commit, instead of guessing or using the personal address.
{ config, pkgs, ... }: {
  imports = [ ./shared.nix ];

  # Change this if the work Mac's account has another name.
  home.username = "daibar";
  home.homeDirectory = "/Users/${config.home.username}";
  home.sessionVariables.EDITOR = "nvim";

  terminal.signInsOff = true; # shell history stays on this Mac
  terminal.gitIdentity = false;
  programs.git = {
    includes = [ { path = "~/.config/git/work"; } ];
    extraConfig.user.useConfigOnly = true;
  };

  # The prompt's font only, not the whole multi-GB nerdfonts bundle.
  home.packages = [ pkgs.meslo-lgs-nf ];

  home.stateVersion = "23.05";
}
