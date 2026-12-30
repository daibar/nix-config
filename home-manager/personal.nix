# Personal tools for the owner's own machines. Never imported by work-mac.nix.
{ ... }: {
  imports = [
    ./gtarot.nix
    ./gdice.nix
    ./codex.nix # Codex CLI and offload: they sign in to personal AI subscriptions
  ];
}
