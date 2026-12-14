[![Build packages](https://github.com/ggrrll/votes-counter/actions/workflows/package.yml/badge.svg)](https://github.com/ggrrll/votes-counter/actions/workflows/package.yml)

# Polling Station Vote Counter

A simple browser-based vote counter built with Python and NiceGUI. The live
tally and vote history exist only for the current app session. Closing the tab
prompts for confirmation; use **Finish count** to export the tally as final or
save it as a partial count before closing.

## Requirements

- Python 3.10 or newer
- [uv](https://docs.astral.sh/uv/)
- A modern web browser

## Run

1. Edit `candidates.txt`, putting one candidate name on each line.
2. Set up the project environment and start the app:

   ```sh
   uv sync
   uv run python main.py
   ```

The app opens in your default browser on an available local port. Load a
UTF-8 text file using **Load candidate list**.
Blank lines, lines starting with `#`, and duplicate names (ignoring
capitalization) are skipped.

The maximum number of votes recorded on one ballot defaults to four. Change it
when starting the app with `--max-votes-per-ballot`:

```sh
uv run python main.py --max-votes-per-ballot 3
```

## Packages

Tagged releases build downloadable packages for macOS (Apple silicon), Debian
12 or newer (amd64), and Windows (x64). The macOS zip includes a launcher to
open the app in your default browser; the Debian package adds an
application-menu entry.
These packages include the Python runtime and app dependencies, but require a
modern web browser to display the interface. Packages are not code-signed or
notarized, so macOS or Windows may show a security warning when they are first
opened.

To build a standalone executable for your current platform:

```sh
uv sync --group dev
uv run nicegui-pack --name votes-counter --onefile --clean --noconfirm \
  --add-data "candidates.txt:." main.py
```

On Windows, use `--add-data "candidates.txt;."` instead; PyInstaller uses a
semicolon as the data separator there.

## Use

- Type a candidate's name to filter the list; click a suggestion or a name in
  the live tally to add that candidate to the ballot. The **Ballot review**
  panel shows selected candidates and lets you remove them before approval.
- Click **Approve ballot** once all candidates are selected. This records the
  whole ballot and starts the next one. Press **Enter** to add an exact-name
  match to the ballot, or to approve when the search field is empty. Press
  **Esc** to clear the ballot selections.
- A ballot can contain up to the configured number of votes. The live count
  shows candidate votes, all ballots, and separate white/invalid ballot totals.
- **White ballot** and **Invalid ballot** record those ballot outcomes without
  candidate votes. If candidates are selected, confirming either outcome
  discards those unapproved selections before marking the ballot.
- **Delete previous entry…** asks for confirmation before undoing the most
  recently recorded vote or ballot outcome.
- **Export CSV** downloads the current tally with the columns `candidate` and
  `counts`, ballot totals, and a SHA-256 checksum row.
- **Finish count** asks whether the tally is finalized. A partial export is
  marked `# PARTIAL COUNTS`; use **Resume partial count** to restore its totals.
  The checksum is verified when a partial count is loaded, and missing or
  modified checksums are rejected. Resumed files preserve candidate totals but
  not the individual vote history. New partial exports also preserve ballot
  totals; older partial files without ballot totals are identified with a
  warning after loading.
