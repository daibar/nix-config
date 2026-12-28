# This is your home-manager configuration file
# Use this to configure your home environment (it replaces ~/.config/nixpkgs/home.nix)
{
  inputs,
  lib,
  config,
  pkgs,
  options,
  unstable,
  ...
}: {
  # You can import other home-manager modules here
  imports = [
    # If you want to use home-manager modules from other flakes (such as nix-colors):
    # inputs.nix-colors.homeManagerModule

    # You can also split up your configuration and import pieces of it here:
    ./terminal.nix
    ./tui.nix
    ./gtarot.nix
    ./gdice.nix
    ./codex.nix
  ];

  nixpkgs = {
    # You can add overlays here
    overlays = [
      # If you want to use overlays exported from other flakes:
      # neovim-nightly-overlay.overlays.default

      # Or define it inline, for example:
      # (final: prev: {
      #   hi = final.hello.overrideAttrs (oldAttrs: {
      #     patches = [ ./change-hello-to-hi.patch ];
      #   });
      # })
    ];
    # Configure your nixpkgs instance
    config = {
      # Disable if you don't want unfree packages
      allowUnfree = true;
      # Workaround for https://github.com/nix-community/home-manager/issues/2942
      allowUnfreePredicate = _: true;
    };
  };

  # TODO: Set your username and home directory
  home = {
    username = "daibar";
    # linux
#   homeDirectory = "/home/daibar";
    # macos
    homeDirectory = "/Users/daibar";
    sessionVariables = {
      EDITOR = "nvim";
      # UTF-8 everywhere: zsh-vi-mode regexes throw
      # "illegal byte sequence" on non-ASCII terminal bytes otherwise
      LANG = "en_US.UTF-8";
      LC_CTYPE = "en_US.UTF-8";
    };
  };

  # Add stuff for your user as you see fit:
  home.packages = with pkgs;
    [
      neofetch
      nerdfonts
      ripgrep
      fd # telescope find_files uses it when available
      cbonsai
      unstable.visidata
      unstable.uv
      unstable.go
      unstable.screen # 5.x: 4.x drops 24-bit color escapes
    ];

  fonts.fontconfig.enable = true;

  # Default TERM=screen is 8 colors; enable 256 and truecolor passthrough.
  # Scrollback: screen keeps only 100 lines by default and switches Alacritty
  # to its alternate screen, so the mouse wheel has nothing to scroll.
  # ti@:te@ skips that switch so output lands in the outer scrollback (tmux*
  # when nested in tmux, xterm* for bare Alacritty);
  # defscrollback sizes copy mode (C-a [); altscreen keeps nvim/less out of it.
  home.file.".screenrc".text = ''
    term screen-256color
    truecolor on
    defscrollback 50000
    termcapinfo xterm*|tmux*|screen* ti@:te@
    altscreen on
  '';

  # Enable flakes in ~/.config/nix/nix.conf so `home-manager switch --flake`
  # works without --extra-experimental-features.
  nix.package = pkgs.nix;
  nix.settings.experimental-features = [ "nix-command" "flakes" ];

  # Enable home-manager; the terminal setup (zsh, git, gh, atuin, neovim,
  # nvim, tmux) comes from ./terminal.nix.
  programs.home-manager.enable = true;

  programs.zsh = let
    # initExtra (home-manager 23.05) was renamed to initContent (24.11+);
    # use whichever this home-manager declares.
    zshInit = if options ? programs.zsh.initContent then "initContent" else "initExtra";
  in {
    # Before the shared terminal.nix block, as it was before the split, so
    # the PATH order is unchanged.
    ${zshInit} = lib.mkOrder 900 (lib.optionalString pkgs.stdenv.isDarwin ''
      # Mac Specific, may need adjustment
      [[ -s "/Users/daibar/scripts/gvm" ]] && source "Users/daibar/scripts/gvm"
      export GVM_ROOT=/Users/daibar/.gvm

      export PATH=$PATH:$(go env GOPATH)/bin
      export PATH=$PATH:/Users/daibar/go/bin

      #
      export PATH=/Users/daibar/.nix-profile/bin:$PATH
      export PATH=/Users/daibar/.local/bin:$PATH
    '');
  };

  # Nicely reload system units when changing configs
  systemd.user.startServices = true;

  # https://nixos.wiki/wiki/FAQ/When_do_I_update_stateVersion
  home.stateVersion = "23.05";
}
