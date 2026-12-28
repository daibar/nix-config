# Download quarantine (fetch, unpack and scan in a sandbox; release only when asked; Barkeep can start downloads
# through its "Save to quarantine" tool), kept in daibar/barkeep (nix/quarantine.nix). Plan:
# https://artifacts.dannyai.bar/barkeep-quarantine/. Imported by open-webui.nix, so flake.nix needn't change.
{ ... }: {
  imports = [ "${import ./barkeep.nix}/nix/quarantine.nix" ];
  barkeep.quarantine.releaseDir = "/mnt/c/Users/mrdba/Downloads/Quarantine released";
}
