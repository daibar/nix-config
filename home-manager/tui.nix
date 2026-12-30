{ config, lib, pkgs, unstable, ... }: let
  # sqlit (SQL terminal app) with the Redshift driver, which the packaged one leaves out. Its tests are
  # skipped: nixpkgs already ran them on the same version.
  sqlit = unstable.sqlit-tui.overridePythonAttrs (old: {
    dependencies = old.dependencies ++ [ unstable.python3Packages.redshift-connector ];
    doCheck = false;
  });
in {
  # sqlit and its database drivers add about 0.6 GB, so only Macs get it installed. Elsewhere the `sqlit-tui`
  # alias (terminal.nix) runs it through uvx.
  home.packages = [ unstable.posting ] ++ lib.optional pkgs.stdenv.isDarwin sqlit;

  xdg.configFile = {
    "posting/themes/tokyo-night.yaml".source = ./tui/posting-tokyo-night.yaml;
    "posting/config.yaml".text = ''
      theme: tokyo-night
      theme_directory: ${config.xdg.configHome}/posting/themes
    '';

    # sqlit itself writes settings.json (selected theme, custom_themes), so
    # only the theme file is managed here.
    "sqlit/themes/Tokyo Night 2.json".source = ./tui/sqlit-tokyo-night-2.json;
  };

  # sqlit only loads custom themes listed under custom_themes in settings.json
  # (it doesn't scan themes/). Merge ours in, keeping whatever else sqlit saved.
  home.activation.sqlitTheme = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    settings="${config.xdg.configHome}/sqlit/settings.json"
    [ -s "$settings" ] || echo '{}' > "$settings"
    tmp="$(mktemp)"
    ${pkgs.jq}/bin/jq '.theme = "Tokyo Night 2"
      | .custom_themes = ((.custom_themes // []) + ["Tokyo Night 2"] | unique)' \
      "$settings" > "$tmp"
    $DRY_RUN_CMD mv "$tmp" "$settings"
  '';

  home.file.".visidatarc".source = ./tui/visidatarc;
}
