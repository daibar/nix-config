# Barkeep's voice (Chatterbox Turbo reads replies aloud on the graphics card), kept in daibar/barkeep (nix/voice.nix).
# Danny's choice, 2026-12-29. Set up once with `barkeep-voice setup`; switch back to the phone's voices by setting
# enable = false. Imported by open-webui.nix, so flake.nix needn't change.
{ ... }: {
  imports = [ "${import ./barkeep.nix}/nix/voice.nix" ];
  barkeep.voice.enable = true;
  barkeep.voice.tcpPort = 3131; # for Barkeep on Desk, shared on the tailnet only (tailscale serve --tcp 3131)
}
