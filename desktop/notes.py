"""A small notes editor with typing shortcuts, saved as Markdown.

Shortcuts (at the start of a line):
  "- " or "* "   bullet (•); Tab / Shift+Tab nest it (◦, ▪)
  "1. "          numbered list; Enter continues with the next number
  "[] " / "[ ] " checkbox (☐); click the box to tick it (☑)
  "# "           heading
Enter on a list line continues the list; Enter on an empty list item ends it.
Backspace right after a bullet/number/box turns the line back into plain text.
Wrapped lines of a list item line up under its text (hanging indent).
"""

import re
import tkinter as tk
from tkinter import font as tkfont

INDENT = "    "                   # one nesting level (4 spaces)
BULLETS = ("•", "◦", "▪")         # by nesting level
BOX_OPEN, BOX_DONE = "☐", "☑"

# indent, marker, rest. Marker: bullet char, box char, or "N." (numbered)
LIST_RE = re.compile(r"^(?P<indent>(?: {4})*)(?P<marker>[•◦▪☐☑]|\d+\.) (?P<rest>.*)$")
HEADING_RE = re.compile(r"^#{1,3} ")


def _level(indent: str) -> int:
    return len(indent) // len(INDENT)


def _bullet(level: int) -> str:
    return BULLETS[min(level, len(BULLETS) - 1)]


# --- Markdown conversion (pure functions, unit-tested) ------------------------------------

def _kind(line: str) -> str:
    if not line.strip():
        return "blank"
    if HEADING_RE.match(line):
        return "heading"
    return "list" if LIST_RE.match(line) else "plain"


def to_markdown(text: str) -> str:
    """Editor text -> Markdown (what goes into notes.md and the transcript).

    Paragraphing: each typed line is its own paragraph, and headings and lists are set
    apart by a blank line, so nothing runs together. List items stay together."""
    out: list[str] = []
    prev = "blank"
    for line in text.splitlines():
        kind = _kind(line)
        if kind == "blank":
            prev = "blank"
            continue
        if out and not (kind == "list" and prev == "list"):
            out.append("")
        prev = kind
        m = LIST_RE.match(line) if kind == "list" else None
        if not m:
            out.append(line.strip())
            continue
        md_indent = "  " * _level(m["indent"])
        marker, rest = m["marker"], m["rest"].rstrip()
        if marker in BULLETS:
            out.append(f"{md_indent}- {rest}")
        elif marker == BOX_OPEN:
            out.append(f"{md_indent}- [ ] {rest}")
        elif marker == BOX_DONE:
            out.append(f"{md_indent}- [x] {rest}")
        else:
            out.append(f"{md_indent}{marker} {rest}")
    return "\n".join(out) + ("\n" if out else "")


MD_LIST_RE = re.compile(r"^(?P<indent>(?:  )*)(?:(?P<box>- \[(?P<x>[ xX])\] )|(?P<dash>[-*] )|(?P<num>\d+\. ))(?P<rest>.*)$")


def from_markdown(md: str) -> str:
    """Markdown -> editor text (when reopening notes). The blank lines to_markdown adds
    between paragraphs are dropped again, so the editor stays compact."""
    out = []
    for line in md.rstrip().splitlines():
        if not line.strip():
            continue
        m = MD_LIST_RE.match(line)
        if not m:
            out.append(line)
            continue
        level = len(m["indent"]) // 2
        indent = INDENT * level
        if m["box"]:
            out.append(f"{indent}{BOX_DONE if m['x'].lower() == 'x' else BOX_OPEN} {m['rest']}")
        elif m["dash"]:
            out.append(f"{indent}{_bullet(level)} {m['rest']}")
        else:
            out.append(f"{indent}{m['num']}{m['rest']}")
    return "\n".join(out)


def continue_line(line: str) -> str | None:
    """What a new line after `line` should start with when Enter is pressed.
    None: not a list line. "": the item was empty, so the list ends."""
    m = LIST_RE.match(line)
    if not m:
        return None
    if not m["rest"].strip():
        return ""
    marker = m["marker"]
    if marker.endswith("."):
        marker = f"{int(marker[:-1]) + 1}."
    elif marker in (BOX_OPEN, BOX_DONE):
        marker = BOX_OPEN
    return f"{m['indent']}{marker} "


def shortcut(line_before_cursor: str) -> str | None:
    """If the text typed so far on the line (just before a space) is a shortcut,
    the prefix that replaces it; else None."""
    m = re.match(r"^((?: {4})*)(-|\*|\[ ?\])$", line_before_cursor)
    if not m:
        return None
    indent, key = m.groups()
    if key in ("-", "*"):
        return f"{indent}{_bullet(_level(indent))} "
    return f"{indent}{BOX_OPEN} "


# --- the widget ---------------------------------------------------------------------------

class NotesEditor(tk.Frame):
    def __init__(self, master, on_change=None, height: int = 10):
        super().__init__(master)
        self.on_change = on_change or (lambda: None)
        base = tkfont.nametofont("TkTextFont").copy()
        base.configure(size=max(10, base.cget("size")))
        self.font = base
        self.bold = base.copy()
        self.bold.configure(weight="bold", size=base.cget("size") + 2)
        self.text = tk.Text(self, wrap="word", height=height, undo=True, font=self.font,
                            padx=8, pady=6, relief="solid", borderwidth=1)
        sb = tk.Scrollbar(self, command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.text.tag_configure("heading", font=self.bold, spacing1=4)
        self.text.tag_configure("done", overstrike=True, foreground="#777")
        t = self.text
        t.bind("<space>", self._on_space)
        t.bind("<Return>", self._on_return)
        t.bind("<KP_Enter>", self._on_return)
        t.bind("<Tab>", lambda e: self._on_tab(+1))
        t.bind("<Shift-Tab>", lambda e: self._on_tab(-1))
        t.bind("<ISO_Left_Tab>", lambda e: self._on_tab(-1))  # Shift+Tab on Linux
        t.bind("<BackSpace>", self._on_backspace)
        t.bind("<Button-1>", self._on_click)
        t.bind("<<Modified>>", self._on_modified)
        self._marker_px = {}

    # public
    def get_markdown(self) -> str:
        return to_markdown(self.text.get("1.0", "end-1c"))

    def set_markdown(self, md: str) -> None:
        self.text.delete("1.0", "end")
        self.text.insert("1.0", from_markdown(md))
        self.text.edit_reset()
        self._restyle()

    def set_enabled(self, enabled: bool) -> None:
        self.text.configure(state="normal" if enabled else "disabled",
                            background="white" if enabled else "#f0f0f0")

    def focus(self) -> None:
        self.text.focus_set()

    # helpers
    def _line(self, index: str = "insert") -> tuple[str, str, str]:
        start = self.text.index(f"{index} linestart")
        end = self.text.index(f"{index} lineend")
        return start, end, self.text.get(start, end)

    def _before_cursor(self) -> str:
        return self.text.get("insert linestart", "insert")

    # key handlers (return "break" to stop the default action)
    def _on_space(self, _e):
        prefix = shortcut(self._before_cursor())
        if prefix is None:
            return None
        self.text.delete("insert linestart", "insert")
        self.text.insert("insert", prefix)
        self._restyle()
        return "break"

    def _on_return(self, _e):
        start, end, line = self._line()
        nxt = continue_line(line)
        if nxt is None or self.text.compare("insert", "!=", end):
            return None  # plain line, or Enter in the middle of a line: normal behavior
        if nxt == "":  # empty list item: end the list
            self.text.delete(start, end)
            self._restyle()
            return "break"
        self.text.insert("insert", "\n" + nxt)
        self.text.see("insert")
        self._restyle()
        return "break"

    def _on_tab(self, direction: int):
        start, end, line = self._line()
        m = LIST_RE.match(line)
        if not m:
            if direction > 0:
                self.text.insert("insert", INDENT)
            return "break"
        level = max(0, _level(m["indent"]) + direction)
        marker = m["marker"]
        if marker in BULLETS:
            marker = _bullet(level)
        col = len(self._before_cursor()) - len(line)  # keep the cursor's distance from line end
        self.text.delete(start, end)
        self.text.insert(start, f"{INDENT * level}{marker} {m['rest']}")
        self.text.mark_set("insert", f"{start} lineend {col}c" if col < 0 else f"{start} lineend")
        self._restyle()
        return "break"

    def _on_backspace(self, _e):
        if self.text.tag_ranges("sel"):
            return None
        start, end, line = self._line()
        m = LIST_RE.match(line)
        if not m:
            return None
        prefix_len = len(m["indent"]) + len(m["marker"]) + 1
        if len(self._before_cursor()) != prefix_len:
            return None
        # cursor right after the marker: drop the marker (keep the text)
        self.text.delete(start, f"{start}+{prefix_len}c")
        self._restyle()
        return "break"

    def _on_click(self, e):
        idx = self.text.index(f"@{e.x},{e.y}")
        ch = self.text.get(idx)
        if ch in (BOX_OPEN, BOX_DONE) and LIST_RE.match(self._line(idx)[2]):
            self.text.delete(idx)
            self.text.insert(idx, BOX_DONE if ch == BOX_OPEN else BOX_OPEN)
            self._restyle()
            return "break"
        return None

    def _on_modified(self, _e):
        if self.text.edit_modified():
            self.text.edit_modified(False)
            self._restyle()
            self.on_change()

    # styling: headings, ticked items, hanging indents for list items
    def _restyle(self) -> None:
        t = self.text
        for tag in t.tag_names():
            if tag in ("heading", "done") or tag.startswith("hang"):
                t.tag_remove(tag, "1.0", "end")
        last = int(t.index("end-1c").split(".")[0])
        for i in range(1, last + 1):
            line = t.get(f"{i}.0", f"{i}.end")
            if HEADING_RE.match(line):
                t.tag_add("heading", f"{i}.0", f"{i}.end")
                continue
            m = LIST_RE.match(line)
            if not m:
                continue
            first = self.font.measure(m["indent"])
            second = self.font.measure(f"{m['indent']}{m['marker']} ")
            tag = f"hang{first}_{second}"
            if tag not in self._marker_px:
                t.tag_configure(tag, lmargin1=0, lmargin2=second)
                self._marker_px[tag] = True
            t.tag_add(tag, f"{i}.0", f"{i}.end")
            if m["marker"] == BOX_DONE:
                t.tag_add("done", f"{i}.{len(m['indent']) + 2}", f"{i}.end")
