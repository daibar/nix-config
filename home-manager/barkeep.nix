# Barkeep (private repo daibar/barkeep): the local chat (Ollama + sandboxed Open WebUI + Kagi search) and,
# later, the rest of Danny's self-hosted assistant. Fetched at a pinned commit with git, so it works with the
# desktop's own flake.nix as it is (no new flake input). To update: set rev to the new commit on main.
builtins.fetchGit {
  url = "https://github.com/daibar/barkeep";
  ref = "main";
  rev = "d33ba4e5d4d557e162d5caba81790e3e2cce8f00";
}
