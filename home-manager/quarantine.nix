# Download quarantine (fetch, unpack and scan in a sandbox; release only when asked; Barkeep can start downloads
# through its "Save to quarantine" tool), kept in daibar/barkeep (nix/quarantine.nix). Plan:
# https://artifacts.dannyai.bar/barkeep-quarantine/. Imported by open-webui.nix, so flake.nix needn't change.
{ ... }: {
  imports = [ "${import ./barkeep.nix}/nix/quarantine.nix" ];
  barkeep.quarantine.releaseDir = "/mnt/c/Users/mrdba/Downloads/Quarantine released";
  # Read-only viewer for released files on 127.0.0.1:8095; Tailscale on Windows serves it to the tailnet only.
  barkeep.quarantine.viewer.enable = true;
  # Barkeep on Desk asks for downloads over the tailnet (Danny, 2026-12-30: "agreed on shared token"): 127.0.0.1:3129,
  # served to the tailnet by Tailscale on Windows (`tailscale serve --bg --tcp 3129 tcp://127.0.0.1:3129`). The token
  # (Bitwarden agent-ops barkeep.quarantine-token) is in ~/.config/barkeep/quarantine-token, mode 600.
  barkeep.quarantine.tailnet.port = 3129;
}
