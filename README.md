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

1. Edit `tests/test_candidate.txt`, putting one candidate name on each line.
2. Set up the project environment and start the app:

   ```sh
   uv sync
   uv run python main.py
   ```

Open the local address printed in the terminal (by default
`http://127.0.0.1:8080`). Load a UTF-8 text file using **Load candidate list**.
Blank lines, lines starting with `#`, and duplicate names (ignoring
capitalization) are skipped.

## Use

- Type a candidate's name to filter the list; click a suggestion or a name in
  the live tally to select that candidate.
- Click **Yes — record vote** or press **Enter** to record a vote.
- Click **No / Cancel** or press **Esc** to clear the current selection.
- **Delete previous entry…** asks for confirmation before undoing the most
  recently recorded vote.
- **Export CSV** downloads the current tally with the columns `candidate` and
  `counts`, followed by a SHA-256 checksum row.
- **Finish count** asks whether the tally is finalized. A partial export is
  marked `# PARTIAL COUNTS`; use **Resume partial count** to restore its totals.
  The checksum is verified when a partial count is loaded, and missing or
  modified checksums are rejected. Resumed files preserve candidate totals but
  not the individual vote history. A warning is shown after a partial count
  loads successfully.
