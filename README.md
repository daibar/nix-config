# Nix Configuration

## Project Structure
* home-manager:
    * home.nix
    * etc...
* flake.lock
* flake.nix
* nixos:
   * configuration.nix
   * hardware-configuration.nix (this can/should be generated and copied over for specific server)
   * networking.nix

## Install on Digital Ocean Droplot or other VM
https://github.com/elitak/nixos-infect

Check distro/version for compatibility

1) Setup ssh access with root
2) `> export doNetConf=y`
3) `> curl https://raw.githubusercontent.com/elitak/nixos-infect/master/nixos-infect | NIX_CHANNEL=nixos-22.11 bash -x`
note: ignore warnings about script not supported being run 
4) Clone nix-config git repo in root home
5) Copy `hardware-configuration.nix` and `networking.nix` to target nix-config for consistency
note: you may need to generate `hardware-configuration.nix` again with the `nixos-generate-config` command.
delete the old file if necessary.


6) Build or rebuild after making changes
`$ sudo nixos-rebuild switch --flake .#{hostname}`
note: unsure why network-addresses-eth0.service may fail.  just run it again

7) Copy nix-config to new user home directory
`$ cp -r nix-config /home/daibar/`

8) Set password for newly created users from root or sudo
`$ passwd {username}`

9) Log into target user (i.e. daibar)
`$ su - daibar`

10) Follow Home Manager instructions

## Home Manager
1) Navigate to `~/nix-config`
2) Update `flake.nix` and `home-manager/home.nix` as directed in comments
3) Run the following commands while in nixos-config folder:
`$ home-manager --flake . switch`
or
`$ home-manager switch --flake .#{username}@{hostname}`
note: use -b backup flag as necessary
4) Set zsh as default shell:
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

## Tips:
Always commit your changes before using switch.  If you have uncommitted changes they won't be found during install!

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
