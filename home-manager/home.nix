# This is your home-manager configuration file
# Use this to configure your home environment (it replaces ~/.config/nixpkgs/home.nix)
{
  inputs,
  lib,
  config,
  pkgs,
  unstable,
  ...
}: {
  # You can import other home-manager modules here
  imports = [
    # If you want to use home-manager modules from other flakes (such as nix-colors):
    # inputs.nix-colors.homeManagerModule

    # You can also split up your configuration and import pieces of it here:
    ./nvim.nix
    ./tmux.nix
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

  # Enable home-manager, zsh and git
  programs.home-manager.enable = true;
  programs.zsh = {
    enable = true;
    plugins = [
      {
        name = "powerlevel10k";
        src = pkgs.zsh-powerlevel10k;
        file = "share/zsh-powerlevel10k/powerlevel10k.zsh-theme";
      }
      {
        name = "powerlevel10k-config";
        src = ./p10k-config;
        file = "p10k.zsh";
      }
      {
        name = "vi-mode";
        src = pkgs.zsh-vi-mode;
        file = "share/zsh-vi-mode/zsh-vi-mode.plugin.zsh";
      }
    ];
    oh-my-zsh = {
      enable = true;
    };
    initExtra = ''
      # Mac Specific, may need adjustment
      [[ -s "/Users/daibar/scripts/gvm" ]] && source "Users/daibar/scripts/gvm"
      export GVM_ROOT=/Users/daibar/.gvm

      export PATH=$PATH:$(go env GOPATH)/bin
      export PATH=$PATH:/Users/daibar/go/bin

      #
      export PATH=/Users/daibar/.nix-profile/bin:$PATH
      export PATH=/Users/daibar/.local/bin:$PATH
      export PATH=/nix/var/nix/profiles/default/bin:$PATH

      #zsh-vi-mode keybindings
      # Bind atuin's own widgets after zsh-vi-mode initializes (it would
      # otherwise clobber them). The widget loads the selection into the
      # buffer, unlike running `atuin search -i` which only prints it.
      zvm_after_init_commands+=(
        "bindkey -M viins '^t' _atuin_search_widget"
        "bindkey -M viins '^r' _atuin_search_widget"
      )

      # format less pager for nice output for programs like pgcli
      export LESS="-SRXF"

      # aliases
      alias bonsai="cbonsai -i -l -t 100"
      alias sqlit-tui='uvx --from sqlit-tui --with redshift-connector sqlit'
    '';
  };

  programs.git = {
    enable = true;
    userName = "daibar";
    userEmail = "dannyaibar@gmail.com";
  };

  # GitHub CLI; also acts as git's credential helper for github.com,
  # so HTTPS clones of private repos use the `gh auth login` token.
  programs.gh = {
    enable = true;
    enableGitCredentialHelper = true;
    settings.git_protocol = "https";
  };

  programs.atuin = {
    enable = true;
    enableZshIntegration = true;
    package = unstable.atuin;
    # Keep default zsh up-arrow history; atuin only on ^r / ^t
    flags = [ "--disable-up-arrow" ];
    settings.enter_accept = false;
  };

  programs.neovim = {
    enable = true;
    package = unstable.neovim-unwrapped;
  };

  # Nicely reload system units when changing configs
  systemd.user.startServices = true;

  # https://nixos.wiki/wiki/FAQ/When_do_I_update_stateVersion
  home.stateVersion = "23.05";
}
