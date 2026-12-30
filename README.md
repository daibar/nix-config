# Nix Configuration

## Project Structure
* `flake.nix`, `flake.lock`: the profiles below and the pinned versions
* `home-manager/`:
    * `shared.nix`: what every machine gets (terminal, data tools, a few packages)
    * `personal.nix`: games, Codex and `offload`, for the owner's own machines only
    * `home.nix`: the owner's machines, `shared.nix` plus `personal.nix`
    * `work-mac.nix`: the work Mac, `shared.nix` only
    * `terminal.nix` (zsh, git, gh, atuin, Neovim, tmux) and `tui.nix` (posting, sqlit, visidata), both part of `shared.nix`
    * one file per tool for the rest. `kimi.nix`, `opencode.nix`, `ollama.nix` and `open-webui.nix` are optional: a Linux
      machine that wants one imports it next to `home.nix`
* `nixos/`: an old server config, see the warning under [Install on a server](#install-on-a-server)
* `tests/`: tests for `offload` and the sandboxes

### Which machine uses what
| Machine | Uses | How it's installed |
| --- | --- | --- |
| Personal Mac | `daibar@mac` (`home.nix`) | from this repo, see [Home Manager](#home-manager) |
| Work Mac | `daibar@work-mac` (`work-mac.nix`) | from this repo, see [Work Mac](#work-mac) |
| WSL desktop | `home.nix` plus the optional files it wants | from its own copy of this repo, where its profile is kept |
| agent-box, term-box | `home.nix`, plus their own additions | from their own repos, which import it |
| Desk machines | `terminal.nix` only | from their own repo, which imports it |

Merging here changes no machine. Each one changes when it's switched, or when its own lock file is updated.

## Home Manager
For the work Mac, follow [Work Mac](#work-mac) instead. The Linux machines have their own setup, see the table above.

1) Clone this repo to `~/nix-config` (Neovim's config links to that folder) and go there
2) Switch to the machine's profile:
`$ home-manager switch -b backup --flake .#daibar@mac`
`-b backup` keeps a copy of any file it would replace.
The first time, `home-manager` isn't installed yet, so run it through Nix:
`$ nix --extra-experimental-features "nix-command flakes" run github:nix-community/home-manager/release-23.05 -- switch -b backup --flake .#daibar@mac`
3) Set zsh as default shell:
`$ chsh -s $(which zsh)`

## Work Mac
`daibar@work-mac` installs the shared setup only: terminal, Neovim, tmux and the data tools (sqlit, visidata, posting). No games, no Codex or
`offload`, no personal git address, and shell history isn't synced.

1) Clone this repo to `~/nix-config`. If the Mac's account isn't `daibar`, change `home.username` in
`home-manager/work-mac.nix`
2) Set the work name and email. They stay in a file on that Mac, never in this public repo:
`$ git config --file ~/.config/git/work user.name "Your Name"`
`$ git config --file ~/.config/git/work user.email "you@work.example"`
3) `$ home-manager switch -b backup --flake .#daibar@work-mac`
The first time, use the longer command under [Home Manager](#home-manager), with this profile's name.

## Tips:
Always commit your changes before using switch.  If you have uncommitted changes they won't be found during install!

## Install on a server
> [!WARNING]
> **Don't put the config in `nixos/` on a server as it is.** It allows root login and password login over SSH, and creates
> the user `daibar` with the password `password`, which anyone can read here. If a server was ever installed from it,
> run `passwd daibar` there and turn off password login.
>
> It's also from one old server: `networking.nix` and `hardware-configuration.nix` hold that machine's settings, and
> it's pinned to NixOS 23.05, which no longer gets security updates. Newer servers have their own repos.

If you do want to start from it, for a DigitalOcean droplet or another VM, using
[nixos-infect](https://github.com/elitak/nixos-infect) (check there that your distro is supported):

1) Set up SSH access as root, with a key
2) Turn the server into NixOS. Use the same release as `nixpkgs` in `flake.nix`, or move both to a supported one:
`# export doNetConf=y`
`# curl https://raw.githubusercontent.com/elitak/nixos-infect/master/nixos-infect | NIX_CHANNEL=nixos-23.05 bash -x`
3) Clone this repo on the server (`nix-shell -p git` if git is missing, and stay in that shell), then replace `nixos/hardware-configuration.nix` and `nixos/networking.nix` with the ones
in `/etc/nixos`. If the first is missing, `nixos-generate-config` makes it
4) **Before the first build**, edit `nixos/configuration.nix`:
    * put your SSH public key in `openssh.authorizedKeys.keys`, or you'll be locked out
    * remove `initialPassword`
    * set `PermitRootLogin = "no"` and `PasswordAuthentication = false`
    * set `networking.hostName`
5) Build it. The profile is called `home`:
`# nixos-rebuild switch --flake .#home`
If `network-addresses-eth0.service` fails, run it again
6) Set the user's password, which `sudo` needs: `# passwd daibar`
7) Check in a second terminal that you can sign in as `daibar` with your key before you close the root session

## Offload jobs

`offload "TASK"` uses Kimi first in a `kimi_projects` folder (the owner's games, Curio and Desk), and Codex
everywhere else or when Kimi can't take the job. It opens the project read-only by default. Use
`-w` to allow edits, `-C DIR` to select the working directory, and `-m MODEL`
to select a model. Pass `-` in place of the task to keep its text out of the
initial process arguments.

```sh
offload --limits
offload -w --to auto --check 'make test' --handoff - < brief.md
offload jobs
offload handoff JOB_ID --to kimi
```

Configure tool choice and buffers in `~/.config/offload/config.json`. All
thresholds are percentages. Each Kimi project entry must be the project root.
Omit `kimi_projects` to keep Kimi disabled in every project.

```json
{
  "preferred": "codex",
  "auto_handoff": false,
  "kimi_first": true,
  "kimi_projects": [],
  "buffers": {
    "codex": {"5h": 80, "weekly": 85, "stop": 95},
    "kimi": {"5h": 80, "weekly": 85, "monthly": 80, "stop": 95}
  }
}
```

Kimi jobs use K3.2 Flash (`k3.2-flash`) unless `--model` says otherwise. When Kimi is at its buffer, DeepSeek can start
jobs in Kimi's folders until a set time: `"deepseek": {"overflow": true, "start_until": "2027-01-18T20:00:00+00:00"}`.
It keeps the same sandbox, folders and balance floor; after that time, or without the setting, Codex takes those jobs.

Use `--short` for a Kimi job or handoff when its quota is unknown. The agent
gets five minutes. `--check` can trigger up to three repair attempts. It
runs on the host, except for a project that Kimi worked on in this job or the one before a handoff: there it
runs in Kimi's sandbox. Kimi requires the exact listed directory, including
when a job is handed off. `--handoff` permits one automatic switch at a quota
cutoff. Set `"auto_handoff": true` to enable it by default and let an implicit
Codex start fall back to Kimi at the Codex buffer. `--no-handoff` opts out for
one job. **Kimi first** (`"kimi_first": true`, the default): a job that offload picks the tool for
(no `--to`, no `-m`) and that runs in a `kimi_projects` folder goes to Kimi first and to Codex only if
Kimi can't take it (its limit, or no sign-in). Other folders stay on Codex. Set `"kimi_first": false`
for the older behaviour below. **Codex pace:** when Codex's weekly use runs more than 5 points
ahead of the share of the week gone (on course to run out before the reset), a job that offload
picks the tool for (no `--to`, no `-m`) and that runs in a `kimi_projects` folder goes to Kimi
first and to Codex only if Kimi can't take it. Kimi's own limits and folder list still apply, and
other folders stay on Codex. `offload --limits` shows the pace. Set `"pace_routing": false` to turn
it off. `--to codex` keeps the start on Codex. `offload jobs` shows jobs
waiting for Codex. Use `--yes` on a manual handoff to accept worktree drift shown by the command.
State and logs live under `~/.local/state/offload`. Drift checks cover tracked
and unignored files and the Git index.

Run the offline stand-in tests with
`python3 -m unittest discover -s tests`.

### Sharing job notes

Notes live in a private bucket (DigitalOcean Space `daibar-job-notes`, nyc3), one short page per job
at `<prefix>/jobs/<date>-<job>.md`. A git branch can keep a backup copy:

```json
"notes": {
  "endpoint": "https://nyc3.digitaloceanspaces.com",
  "bucket": "daibar-job-notes",
  "prefix": "offload",
  "key_id_secret": "offload.job-notes-key-id",
  "key_secret_secret": "offload.job-notes-key-secret",
  "backup": {"repo": "~/code/notes", "branch": "job-notes"}
}
```

The key is read with `secret NAME` (Bitwarden, agent-ops) when notes are written or read; it can only
reach that bucket. The runner publishes job metadata and up to 8 KB of filtered progress in the
background. Keep progress to summary prose. The bucket copy is the main one: if it fails the job
says so, while a failed backup only prints a warning. `offload jobs --notes` lists the newest 20
entries from the bucket.

The older form, `"notes": {"repo": "/path/to/local/clone", "branch": "job-notes"}`, still works
and keeps notes only in git. Use a separate clone with an `origin` and a branch other than its
remote default.

### Moving a job to another machine

Sync is opt-in. Add this `sync` object to `~/.config/offload/config.json` on
both machines. Use a private bucket, a dedicated nonempty prefix, and names
that your local `secret NAME` command resolves.

```json
{
  "sync": {
    "endpoint": "https://s3.example.invalid",
    "bucket": "BUCKET_NAME",
    "prefix": "PREFIX_NAME",
    "key_id_secret": "ACCESS_ID_SECRET_NAME",
    "key_secret_secret": "ACCESS_KEY_SECRET_NAME"
  }
}
```

```sh
offload jobs --remote
offload pull JOB_ID -C CLONE_DIR
offload pull JOB_ID -C CLONE_DIR --yes
offload handoff JOB_ID --to kimi
```

Use the clone root with the same origin URL and base commit. The second pull
requires a clean tree. Running snapshots can be pulled with `--yes` once
their last copy is over 30 minutes old. Host check commands stay local.
Sync copies notes and eligible changes, skipping logs, ignored paths,
secret-looking filenames, links, and oversized files. Keep sensitive
content out of notes and patches.

The endpoint must support path-style SigV4 requests. Nonregional endpoints
use `us-east-1`. Final copies, remote listing, and pull can prune job objects older than
30 days through a shared daily marker under the prefix. The marker uses
conditional PUT, and pruning requires delete permission within that prefix.
