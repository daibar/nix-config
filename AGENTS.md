# nix-config

Home-manager and NixOS config. This repo is **public**: no secrets, private hostnames or personal details.

- `home-manager/home.nix` is the entry point for the owner's machines: `shared.nix` (every machine) plus
  `personal.nix` (games, Codex, `offload`). Each tool with real config has its own file next to it.
- `home-manager/work-mac.nix` is the work Mac: `shared.nix` only. Personal tools never go in `shared.nix`, and nothing
  about work (names, addresses, repos) goes anywhere in this repo.
- It's written for the Mac (`daibar@mac`). Other machines import `home.nix` directly from their own
  flake and pass only `pkgs` and `unstable`, so modules can't rely on `inputs`; see `gdice.nix`.
- `nixpkgs` is pinned to 23.05. Take newer packages from `unstable`. Don't bump pins as a side effect.
- Flakes only see files git knows about: `git add` new files before building.
- Merging here changes no machine. Each one picks it up when its own lock or checkout is updated.

## Working here

- House rules: `AGENTS.md` in the owner's private `agent-ops` repository. Read them first if you can.
- Work on a branch and open a pull request. Don't merge without the owner's say-so.
- Before committing, check that the config still evaluates.
- Claude low: from 80% of Claude's 5-hour or weekly limit, Claude does only critical tasks and tells the owner; other work goes to an agent allowed to see it, or waits.
  On agent-box, `lowstate.py` in the dashboard repo's `usage/` shows the state; elsewhere use `/usage`.

## Two agents, one set of instructions

Claude Code and Codex both work in this repo. This file is for both; `CLAUDE.md` only points here.

`offload "task"` hands a self-contained job to Codex and prints the answer. It's read-only unless you
pass `-w`; `-m MODEL` picks a lighter model for routine jobs. Good for a second opinion, a wide search
or a mechanical edit. Give it all the context it needs, treat the result as unreviewed work, and read
the diff before committing. If you are Codex, don't call it.
