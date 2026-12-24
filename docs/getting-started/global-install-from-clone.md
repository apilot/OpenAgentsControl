# Installing the Global Profile from a Local Clone

Switch an existing OpenCode profile — typically `~/.config/opencode/` — so its managed OpenAgents Control components come straight from a local clone of this repository instead of files copied in by the installer.

**For whom:** maintainers with a local clone who want the global profile to follow it.

---

## What It Does

`install_global.py` plans, then switches, the *managed* entries below the installation root (`--root`). The list of managed names is recorded in `.opencode/scripts/install_plan.json`; anything else below the root is left alone, and a name that is not in the recorded state is refused — never overwritten.

Every managed entry becomes one of:

| Kind | Becomes |
|------|---------|
| `link` | A symlink to the file of the same name in the clone's `.opencode/` directory (the source). A repaired dangling legacy link points at the file the legacy tree now holds; a name new to the installation must be absent from the root or already link to that same file, otherwise refused. |
| `text` | A small text file holding generated content — rules, agent roles, the scout, and the profile rewritten from your local one — or the current bytes of a local exception, recorded as a snapshot. |
| `park` | A duplicate alias, moved from the root into the vault (`recover` moves it back); before the switch it must alias its canonical entry. |

Nothing is deleted: `recover` switches the root back to the state the vault recorded. The umask is narrowed to `077`, so nothing written is readable by group or others. Entry contents, secrets and tracebacks are never printed.

## Requirements

- Linux, Python 3.10+ and `python3` (standard library only — no network, no git, no models involved).
- The root must be in the recorded state: managed names are links into the external configuration you pass as `--legacy` (the configuration directory the root currently links into), and the profile file (`opencode.json`) must be a local regular file, not a symlink.
- A vault path that does not exist yet, under a private parent (a directory only your user may enter), on the same filesystem as the root and outside it.

## Procedure

Run the commands from your clone. Planning commands (`preview`, `prepare`) take `--root` and `--legacy`; vault commands (`apply`, `recover`, `verify`) refuse `--legacy`.

### 1. Preview (read-only)

```bash
python3 -B .opencode/scripts/install_global.py \
  --root ~/.config/opencode --legacy ~/.opencode-legacy preview --names
```

Prints the root, the source (the clone's `.opencode/`), the legacy directory, then one `kind name` line per entry and the totals:

```text
root /home/you/.config/opencode
source /home/you/src/OpenAgentsControl/.opencode
legacy /home/you/.opencode-legacy
link agent/a.md
...
entries 123: link 90, text 4, park 29
```

Example output — paths and counts are illustrative. Drop `--names` for the header lines and totals only. `-B` keeps Python from writing `__pycache__` into the clone.

### 2. Prepare the vault

```bash
python3 -B .opencode/scripts/install_global.py \
  --root ~/.config/opencode --legacy ~/.opencode-legacy prepare --vault ~/.opencode-vault
```

Stages the plan in a new vault and records the current state of every entry; the root is only read. The plan is read again before and after staging and must be identical.

```text
prepared /home/you/.opencode-vault: entries 123
```

### 3. Apply

```bash
python3 -B .opencode/scripts/install_global.py \
  --root ~/.config/opencode apply --vault ~/.opencode-vault --yes
```

```text
applied 123 steps
```

Refused once any step was done — run `recover` and start over with a fresh vault.

### 4. Verify

```bash
python3 -B .opencode/scripts/install_global.py \
  --root ~/.config/opencode verify --vault ~/.opencode-vault --expect applied
```

```text
verified applied: entries 123
```

Exit codes: `0` done, `1` refused (one line `install_global: refused: <reason>` on stderr — misuse of `--legacy` is refused with its reason printed), `2` invalid usage (the usage and one line `install_global: invalid usage`, both on stderr).

## Rollback

```bash
python3 -B .opencode/scripts/install_global.py \
  --root ~/.config/opencode recover --vault ~/.opencode-vault --yes
python3 -B .opencode/scripts/install_global.py \
  --root ~/.config/opencode verify --vault ~/.opencode-vault --expect recovered
```

```text
recovered 123 steps
verified recovered: entries 123
```

`recover` may be repeated, and is the only command possible after an interrupted `apply`. If an entry drifted from its recorded state, the library keeps a copy of it inside the vault and refuses.

## Updating

> Do not run `update.sh` or `./install.sh --install-dir ~/.config/opencode` on a symlink-managed profile: both write files straight into the install directory, so they overwrite the clone's files through the links and break the managed state. Update the clone (`git pull`) instead, and re-run this procedure when the managed plan changed.

## Known Limitations

- Running OpenCode sessions are not checked or closed here — that gate is external. Stop sessions yourself before switching.
- The vault must be a new directory under a private parent; `prepare` refuses an existing vault path.
- Only one transaction per vault parent at a time — concurrent transactions are refused.
- Files outside the managed list are never touched — clean them up yourself.
