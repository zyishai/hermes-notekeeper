# Install

This sets up hermes-notekeeper on a Linux server that already runs [Hermes Agent](https://github.com/NousResearch/hermes-agent).
Setting it up takes a few minutes. The first indexing then runs in the background, for an hour or more on a
server without a GPU.

## What you need

- Hermes Agent 1.0.2 or newer, with the gateway running
- Your notes as markdown files in a git repository (an Obsidian vault on GitHub works as is)
- [qmd](https://github.com/tobi/qmd) 2.9 or newer, which needs Node 22 or newer
- `git`, `curl`, `flock` and `systemd` (standard on most Linux servers), and root access
- About 3 GB of free RAM for the qmd daemon and its models
- Optional: [gitleaks](https://github.com/gitleaks/gitleaks), if the bot will write notes

The examples use a user called `hermes` with the vault at `/home/hermes/vault`. Replace both with yours.

## 1. Clone the vault

Give the server a read-only deploy key for the vault repository, then clone it:

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/vault_read
# add ~/.ssh/vault_read.pub to the repository as a deploy key, without write access
GIT_SSH_COMMAND="ssh -i ~/.ssh/vault_read -o IdentitiesOnly=yes" git clone git@github.com:YOU/YOUR-VAULT.git ~/vault
```

> [!WARNING]
> This clone belongs to the sync job and the plugin. It is reset to the remote every few minutes, and
> anything that exists only there is lost. Never use it, or point `vault_path` at, the folder you edit in.

## 2. Install qmd and add the vault to it

```bash
sudo npm install -g @tobilu/qmd
qmd collection add ~/vault --name vault
qmd pull                    # downloads the models
```

If your notes are not mostly English, pick a multilingual embedding model in `~/.config/qmd/index.yml`
before you go on. Changing it later means indexing everything again.

## 3. Set up the services

One script sets up the qmd daemon, the job that keeps the clone and the index fresh, and git hooks that stop
commits made in the clone by mistake. Look first at what it would do:

```bash
curl -fsSL https://raw.githubusercontent.com/zyishai/hermes-notekeeper/v0.4.1/deploy/install.sh -o install.sh
bash install.sh --vault ~/vault --key ~/.ssh/vault_read --dry-run
```

Then install:

```bash
sudo bash install.sh --vault ~/vault --key ~/.ssh/vault_read
```

Or in one go:

```bash
curl -fsSL https://raw.githubusercontent.com/zyishai/hermes-notekeeper/v0.4.1/deploy/install.sh | sudo bash -s -- --vault ~/vault --key ~/.ssh/vault_read
```

Before it changes anything, the script checks that git can read the repository without you, that the clone
holds no work that would be lost, that qmd works and knows the vault, and that the port is free. Then it shows
the files it will add or replace and asks. Files it replaces are kept next to the new ones.
`bash install.sh --help` lists the options, for example if qmd is not on root's `PATH` (`--qmd`) or your
server has a GPU (`--gpu`).

What it installs:

| File | What it does |
|---|---|
| `qmd-daemon.service` | Keeps qmd running on localhost, so searches are fast. Without it the plugin falls back to keyword search. |
| `hermes-notekeeper-sync.service` | Runs `/usr/local/bin/hermes-notekeeper-sync.sh`, which resets the clone to the repository and indexes what changed. |
| `hermes-notekeeper-sync.timer` | Starts the sync every 5 minutes. |
| `hermes-notekeeper-sync.path` | Starts the sync right after the bot saves a change. |

The first sync builds the index in the background. Follow it with `journalctl -fu hermes-notekeeper-sync.service`: a line
with `"status":"ok"` means it is done. To change a service later, use `sudo systemctl edit hermes-notekeeper-sync.service`,
so your change survives an update.

If you write your own sync job instead, it must follow two rules so it never collides with the bot's writes:
hold an exclusive `flock` on `.git/vault-git.lock` in the clone whenever it changes the working tree,
and release it before indexing.

## 4. Install the plugin

```bash
hermes plugins install zyishai/hermes-notekeeper --enable
```

Add your settings to the bot's `config.yaml` (usually `~/.hermes/config.yaml`). The script printed the paths
to use:

```yaml
plugins:
  entries:
    hermes-notekeeper:
      settings:
        vault_path: /home/hermes/vault
        vault_description: "work projects, recipes, book notes"
        qmd_bin: /usr/bin/qmd      # output of `command -v qmd`
```

Then restart the gateway:

```bash
hermes gateway restart
```

All settings are listed in [CONFIGURATION.md](CONFIGURATION.md).

## 5. Check that it works

```bash
hermes chat --oneshot -q "a question only your notes can answer"
tail -n 5 ~/.hermes/logs/hermes-notekeeper.jsonl
```

The log should show a `recall` line with `"mode": "hybrid"` and `hits` of 1 or more, and the bot
should answer from your notes without being told where to look.

## Turn on writing

Skip this if the bot should only read. With writing on, the bot can create, edit, move and delete
notes, and every change is one commit pushed to your vault repository.

1. Create a second deploy key, this time with write access:

   ```bash
   ssh-keygen -t ed25519 -N "" -f ~/.ssh/vault_write
   # add ~/.ssh/vault_write.pub to the repository as a deploy key with write access
   ```

2. Install gitleaks, so every change is scanned for secrets before it is committed.

3. Add the write settings:

   ```yaml
   write_enabled: true
   write_ssh_key: /home/hermes/.ssh/vault_write
   write_gitleaks_bin: /usr/local/bin/gitleaks
   write_protected:
     - AGENTS.md
     - Private
   ```

   These are read on every call, so no restart is needed.

4. Ask the bot to create a test note, then check that the commit is in your repository and that the
   log has a `notes_write` line with `"outcome": "saved"`.

Good to know:

- Put the rules the bot should follow when it writes in an `AGENTS.md` note at the top of the vault.
  The bot is told to read it before its first change in a conversation, and it can't edit it.
- Commits are authored as `<Bot name> (bot)`. The name is the bot's title in its `profile.yaml`. The email is
  `write_author_email`.
- To stop all writing at once, set `write_enabled: false`.

### Keep writing safe

The plugin's limits (protected notes, the secret check, the daily limit) hold only when the bot uses the plugin's
tools. A bot that can run commands as the user who owns the write key can use the key directly and skip them all.

- **Keep the key away from the bot's commands.** Let the bot run them in a container, with `terminal.backend: docker`
  in its `config.yaml`, and don't mount your `.ssh` folder, the bot's Hermes home or the vault clone into it. To check,
  ask the bot to run `ls` on the path of the key: it should not find it.
- **Give the key one job.** Use a deploy key for the vault repository only, never your own SSH key.
- **Protect the vault's history.** In the repository's settings on GitHub, add a rule for the branch that blocks force
  pushes and deletion. Then every change can be undone, even one made with a stolen key. On a private repository this
  may need a paid plan. Don't require pull requests on the branch the bot writes to: that blocks every write.
- **Or give the bot its own branch**, and merge what you like into yours. Create the branch, run `install.sh` with
  `--branch bot`, and set `write_branch: bot`. Both must name the same branch. The bot then reads that branch too, so
  merge your own branch into it regularly, or it won't see your new notes. The key can still push to every branch, so
  protect yours.

## Update

```bash
hermes plugins update hermes-notekeeper
hermes gateway restart
```

Read [CHANGELOG.md](../CHANGELOG.md) first: it says when a default, a setting or a service changed. To update
the services too, run the new version's script from the plugin's folder, with the same options as the first time:

```bash
sudo bash ~/.hermes/plugins/hermes-notekeeper/deploy/install.sh --vault ~/vault --key ~/.ssh/vault_read
```

## Uninstall

```bash
hermes plugins remove hermes-notekeeper
sudo systemctl disable --now hermes-notekeeper-sync.timer hermes-notekeeper-sync.path qmd-daemon.service
sudo rm /etc/systemd/system/hermes-notekeeper-sync.{service,timer,path} /etc/systemd/system/qmd-daemon.service /usr/local/bin/hermes-notekeeper-sync.sh
sudo systemctl daemon-reload
rm ~/vault/.git/hooks/pre-commit ~/vault/.git/hooks/pre-push
```

Your vault repository is not touched. Remove the two deploy keys from it when you're done.

## Troubleshooting

Start with the log, `logs/hermes-notekeeper.jsonl` in the bot's Hermes home.

| What you see | What it means |
|---|---|
| `recall` lines with `"mode": "bm25"` | The qmd daemon didn't answer in time, so keyword search was used. Check `systemctl status qmd-daemon`. |
| `recall` lines with `"mode": "none"` or `"error"` | Neither search worked. The `errors` field says why. Check `qmd_bin` and the daemon. |
| `recall` lines with `hits: 0` and `skipped_unreadable` above 0 | The index lists notes the plugin can't read. Check that `vault_path` is the folder qmd indexed. |
| The bot says the vault is busy syncing | A sync was using the clone for longer than `write_lock_wait_s`. Try again in a minute. |
| The bot says the vault folder was not found | `vault_path` is wrong, or the clone was never made. |
| The bot says the vault folder has changes that aren't on its git remote | Someone edited the clone or committed in it. Push or copy that work elsewhere, then run the sync once. |
| The bot says writing isn't set up | `write_ssh_key` is empty. |
| The bot says writing is off until settings are fixed | The settings it names have a value that can't be used. The [settings page](CONFIGURATION.md#writing) shows what each one takes. |
| The bot says the key is read-only | `write_ssh_key` points to the read-only key. |
| A new note doesn't show up in search | Search follows the next sync. Check `journalctl -u hermes-notekeeper-sync.service -n 5`. |
| `hermes-notekeeper-sync` reports `skipped_busy` | The bot was writing for longer than the sync waits. The next run catches up. |
