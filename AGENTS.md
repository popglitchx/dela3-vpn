# Working in this repository

Notes for coding agents and contributors.

## Commits: always use `./scripts/commit.sh`

Do not run `git commit` by hand. Stage and commit in one step with the
project script, so every commit is readable for people and lists what
changed:

```bash
./scripts/commit.sh -t feat -s locations -m "sort by ping and pin Recommended first" \
  -b "Add Lowest ping (default), Name (A-Z) and Default order sorting" \
  -b "Pin Automatic (Recommended) on top and hide its misleading delay badge" \
  -b "Add a small sort menu button beside the country search" \
  -p
```

Flags:

| Flag | Meaning |
| --- | --- |
| `-t, --type` | Required type flag: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert` |
| `-s, --scope` | Optional area (`locations`, `home`, `tray`, `updater`, `windows`, `linux`, `ci`, `readme`, ...) |
| `-m, --message` | Required short imperative summary |
| `-b, --bullet` | What changed and why; repeat once per point (recommended) |
| `-p, --push` | Push the current branch after committing |

What the script does:

1. Runs `git add -A` (stages every change, respecting `.gitignore`).
2. Refuses to commit when nothing changed.
3. Writes the commit message as `<type>(<scope>): <summary>`, a
   `What changed:` bullet list, the staged `Files:` list and a
   `Change-Type: <type>` trailer.
4. Commits through the `.githooks/commit-msg` hook, which rejects messages
   that lack the type flag or the `What changed:` section (the script sets
   `core.hooksPath` to `.githooks` if needed).

Keep one logical change per commit. Write bullets as user-visible
behaviour ("Sort locations by lowest ping"), not as file-by-file diary
entries.

## Checks before committing

```bash
python3 -m py_compile app.py api.py journey.py place.py sounds.py tray.py updater.py worldmap.py
(cd core && go test ./...)
bash -n scripts/build-linux.sh scripts/build-windows.sh scripts/commit.sh install.sh
```

Never commit signing keys, `dist/`, `bin/`, `user-data/` or `prefs.json`.
