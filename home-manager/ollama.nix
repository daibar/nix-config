# Ollama (local AI models on this computer's GPU), now kept in daibar/barkeep (nix/ollama.nix).
# A machine that wants it imports this file next to home.nix; it expects `unstable` as a module argument.
{ ... }: { imports = [ "${import ./barkeep.nix}/nix/ollama.nix" ]; }
