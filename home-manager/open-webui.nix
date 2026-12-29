# Open WebUI (chat page for the local models, sandboxed, with Kagi web search), now kept in daibar/barkeep
# (nix/open-webui.nix, nix/open-webui/sandbox.py). A machine that wants it imports this file next to
# ollama.nix; it expects `unstable` as a module argument.
{ ... }: { imports = [ "${import ./barkeep.nix}/nix/open-webui.nix" ./quarantine.nix ./voice.nix ]; }
