# The terminal setup as one importable module: zsh (powerlevel10k, vi-mode,
# oh-my-zsh, atuin bindings), git, gh, atuin, neovim, plus the nvim and tmux
# configs. Used by home.nix on the owner's machines and imported directly by
# the NixOS Desk machines for their `desk` user.
#
# Portable across home-manager 23.05 (owner's machines) and 26.11 (Desk):
# option renames are picked at evaluate time with `options ? ...` tests.
# Importers must pass `unstable` (module args ignore defaults); Desk passes
# its own pkgs.
{ config, lib, pkgs, options, unstable, ... }:

let
  cfg = config.terminal;

  # zsh: initExtra (23.05) was renamed to initContent (24.11+). Use the new
  # name when it exists so neither version warns.
  zshInit = if options ? programs.zsh.initContent then "initContent" else "initExtra";

  # git: userName/userEmail (23.05) were folded into settings.user.* (24.05+).
  gitIdentity =
    if options ? programs.git.settings then {
      settings.user.name = "daibar";
      settings.user.email = "dannyaibar@gmail.com";
    } else {
      userName = "daibar";
      userEmail = "dannyaibar@gmail.com";
    };

  # gh: enableGitCredentialHelper (23.05) became gitCredentialHelper.enable
  # (24.11+). The helper is `gh auth git-credential`, which only returns a
  # token after `gh auth login` has run on that machine — enabling it here
  # writes no tokens, keys or hosts files.
  ghCredentialHelper =
    if options ? programs.gh.gitCredentialHelper then {
      gitCredentialHelper.enable = true;
    } else {
      enableGitCredentialHelper = true;
    };
in {
  imports = [
    ./nvim.nix
    ./tmux.nix
  ];

  options.terminal = {
    signInsOff = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = ''
        Keep account sign-ins off until the owner signs in on that machine.
        When true, atuin's auto_sync is disabled and the sync address is left
        at its default, so atuin stays local-only until `atuin login` /
        `atuin sync` are run by hand.
      '';
    };

    gitIdentity = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Commit with the owner's personal name and email. The work Mac turns
        this off and sets its own in a local file (work-mac.nix).
      '';
    };

    nvimLiveLink = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Link nvim's config straight to the nix-config checkout (out of the
        nix store) so lazy.nvim can write lazy-lock.json and init.lua edits
        apply without a switch. Disable on machines without the checkout to
        use the store copy instead.
      '';
    };
  };

  config = {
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
    } // {
      # Shared init: atuin ^r/^t bindings, LESS, aliases, nix profile PATH.
      # Mac-only lines (gvm, /Users/daibar paths, go PATH) live in home.nix.
      ${zshInit} = ''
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
    } // lib.optionalAttrs cfg.gitIdentity gitIdentity;

    # GitHub CLI; also acts as git's credential helper for github.com,
    # so HTTPS clones of private repos use the `gh auth login` token.
    programs.gh = {
      enable = true;
      settings.git_protocol = "https";
    } // ghCredentialHelper;

    programs.atuin = {
      enable = true;
      enableZshIntegration = true;
      package = unstable.atuin;
      # Keep default zsh up-arrow history; atuin only on ^r / ^t
      flags = [ "--disable-up-arrow" ];
      settings = {
        enter_accept = false;
      } // lib.optionalAttrs cfg.signInsOff {
        # Stay local-only until the owner signs in on this machine.
        auto_sync = false;
      };
    };

    programs.neovim = {
      enable = true;
      package = unstable.neovim-unwrapped;
    };
  };
}
