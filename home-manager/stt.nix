# Barkeep speech-to-text on this PC for Barkeep on Desk (Whisper on the processor, sandboxed), kept in daibar/barkeep
# (nix/stt.nix). Danny, 2026-12-30: "Build both PRs" after Desk's own Whisper took 17-51 s a clip. Tailscale on
# Windows serves 127.0.0.1:3132 to the tailnet (`tailscale serve --bg --tcp 3132 tcp://127.0.0.1:3132`).
# Imported by open-webui.nix, so flake.nix needn't change.
{ ... }: {
  imports = [ "${import ./barkeep.nix}/nix/stt.nix" ];
  barkeep.stt = {
    enable = true;
    # Whisper base.en, pinned in barkeep (nix/stt-models.nix): ~0.5 s a clip instead of ~3 s for small
    # (Danny, 2026-12-30: "Build fixes 1 to 3").
    tcpPort = 3132;
  };
}
