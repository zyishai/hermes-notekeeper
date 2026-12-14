#!/usr/bin/env bash
# Sets up the services hermes-notekeeper needs on a Linux server with systemd. See --help.
set -euo pipefail

VERSION="0.5.0"
DOWNLOAD_URL="https://raw.githubusercontent.com/zyishai/hermes-notekeeper/v$VERSION/deploy"
SYNC="hermes-notekeeper-sync"
OLD_SYNC="vault-sync"  # its name before 0.5.0
UNITS=(qmd-daemon.service "$SYNC".{service,timer,path})
ENABLED=(qmd-daemon.service "$SYNC".{timer,path})
HOOKS=(pre-commit pre-push)
UNIT_DIR="${DESTDIR:-}/etc/systemd/system"
BIN_DIR="${DESTDIR:-}/usr/local/bin"
ENV_DIR="${DESTDIR:-}/etc"

usage() {
  cat <<'EOF'
Sets up the services hermes-notekeeper needs on a Linux server with systemd:

  - the qmd search daemon, on localhost only
  - a job that keeps the vault clone and its search index up to date
  - git hooks that stop commits and pushes made in the clone by mistake

Usage: install.sh --vault DIR [options]

  --vault DIR         the server's own clone of your vault. It is reset to the
                      repository every few minutes, so never use a folder you edit in
  --key FILE          SSH key that can read the vault repository
                      (default: whatever git already uses for the clone)
  --branch NAME       branch to follow (default: main)
  --collection NAME   name of the vault's qmd collection (default: vault)
  --qmd FILE          the qmd program (default: the one on your PATH)
  --port NUMBER       port for the qmd daemon (default: 8181)
  --user NAME         user the bot runs as (default: the user you are logged in as)
  --gpu               let qmd look for a GPU
  --dry-run           check everything and show what would be installed, then stop
  --yes               don't ask before installing
  --help              show this text

Run it as root. A dry run works without root. Running it again updates the services.
Files it replaces are kept next to the new ones.
EOF
}

say()  { printf '%s\n' "$@"; }
ok()   { printf '  ok    %s\n' "$*"; }
note() { printf '  note  %s\n' "$*"; }
die()  { printf '\nStopped, nothing was installed: %s\n' "$1" >&2; shift; [[ $# == 0 ]] || printf '%s\n' "$@" >&2; exit 1; }

VAULT="" KEY="" BRANCH="main" COLLECTION="vault" QMD="" PORT="8181" RUN_USER="" GPU="" DRY_RUN="" YES=""

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --vault|--key|--branch|--collection|--qmd|--port|--user)
        [[ -n ${2:-} ]] || die "$1 needs a value. See --help."
        case "$1" in
          --vault) VAULT=$2 ;; --key) KEY=$2 ;; --branch) BRANCH=$2 ;; --collection) COLLECTION=$2 ;;
          --qmd) QMD=$2 ;; --port) PORT=$2 ;; --user) RUN_USER=$2 ;;
        esac
        shift 2 ;;
      --gpu) GPU=1; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      --yes) YES=1; shift ;;
      --help|-h) usage; exit 0 ;;
      *) die "unknown option $1. See --help." ;;
    esac
  done
  [[ -n $VAULT ]] || die "tell me where the vault clone is, with --vault DIR. See --help."
  [[ $PORT =~ ^[0-9]{1,5}$ ]] || die "--port must be a number."
}

# Runs a command the way the services will: as the bot's user, with only HOME and PATH set.
as_service() {
  local command=(env -i "HOME=$RUN_HOME" "PATH=$SERVICE_PATH" "$@")
  if [[ $(id -un) == "$RUN_USER" ]]; then "${command[@]}"; else runuser -u "$RUN_USER" -- "${command[@]}"; fi
}

vault_git() { as_service GIT_TERMINAL_PROMPT=0 ${KEY:+"GIT_SSH_COMMAND=$(ssh_command)"} git -C "$VAULT" "$@"; }

ssh_command() { printf 'ssh -i %s -o IdentitiesOnly=yes -o BatchMode=yes' "$KEY"; }

# The values end up in unit files, where spaces, quotes and % have a meaning of their own.
check_plain() {
  [[ $2 =~ ^[A-Za-z0-9._/+-]+$ ]] || die "$1 may only contain letters, digits and . _ / + - but is: $2"
}

full_path() { (cd "$(dirname "$1")" 2>/dev/null && printf '%s/%s\n' "$(pwd -P)" "$(basename "$1")"); }

check_server() {
  [[ $(uname -s) == Linux ]] || die "this script is for Linux servers with systemd."
  local tool
  for tool in systemctl git flock timeout curl hostname; do
    command -v "$tool" >/dev/null || die "$tool is missing. Install it and run this again."
  done
  local me; me=$(id -un)
  [[ $(id -u) == 0 || -n $DRY_RUN ]] || die "only root can install services. Run this as root, or add --dry-run to look first."

  if [[ -z $RUN_USER ]]; then
    RUN_USER=${SUDO_USER:-$me}
    [[ $RUN_USER != root ]] || die "name the user the bot runs as, with --user NAME."
  fi
  id "$RUN_USER" >/dev/null 2>&1 || die "there is no user called $RUN_USER."
  if [[ $RUN_USER == "$me" ]]; then
    RUN_HOME=$HOME
  else
    [[ $(id -u) == 0 ]] || die "only root can check this for another user ($RUN_USER)."
    RUN_HOME=$(getent passwd "$RUN_USER" | cut -d: -f6)
  fi
  RUN_GROUP=$(id -gn "$RUN_USER")
  check_plain "the user name" "$RUN_USER"
  check_plain "the group name" "$RUN_GROUP"
  check_plain "the home folder" "$RUN_HOME"
  ok "the services will run as $RUN_USER"
}

check_qmd() {
  [[ -n $QMD ]] || QMD=$(command -v qmd) || die "qmd was not found." \
    "Install it (npm install -g @tobilu/qmd), or say where it is with --qmd FILE."
  QMD=$(full_path "$QMD") && [[ -x $QMD ]] || die "there is no program at the --qmd path."
  check_plain "the path of qmd" "$QMD"
  SERVICE_PATH="/usr/local/bin:/usr/bin:/bin"
  local program dir
  for program in "$(command -v node || true)" "$QMD"; do
    dir=$(dirname "$program")
    [[ -z $program || ":$SERVICE_PATH:" == *":$dir:"* ]] || SERVICE_PATH="$dir:$SERVICE_PATH"
  done
  check_plain "the folder of node" "${SERVICE_PATH//:/}"

  local version
  version=$(as_service "$QMD" --version 2>&1) || die "qmd doesn't run as a service would run it:" "$version"
  [[ $version =~ ([0-9]+)\.([0-9]+) ]] || die "can't read the qmd version from: $version"
  (( BASH_REMATCH[1] > 2 || (BASH_REMATCH[1] == 2 && BASH_REMATCH[2] >= 9) )) \
    || die "qmd 2.9 or newer is needed, but this is: $version"
  ok "$version"

  if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null && ! systemctl is-active --quiet qmd-daemon.service; then
    die "something else already uses port $PORT." \
      "If it is a qmd daemon you started yourself, stop it. Otherwise pick another port with --port."
  fi
}

check_vault() {
  local given=$VAULT
  VAULT=$(cd "$given" 2>/dev/null && pwd -P) || die "there is no folder $given." "Clone your vault there first."
  check_plain "the vault path" "$VAULT"
  [[ -d $VAULT/.git ]] || die "$VAULT is not a git clone of its own." "Clone your vault there first."
  as_service test -w "$VAULT/.git" || die "$RUN_USER can't write to $VAULT."
  check_plain "the branch name" "$BRANCH"
  if [[ -n $KEY ]]; then
    KEY=$(full_path "$KEY") && as_service test -r "$KEY" || die "$RUN_USER can't read the --key file."
    check_plain "the key path" "$KEY"
  fi

  vault_git fetch --quiet origin "+refs/heads/$BRANCH:refs/remotes/origin/$BRANCH" </dev/null \
    || die "can't fetch the branch $BRANCH of the vault repository." \
      "The service has no password prompt, so the clone needs a key without a passphrase. Pass it with --key FILE."
  ok "the vault repository can be read"

  local changes commits
  changes=$(vault_git status --porcelain)
  commits=$(vault_git log --oneline "origin/$BRANCH..HEAD")
  [[ -z $changes$commits ]] || die "$VAULT holds work that is not in its repository. The sync job would delete it:" \
    "$(head -n 10 <<<"${changes:+$changes$'\n'}$commits")" "" \
    "Push or move that work first. If this is the folder you edit in, make a separate clone for the server."
  ok "the clone holds nothing that isn't in its repository"
}

check_index() {
  local shown
  if ! shown=$(as_service "$QMD" collection show "$COLLECTION" 2>&1); then
    die "qmd has no collection called $COLLECTION. Add the vault to qmd first:" "" \
      "  qmd collection add $VAULT --name $COLLECTION" "" \
      "If your notes are not mostly in English, choose a multilingual embedding model before you go on." \
      "See https://github.com/zyishai/hermes-notekeeper/blob/v$VERSION/docs/INSTALL.md"
  fi
  local indexed
  indexed=$(sed -n 's/^ *Path: *//p' <<<"$shown")
  [[ $(cd "$indexed" 2>/dev/null && pwd -P) == "$VAULT" ]] \
    || die "the qmd collection $COLLECTION is for another folder: ${indexed:-unknown}" "Pick the right one with --collection NAME."
  ok "qmd knows the vault as \"$COLLECTION\""
}

check_memory() {
  local total
  total=$(awk '/^MemTotal:/ {print int($2 / 1024)}' /proc/meminfo 2>/dev/null) || return 0
  [[ -z $total || $total -ge 3500 ]] || note "this server has $total MB of memory. The qmd daemon needs about 2500 MB."
}

get_files() {
  local here="" file
  # Piped into bash, the script is no file, and the current folder must not be mistaken for its own.
  [[ ! -f ${BASH_SOURCE[0]:-} ]] || here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
  mkdir "$WORK/hooks"
  for file in "$SYNC.sh" "${UNITS[@]}" "${HOOKS[@]/#/hooks/}"; do
    if [[ -n $here && -f $here/$SYNC.sh ]]; then
      cp "$here/$file" "$WORK/$file"
    else
      curl --proto '=https' --tlsv1.2 -fsSL "$DOWNLOAD_URL/$file" -o "$WORK/$file" || die "can't download $DOWNLOAD_URL/$file"
    fi
  done
  local ssh=""
  [[ -z $KEY ]] || ssh=$(ssh_command)
  for file in "${UNITS[@]}"; do
    sed -e "s|@USER@|$RUN_USER|g; s|@GROUP@|$RUN_GROUP|g; s|@HOME@|$RUN_HOME|g; s|@PATH@|$SERVICE_PATH|g" \
      -e "s|@VAULT@|$VAULT|g; s|@BRANCH@|$BRANCH|g; s|@QMD@|$QMD|g; s|@PORT@|$PORT|g; s|@GIT_SSH_COMMAND@|$ssh|g" \
      ${GPU:+-e '/QMD_FORCE_CPU/d' -e '/^# No GPU/d'} "$WORK/$file" > "$WORK/filled"
    # Without --key, git keeps using whatever the clone is set up with.
    if [[ -n $KEY ]]; then cat "$WORK/filled"; else sed '/GIT_SSH_COMMAND=/d; /^# Read-only deploy key/d' "$WORK/filled"; fi \
      > "$WORK/$file"
  done
  rm "$WORK/filled"
  chmod -R a+rX "$WORK"
}

# Sets TARGETS to "new name|destination" for every file that has to be written.
make_plan() {
  local file target
  TARGETS=()
  for file in "$SYNC.sh" "${UNITS[@]}"; do
    target="$UNIT_DIR/$file"
    [[ $file != *.sh ]] || target="$BIN_DIR/$file"
    if [[ ! -e $target ]]; then
      say "  add      $target"
    elif cmp -s "$WORK/$file" "$target"; then
      say "  keep     $target"
      continue
    else
      say "  replace  $target (the old one is kept as $(basename "$target").$STAMP.bak)"
    fi
    TARGETS+=("$file|$target")
  done
  find_old_sync
  for target in ${OLD_FILES[@]+"${OLD_FILES[@]}"}; do
    say "  retire   $target (kept as $(basename "$target").$STAMP.bak)"
  done

  NEW_HOOKS=()
  if [[ -n $(vault_git config --get core.hooksPath || true) ]]; then
    note "git hooks are skipped: this clone takes its hooks from another folder (core.hooksPath)"
    return
  fi
  for file in "${HOOKS[@]}"; do
    target="$VAULT/.git/hooks/$file"
    if [[ ! -e $target ]]; then
      say "  add      $target"
      NEW_HOOKS+=("$file")
    elif cmp -s "$WORK/hooks/$file" "$target"; then
      say "  keep     $target"
    elif [[ $(sed -n 2p "$target") == "$(sed -n 2p "$WORK/hooks/$file")" ]]; then
      say "  replace  $target (an older version of this hook)"
      NEW_HOOKS+=("$file")
    else
      note "$target is yours and stays as it is"
    fi
  done
}

# Sets OLD_FILES to the files of a sync job for this vault that still has the old name.
find_old_sync() {
  local target unit="$UNIT_DIR/$OLD_SYNC.service"
  OLD_FILES=()
  grep -qsxF "Environment=VAULT_DIR=$VAULT" "$unit" && grep -qsxF "ExecStart=/usr/local/bin/$OLD_SYNC.sh" "$unit" || return 0
  for target in "$UNIT_DIR/$OLD_SYNC".{service,timer,path} "$BIN_DIR/$OLD_SYNC.sh"; do
    [[ ! -e $target ]] || OLD_FILES+=("$target")
  done
}

# Stops the old sync job and hands your own changes to it over to the new one.
retire_old_sync() {
  [[ ${#OLD_FILES[@]} -gt 0 ]] || return 0
  local target suffix
  for target in "${OLD_FILES[@]}"; do
    [[ $target == *.sh ]] || systemctl disable --quiet --now "$(basename "$target")"
  done
  for target in "${OLD_FILES[@]}"; do mv "$target" "$target.$STAMP.bak"; done
  for suffix in service timer path; do
    move_if_free "$UNIT_DIR/$OLD_SYNC.$suffix.d" "$UNIT_DIR/$SYNC.$suffix.d"
  done
  move_if_free "$ENV_DIR/$OLD_SYNC.env" "$ENV_DIR/$SYNC.env"
}

move_if_free() { [[ ! -e $1 || -e $2 ]] || mv "$1" "$2"; }

confirm() {
  [[ -z $YES ]] || return 0
  # The script itself may be coming in on stdin, so the answer is read from the terminal.
  { : </dev/tty; } 2>/dev/null || die "there is no terminal to ask on. Add --yes to install without asking."
  local answer
  read -r -p "Install this and start the services? [y/N] " answer </dev/tty
  [[ $answer == [yY]* ]] || die "you said no."
}

install_files() {
  local item file target mode
  as_service mkdir -p "$RUN_HOME/.cache/qmd" "$RUN_HOME/.config/qmd" "$VAULT/.git/hooks"
  mkdir -p "$UNIT_DIR" "$BIN_DIR"
  for item in ${TARGETS[@]+"${TARGETS[@]}"}; do
    file=${item%%|*} target=${item#*|} mode=644
    [[ $file != *.sh ]] || mode=755
    [[ ! -e $target ]] || cp -p "$target" "$target.$STAMP.bak"
    install -m "$mode" "$WORK/$file" "$target"
  done
  for file in ${NEW_HOOKS[@]+"${NEW_HOOKS[@]}"}; do
    as_service install -m 755 "$WORK/hooks/$file" "$VAULT/.git/hooks/$file"
  done
}

start_services() {
  say "Starting the services. The first start can take a few minutes while qmd loads its model."
  systemctl daemon-reload
  systemctl enable --quiet "${ENABLED[@]}"
  if ! systemctl restart "${ENABLED[@]}" || ! systemctl start --no-block "$SYNC.service"; then
    say "The files are installed, but a service didn't start. To see why:" "" \
      "  journalctl -u qmd-daemon.service -u $SYNC.service -n 30" >&2
    exit 1
  fi
}

show_next_steps() {
  local daemon=""
  [[ $PORT == 8181 ]] || daemon="
        daemon_url: http://127.0.0.1:$PORT"
  [[ $COLLECTION == vault ]] || daemon="$daemon
        collection: $COLLECTION"
  cat <<EOF

Done. The search index is now being built in the background. On a server without a GPU the first
time can take an hour or more. Until then the bot finds notes by keyword only. To follow it:

  journalctl -fu $SYNC.service      a line with "status":"ok" means it is done

Next, add this to the bot's config.yaml and restart the gateway:

plugins:
  entries:
    hermes-notekeeper:
      settings:
        vault_path: $VAULT
        qmd_bin: $QMD$daemon
EOF
}

main() {
  parse_args "$@"
  WORK=$(mktemp -d)
  trap 'rm -rf "$WORK"' EXIT
  STAMP=$(date +%Y%m%d-%H%M%S)

  say "Checking this server"
  check_server
  check_qmd
  check_vault
  check_index
  check_memory

  say "" && say "Files"
  get_files
  make_plan
  say ""
  if [[ -n $DRY_RUN ]]; then
    local file
    for file in "${UNITS[@]}"; do say "===== $file"; cat "$WORK/$file"; say ""; done
    say "This was a dry run. Nothing was installed."
    return
  fi
  confirm
  install_files
  retire_old_sync
  start_services
  show_next_steps
}

main "$@"
