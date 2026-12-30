# The owner's own machines: the shared setup plus the personal tools. agent-box and term-box import this
# file directly. The work Mac uses work-mac.nix instead, so anything it shouldn't get goes here or in
# personal.nix, never in shared.nix.
#
# This is your home-manager configuration file
# Use this to configure your home environment (it replaces ~/.config/nixpkgs/home.nix)
{ pkgs, ... }: {
  # You can import other home-manager modules here
  imports = [
    # If you want to use home-manager modules from other flakes (such as nix-colors):
    # inputs.nix-colors.homeManagerModule

    # You can also split up your configuration and import pieces of it here:
    ./shared.nix
    ./personal.nix
  ];

  # TODO: Set your username and home directory
  home = {
    username = "daibar";
    # linux
#   homeDirectory = "/home/daibar";
    # macos
    homeDirectory = "/Users/daibar";
    sessionVariables = {
      EDITOR = "nvim";
    };
  };

  # Only for these machines; packages every machine gets are in shared.nix.
  home.packages = with pkgs; [
    neofetch
    nerdfonts
  ];

  # https://nixos.wiki/wiki/FAQ/When_do_I_update_stateVersion
  home.stateVersion = "23.05";
}
