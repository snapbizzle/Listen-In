from desktop.notes import continue_line, from_markdown, shortcut, to_markdown


def test_shortcuts_turn_into_list_markers():
    assert shortcut("-") == "• "
    assert shortcut("*") == "• "
    assert shortcut("    -") == "    ◦ "        # nested bullet
    assert shortcut("[]") == "☐ "
    assert shortcut("[ ]") == "☐ "
    assert shortcut("x-") is None and shortcut("hello") is None and shortcut("") is None


def test_enter_continues_or_ends_lists():
    assert continue_line("• budget is over") == "• "
    assert continue_line("    ◦ nested") == "    ◦ "
    assert continue_line("3. third") == "4. "
    assert continue_line("☑ done thing") == "☐ "    # next to-do starts unticked
    assert continue_line("• ") == ""                 # empty item: list ends
    assert continue_line("plain text") is None


def test_markdown_paragraphs_and_round_trip():
    editor = "\n".join([
        "# Decisions",
        "• freeze vendor contracts",
        "    ◦ until January",
        "1. ask controller",
        "2. firm estimate",
        "☐ Bob: breakdown by Friday",
        "☑ book training",
        "",
        "",
        "Plain paragraph.",
        "Another thought on its own line.",
    ])
    md = to_markdown(editor)
    assert md == "\n".join([
        "# Decisions",
        "",
        "- freeze vendor contracts",
        "  - until January",
        "1. ask controller",
        "2. firm estimate",
        "- [ ] Bob: breakdown by Friday",
        "- [x] book training",
        "",
        "Plain paragraph.",
        "",
        "Another thought on its own line.",
    ]) + "\n"
    assert from_markdown(md) == editor.replace("\n\n\n", "\n")  # blank lines aren't kept in the editor


def test_plain_line_after_a_list_is_not_glued_to_it():
    md = to_markdown("☐ book training\nnot a bullet")
    assert md == "- [ ] book training\n\nnot a bullet\n"


def test_empty_notes_are_empty_markdown():
    assert to_markdown("") == ""
    assert to_markdown("\n\n  \n") == ""
