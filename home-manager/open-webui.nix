# Open WebUI (chat page for the local models, sandboxed, with Kagi web search), now kept in daibar/barkeep
# (nix/open-webui.nix, nix/open-webui/sandbox.py). A machine that wants it imports this file next to
# ollama.nix; it expects `unstable` as a module argument.
{ ... }: {
  imports = [ "${import ./barkeep.nix}/nix/open-webui.nix" ./quarantine.nix ./voice.nix ./stt.nix ];
  # Barkeep's web app runs on Desk now (barkeep.dannyai.bar, repo daibar/desk). Danny switched this copy off on
  # 2026-12-30; Ollama and the voice stay on for Desk. The old data in ~/.local/share/open-webui is kept.
  barkeep.webui.enable = false;
}
