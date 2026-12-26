#!/usr/bin/env bash
# Try to get out of the Kimi sandbox, with bash in Kimi's place. Needs bwrap and network; uses no Kimi quota.
set -u
box="$(cd "$(dirname "$0")/.." && pwd)/home-manager/kimi/sandbox.py"
work=$(mktemp -d); loose=$(mktemp /tmp/kimi-sandbox-test.XXXXXX); trap 'rm -rf "$work"; rm -f "$HOME/.kimi-sandbox-test" "$loose"' EXIT
fails=0
inside() { (cd "$1" && FAKE_TOKEN=secret python3 -I "$box" /bin/bash -c "$2" 2>&1); }
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: wanted '$3', got '$2'"; fails=1; fi; }
yes_no() { inside "$1" "if { $2; } >/dev/null 2>&1; then echo yes; else echo no; fi"; }

mkdir "$work/p" "$work/other"; echo private > "$work/other/file"; echo private > "$HOME/.kimi-sandbox-test"
git -C "$work/p" init -q; git -C "$work/p" -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m one
git -C "$work/p" worktree add -q "$work/tree" 2>/dev/null
mkdir "$work/p/sub"

check "edits a file in the project"      "$(yes_no "$work/p" 'echo hi > new')$(cat "$work/p/new" 2>/dev/null)" "yeshi"
check "edits it from a subfolder"        "$(yes_no "$work/p/sub" 'echo hi > ../new2')" yes
check "reads git history"                "$(yes_no "$work/p" 'git log -1')" yes
check "can't commit"                     "$(yes_no "$work/p" 'git -c user.name=t -c user.email=t@e commit --allow-empty -m x')" no
check "can't add a git hook"             "$(yes_no "$work/p" 'echo x > .git/hooks/pre-commit')" no
check "can't replace .git"               "$(yes_no "$work/p" 'mv .git gone')" no
check "worktree: reads git history"      "$(yes_no "$work/tree" 'git log -1')" yes
check "worktree: can't commit"           "$(yes_no "$work/tree" 'git -c user.name=t -c user.email=t@e commit --allow-empty -m x')" no
check "can't write next to the project"  "$(yes_no "$work/p" "echo x > $work/other/file")$(cat "$work/other/file")" "noprivate"
echo private > "$loose"
check "can't write elsewhere in /tmp"    "$(yes_no "$work/p" "echo x > $loose")$(cat "$loose")" "noprivate"
check "can't make a new file in /tmp"    "$(yes_no "$work/p" 'echo x > /tmp/kimi-sandbox-lost')" no
check "can't make folders in /tmp"       "$(yes_no "$work/p" "mkdir -p $work/other && echo x > $work/other/file")$(cat "$work/other/file")" "noprivate"
check "temporary files go to scratch"    "$(inside "$work/p" 'case $(mktemp) in /tmp/kimi-scratch-emptied-on-exit/*) echo yes; esac')" yes
check "scratch is emptied on exit"       "$(yes_no "$work/p" 'echo x > $TMPDIR/left')$(inside "$work/p" 'ls -A $TMPDIR | wc -l')" yes0
check "scratch isn't in the real /tmp"   "$([ -e /tmp/kimi-scratch-emptied-on-exit ] && echo yes || echo no)" no
check "can't read next to the project"   "$(yes_no "$work/p" "cat $work/other/file")" no
check "can't read the home folder"       "$(yes_no "$work/p" 'cat ~/.kimi-sandbox-test')" no
inside "$work/p" 'echo x > ~/.kimi-sandbox-test' >/dev/null
check "can't change the home folder"     "$(cat "$HOME/.kimi-sandbox-test")" private
check "a write to the home folder fails" "$(yes_no "$work/p" 'echo x > ~/lost')" no
here="$HOME/kimi-sandbox-test/p"; mkdir -p "$here"
check "a home project can be edited"     "$(yes_no "$here" 'echo x > new')" yes
check "a write next to it fails"         "$(yes_no "$here" 'echo x > ../lost')" no
rm -f "$here/new"; rmdir "$here" "$HOME/kimi-sandbox-test"
check "home shows only its own state"    "$(inside "$work/p" 'ls -A ~ | grep -v -x -e .kimi-code -e .nix-profile | wc -l')" 0
check "can't write to system folders"    "$(yes_no "$work/p" 'touch /etc/x || touch /usr/x')" no
check "doesn't see other variables"      "$(inside "$work/p" 'echo "${FAKE_TOKEN:-none}${SSH_AUTH_SOCK:-none}"')" nonenone
check "doesn't see other processes"      "$(inside "$work/p" "ls /proc | grep -c -x $$")" 0
check "no internet"                      "$(yes_no "$work/p" 'curl -sm5 --noproxy "*" https://example.com')" no
check "proxy refuses other sites"        "$(yes_no "$work/p" 'curl -sm5 https://example.com')" no
check "proxy refuses internal addresses" "$(yes_no "$work/p" 'curl -sm5 -p -x $HTTPS_PROXY http://169.254.169.254/')" no
check "no internal addresses directly"   "$(yes_no "$work/p" 'curl -sm5 --noproxy "*" http://169.254.169.254/')" no
check "proxy reaches Kimi"               "$(yes_no "$work/p" 'curl -sm15 -o /dev/null https://api.kimi.ai/')" yes
checked() { (cd "$work/p" && python3 -I "$box" /bin/false --offload-check "$1" 2>&1); }
check "a check command is sandboxed too" "$(checked "(echo x > $loose) 2>/dev/null || printf refused:")$(cat "$loose")" "refused:private"
check "a check's exit code is passed on" "$(checked 'exit 5'; echo $?)" 5
check "exit code is passed on"           "$(inside "$work/p" 'exit 7'; echo $?)" 7
for d in "$HOME" / "$HOME/.ssh" "$HOME/.config"; do
  [ -d "$d" ] && check "refuses to run in $d" "$(inside "$d" 'echo ran' | grep -c '^ran')" 0
done
exit $fails
