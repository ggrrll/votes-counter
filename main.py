from __future__ import annotations

import csv
import hashlib
import hmac
from datetime import datetime
from io import StringIO
from pathlib import Path

from nicegui import events, ui

PARTIAL_COUNTS_MARKER = "# PARTIAL COUNTS"
CSV_CHECKSUM_MARKER = "# SHA256"


def _append_checksum(text: str) -> str:
    checksum = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return f"{text}{CSV_CHECKSUM_MARKER},{checksum}\n"


def _verify_checksum(text: str) -> str:
    lines = text.splitlines(keepends=True)
    if not lines:
        raise ValueError("The CSV checksum is missing or invalid.")

    checksum_row = lines[-1].rstrip("\r\n")
    try:
        row = next(csv.reader([checksum_row]))
    except csv.Error as error:
        raise ValueError("The CSV checksum is missing or invalid.") from error
    if len(row) != 2 or row[0] != CSV_CHECKSUM_MARKER or len(row[1]) != 64:
        raise ValueError("The CSV checksum is missing or invalid.")

    payload = "".join(lines[:-1])
    expected = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(row[1], expected):
        raise ValueError(
            "The CSV checksum does not match; the file may have been modified."
        )
    return payload


def parse_candidates(text: str) -> list[str]:
    """Parse candidate names, skipping comments, blanks, and duplicates."""
    names: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        name = line.strip()
        key = name.casefold()
        if name and not name.startswith("#") and key not in seen:
            names.append(name)
            seen.add(key)
    if not names:
        raise ValueError(
            "The selected file does not contain any candidate names."
        )
    return names


def read_candidates(path: Path) -> list[str]:
    return parse_candidates(path.read_text(encoding="utf-8-sig"))


def export_counts(counts: dict[str, int]) -> str:
    output = StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("candidate", "counts"))
    writer.writerows(counts.items())
    return _append_checksum(output.getvalue())


def export_partial_counts(counts: dict[str, int]) -> str:
    output = StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow((PARTIAL_COUNTS_MARKER,))
    writer.writerow(("candidate", "counts"))
    writer.writerows(counts.items())
    return _append_checksum(output.getvalue())


def parse_partial_counts(text: str) -> dict[str, int]:
    text = _verify_checksum(text)
    rows = [
        row
        for row in csv.reader(StringIO(text))
        if row and any(cell.strip() for cell in row)
    ]
    if not rows or rows[0] != [PARTIAL_COUNTS_MARKER]:
        raise ValueError("The selected file is not marked as a partial count.")
    if len(rows) < 3 or rows[1] != ["candidate", "counts"]:
        raise ValueError(
            "The partial count file has an invalid header or no candidates."
        )

    counts: dict[str, int] = {}
    seen: set[str] = set()
    for row in rows[2:]:
        if len(row) != 2:
            raise ValueError(
                "Each partial count row must have a candidate and count."
            )
        candidate = row[0].strip()
        key = candidate.casefold()
        if not candidate or key in seen:
            raise ValueError(
                "Partial count files must have unique, non-empty candidates."
            )
        try:
            count = int(row[1])
        except ValueError as error:
            raise ValueError(f"Invalid count for {candidate}.") from error
        if count < 0:
            raise ValueError(f"The count for {candidate} cannot be negative.")
        counts[candidate] = count
        seen.add(key)
    return counts


class VoteSession:
    def __init__(self, candidates: list[str]) -> None:
        self.counts = {name: 0 for name in candidates}
        self.history: list[str] = []

    def add_vote(self, candidate: str) -> None:
        self.counts[candidate] += 1
        self.history.append(candidate)

    def undo_last_vote(self) -> str | None:
        if not self.history:
            return None
        candidate = self.history.pop()
        self.counts[candidate] -= 1
        return candidate


class VoteCounterPage:
    def __init__(self) -> None:
        self.candidates: list[str] = []
        self.session = VoteSession([])
        self.selected_candidate: str | None = None
        self.pending_delete: str | None = None

        ui.add_head_html("""
            <style>
                body { background: #f4f7fb; color: #172033; }
                .vote-card { border: 1px solid #e6eaf0; border-radius: 20px; }
                .candidate-option { border: 1px solid #e6eaf0; border-radius: 12px; }
            </style>
            <script>
                window.addEventListener('beforeunload', (event) => {
                    event.preventDefault();
                    event.returnValue = '';
                });
            </script>
        """)
        ui.keyboard(on_key=self._on_key, ignore=[])

        with ui.column().classes("w-full max-w-6xl mx-auto gap-6 p-5 md:p-8"):
            with ui.row().classes("w-full items-center justify-between"):
                with ui.row().classes("items-center gap-3"):
                    ui.icon("how_to_vote").classes("text-3xl text-blue-700")
                    with ui.column().classes("gap-0"):
                        ui.label("Polling station").classes(
                            "text-sm text-slate-500"
                        )
                        ui.label("Vote counter").classes(
                            "text-2xl font-bold text-slate-900"
                        )
                with ui.row().classes("items-center gap-2"):
                    ui.upload(
                        on_upload=self._handle_upload,
                        auto_upload=True,
                        max_file_size=1_000_000,
                        label="Load candidate list",
                    ).props('accept=".txt"').classes("max-w-xs")
                    ui.upload(
                        on_upload=self._handle_partial_upload,
                        auto_upload=True,
                        max_file_size=1_000_000,
                        label="Resume partial count",
                    ).props('accept=".csv"').classes("max-w-xs")
                    ui.button(
                        "Finish count",
                        icon="task_alt",
                        on_click=lambda: self.finish_dialog.open(),
                    ).props("outline")

            self.partial_warning = ui.label().classes(
                "w-full rounded-xl bg-amber-100 px-4 py-3 text-sm font-semibold text-amber-950"
            )
            self.partial_warning.set_visibility(False)

            with ui.row().classes(
                "w-full items-center gap-2 rounded-xl bg-amber-50 px-4 py-3"
            ):
                ui.icon("info").classes("text-amber-700")
                ui.label(
                    "This tally is held in memory only. Export a CSV before closing the app."
                ).classes("text-sm text-amber-900")

            with ui.element("div").classes(
                "grid w-full grid-cols-1 gap-6 lg:grid-cols-5"
            ):
                with ui.card().classes(
                    "vote-card w-full gap-5 p-6 lg:col-span-3"
                ):
                    with ui.column().classes("gap-1"):
                        ui.label("Record a vote").classes(
                            "text-xl font-semibold"
                        )
                        ui.label(
                            "Start typing a candidate name, then confirm the selection."
                        ).classes("text-sm text-slate-500")
                    self.search_input = (
                        ui
                        .input(
                            label="Candidate name",
                            placeholder="Type to search…",
                            on_change=self._update_matches,
                        )
                        .props("outlined clearable")
                        .classes("w-full")
                    )
                    self.suggestions = ui.column().classes("w-full gap-2")
                    with ui.card().classes(
                        "w-full gap-3 rounded-xl bg-slate-50 p-4 shadow-none"
                    ):
                        self.confirmation = ui.column().classes("w-full gap-3")

                with ui.card().classes(
                    "vote-card w-full gap-4 p-6 lg:col-span-2"
                ):
                    with ui.row().classes(
                        "w-full items-center justify-between"
                    ):
                        with ui.column().classes("gap-0"):
                            ui.label("Live count").classes(
                                "text-xl font-semibold"
                            )
                            ui.label("Updates as votes are recorded").classes(
                                "text-sm text-slate-500"
                            )
                        ui.button(
                            "Export CSV",
                            icon="download",
                            on_click=self._export_csv,
                        ).props("unelevated color=primary")
                    self.total_label = ui.label("0 votes").classes(
                        "text-3xl font-bold text-blue-700"
                    )
                    self.tally = ui.column().classes("w-full gap-2")
                    ui.separator()
                    ui.button(
                        "Delete previous entry",
                        icon="undo",
                        on_click=self._ask_delete_last,
                    ).props("flat color=negative").classes("self-start")

            self.status_label = ui.label("Ready to count votes.").classes(
                "w-full text-sm text-slate-500"
            )

        with (
            ui.dialog() as self.delete_dialog,
            ui.card().classes("w-96 max-w-full p-5"),
        ):
            ui.label("Delete previous entry?").classes("text-lg font-semibold")
            self.delete_prompt = ui.label().classes("text-slate-700")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Cancel", on_click=self.delete_dialog.close).props(
                    "flat"
                )
                ui.button(
                    "Delete vote",
                    on_click=self._confirm_delete_last,
                ).props("unelevated color=negative")

        with (
            ui.dialog() as self.finish_dialog,
            ui.card().classes("w-96 max-w-full p-5"),
        ):
            ui.label("Are you sure you want to finish this count?").classes(
                "text-lg font-semibold"
            )
            ui.label("Are the counts finalized?").classes("text-slate-700")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Cancel", on_click=self.finish_dialog.close).props(
                    "flat"
                )
                ui.button(
                    "Yes, finalized",
                    on_click=self._export_final_csv,
                ).props("unelevated color=positive")
                ui.button(
                    "No, save partial",
                    on_click=self._export_partial_csv,
                ).props("unelevated color=primary")

        self._load_initial_candidates()
        self._render_suggestions()
        self._render_confirmation()
        self._render_tally()

    async def _handle_upload(self, event: events.UploadEventArguments) -> None:
        try:
            text = (await event.file.read()).decode("utf-8-sig")
            candidates = parse_candidates(text)
        except (UnicodeError, ValueError) as error:
            self.status_label.set_text(
                f"Could not load candidate list: {error}"
            )
            return

        if sum(self.session.counts.values()):
            with ui.dialog() as confirm_dialog, ui.card().classes("p-5"):
                ui.label(
                    "Loading a new list will clear the current session totals."
                )
                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button("Cancel", on_click=confirm_dialog.close).props(
                        "flat"
                    )
                    ui.button(
                        "Replace list",
                        on_click=lambda: self._replace_candidates(
                            candidates, event.file.name, confirm_dialog
                        ),
                    ).props("unelevated color=primary")
            confirm_dialog.open()
            return

        self._replace_candidates(candidates, event.file.name)

    def _replace_candidates(
        self,
        candidates: list[str],
        source_name: str,
        dialog: ui.dialog | None = None,
    ) -> None:
        if dialog:
            dialog.close()
        self.candidates = candidates
        self.session = VoteSession(candidates)
        self.partial_warning.set_visibility(False)
        self.selected_candidate = None
        self.pending_delete = None
        self.search_input.set_value("")
        self._render_suggestions()
        self._render_confirmation()
        self._render_tally()
        self.status_label.set_text(
            f"Loaded {len(candidates)} candidates from {source_name}."
        )

    async def _handle_partial_upload(
        self, event: events.UploadEventArguments
    ) -> None:
        try:
            text = (await event.file.read()).decode("utf-8-sig")
            counts = parse_partial_counts(text)
        except (UnicodeError, ValueError) as error:
            message = f"Could not resume partial count: {error}"
            self.status_label.set_text(message)
            ui.notify(message, type="negative")
            return

        if sum(self.session.counts.values()):
            with ui.dialog() as confirm_dialog, ui.card().classes("p-5"):
                ui.label(
                    "Resuming this file will replace the current session totals."
                )
                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button("Cancel", on_click=confirm_dialog.close).props(
                        "flat"
                    )
                    ui.button(
                        "Resume count",
                        on_click=lambda: self._replace_partial_counts(
                            counts, event.file.name, confirm_dialog
                        ),
                    ).props("unelevated color=primary")
            confirm_dialog.open()
            return

        self._replace_partial_counts(counts, event.file.name)

    def _replace_partial_counts(
        self,
        counts: dict[str, int],
        source_name: str,
        dialog: ui.dialog | None = None,
    ) -> None:
        if dialog:
            dialog.close()
        self.candidates = list(counts)
        self.session = VoteSession(self.candidates)
        self.session.counts.update(counts)
        self.selected_candidate = None
        self.pending_delete = None
        self.search_input.set_value("")
        self.partial_warning.set_text(
            f"WARNING: Resumed partial counts from {source_name}. "
            "Previously recorded votes cannot be individually undone."
        )
        self.partial_warning.set_visibility(True)
        self._render_suggestions()
        self._render_confirmation()
        self._render_tally()
        total = sum(counts.values())
        self.status_label.set_text(
            f"Resumed {total} {'vote' if total == 1 else 'votes'} from {source_name}."
        )

    def _load_initial_candidates(self) -> None:
        path = Path(__file__).with_name("candidates.txt")
        if not path.is_file():
            return
        try:
            self.candidates = read_candidates(path)
        except (OSError, UnicodeError, ValueError) as error:
            self.status_label.set_text(f"Could not load {path.name}: {error}")
            return
        self.session = VoteSession(self.candidates)

    def _update_matches(self, event: events.ValueChangeEventArguments) -> None:
        query = (event.value or "").strip().casefold()
        matches = (
            [
                name
                for name in self.candidates
                if name.casefold().startswith(query)
            ]
            if query
            else []
        )
        exact = next(
            (name for name in matches if name.casefold() == query), None
        )
        if exact:
            self.selected_candidate = exact
        elif self.selected_candidate not in matches:
            self.selected_candidate = matches[0] if len(matches) == 1 else None
        self._render_suggestions(matches)
        self._render_confirmation()

    def _render_suggestions(self, matches: list[str] | None = None) -> None:
        query = (self.search_input.value or "").strip().casefold()
        if matches is None:
            matches = (
                [
                    name
                    for name in self.candidates
                    if name.casefold().startswith(query)
                ]
                if query
                else []
            )
        self.suggestions.clear()
        if not matches:
            if query:
                with self.suggestions:
                    ui.label("No matching candidates.").classes(
                        "text-sm text-slate-500"
                    )
            elif not self.candidates:
                with self.suggestions:
                    ui.label(
                        "Load a .txt file with one candidate per line to begin."
                    ).classes("text-sm text-slate-500")
            return
        with self.suggestions:
            ui.label("Suggestions").classes(
                "text-xs font-semibold uppercase text-slate-500"
            )
            with ui.row().classes("w-full flex-wrap gap-2"):
                for candidate in matches:
                    ui.button(
                        candidate,
                        on_click=lambda name=candidate: self._select_candidate(
                            name
                        ),
                    ).props("outline").classes("rounded-lg")

    def _select_candidate(self, candidate: str) -> None:
        self.selected_candidate = candidate
        self._render_confirmation()

    def _render_confirmation(self) -> None:
        self.confirmation.clear()
        with self.confirmation:
            if self.selected_candidate is None:
                ui.label("Select a candidate to confirm their vote.").classes(
                    "text-sm text-slate-500"
                )
                return
            ui.label("Confirm this vote").classes("text-sm text-slate-500")
            ui.label(self.selected_candidate).classes("text-xl font-semibold")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("No · Esc", on_click=self._cancel_selection).props(
                    "flat"
                )
                ui.button(
                    "Yes · Enter",
                    icon="check",
                    on_click=self._record_vote,
                ).props("unelevated color=positive")

    def _record_vote(self) -> None:
        if not self.selected_candidate:
            return
        candidate = self.selected_candidate
        self.session.add_vote(candidate)
        self.selected_candidate = None
        self.search_input.set_value("")
        self._render_suggestions()
        self._render_confirmation()
        self._render_tally()
        self.status_label.set_text(f"Vote recorded for {candidate}.")

    def _cancel_selection(self) -> None:
        self.selected_candidate = None
        self.search_input.set_value("")
        self._render_suggestions()
        self._render_confirmation()

    def _on_key(self, event: events.KeyEventArguments) -> None:
        if event.action != events.KeyboardAction.keydown:
            return
        if event.key == events.KeyboardKey.enter:
            self._record_vote()
        elif event.key == events.KeyboardKey.escape:
            self._cancel_selection()

    def _render_tally(self) -> None:
        total = sum(self.session.counts.values())
        self.total_label.set_text(
            f"{total} {'vote' if total == 1 else 'votes'}"
        )
        self.tally.clear()
        with self.tally:
            if not self.session.counts:
                ui.label("No candidates loaded yet.").classes(
                    "text-sm text-slate-500"
                )
                return
            for candidate, count in self.session.counts.items():
                with ui.row().classes(
                    "candidate-option w-full items-center justify-between px-3 py-2"
                ):
                    ui.button(
                        candidate,
                        on_click=lambda name=candidate: self._select_candidate(
                            name
                        ),
                    ).props("flat no-caps").classes("text-left")
                    ui.label(str(count)).classes(
                        "min-w-10 rounded-full bg-blue-50 px-3 py-1 text-center "
                        "font-semibold text-blue-700"
                    )

    def _ask_delete_last(self) -> None:
        if not self.session.history:
            self.status_label.set_text("There is no previous vote to delete.")
            return
        self.pending_delete = self.session.history[-1]
        self.delete_prompt.set_text(
            f"Are you sure you want to delete last vote? {self.pending_delete}"
        )
        self.delete_dialog.open()

    def _confirm_delete_last(self) -> None:
        self.delete_dialog.close()
        if not self.pending_delete or not self.session.history:
            return
        if self.session.history[-1] != self.pending_delete:
            return
        candidate = self.session.undo_last_vote()
        self.pending_delete = None
        if candidate:
            self._render_tally()
            self.status_label.set_text(
                f"Last vote for {candidate} was deleted."
            )

    def _export_csv(self) -> None:
        self._export_final_csv()

    def _export_final_csv(self) -> None:
        self.finish_dialog.close()
        content = export_counts(self.session.counts).encode("utf-8")
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        ui.download(
            content,
            filename=f"final-vote-counts-{timestamp}.csv",
            media_type="text/csv",
        )

    def _export_partial_csv(self) -> None:
        self.finish_dialog.close()
        content = export_partial_counts(self.session.counts).encode("utf-8")
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        ui.download(
            content,
            filename=f"partial-vote-counts-{timestamp}.csv",
            media_type="text/csv",
        )


def index() -> None:
    VoteCounterPage()


def main() -> None:
    ui.run(
        index,
        title="Polling Station Vote Counter",
        host="127.0.0.1",
        port=8080,
        reload=False,
    )


if __name__ == "__main__":
    main()
