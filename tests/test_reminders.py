"""Tests for the notes added to the observations of a SWE-bench run."""

from src.core.reminders import SWEBenchReminders, find_reads

EDIT = 'print(edit_file("/testbed/a.py", "x", "y"))'
EDITED = "Edited /testbed/a.py.\n"


def read(start: int, end: int, path: str = "/testbed/a.py") -> str:
    return f'print(read_file("{path}", {start}, {end}))'


def test_every_note_counts_the_replies() -> None:
    assert SWEBenchReminders(30).note(1, "print(1)", "1") == (
        "[Reply 1 of 30 used.]"
    )


def test_the_same_code_is_reported() -> None:
    reminders = SWEBenchReminders(30)
    reminders.note(1, 'print(search_code("x"))', "a.py:1 x")

    note = reminders.note(2, 'print(search_code("x"))\n', "a.py:1 x")

    assert "already ran this exact code at reply 1" in note


def test_the_same_invalid_code_is_reported() -> None:
    reminders = SWEBenchReminders(30)
    reminders.note(1, "print('", "[error]")

    assert "at reply 1" in reminders.note(2, "print('", "[error]")


def test_lines_read_in_several_steps_are_reported() -> None:
    """The range differs each time, which is what the LLM really does."""
    reminders = SWEBenchReminders(30)
    reminders.note(1, read(50, 80), "...")
    assert "already" not in reminders.note(2, read(70, 95), "...")

    note = reminders.note(3, read(55, 90, "a.py"), "...")

    assert "already read these lines (reply 1, 2)" in note


def test_a_failed_read_does_not_count() -> None:
    reminders = SWEBenchReminders(30)
    reminders.note(1, read(1, 400), "[error]\nToolError")

    assert "already" not in reminders.note(2, read(1, 150), "...")


def test_an_edit_makes_a_new_read_legitimate() -> None:
    reminders = SWEBenchReminders(30)
    reminders.note(1, read(1, 50), "...")
    reminders.note(2, EDIT, EDITED)

    assert "already" not in reminders.note(3, read(1, 50), "...")


def test_a_refused_edit_also_makes_a_new_read_legitimate() -> None:
    """edit_file itself asks to read the file again."""
    reminders = SWEBenchReminders(30)
    reminders.note(1, read(1, 50), "...")
    reminders.note(2, EDIT, "[error]")

    assert "already" not in reminders.note(3, read(1, 50), "...")
    assert "exact code at reply 2" in reminders.note(4, EDIT, "[error]")


def test_a_run_without_edit_is_told_to_make_one() -> None:
    reminders = SWEBenchReminders(30, edit_reminder_step=10)

    assert "Nothing is edited" not in reminders.note(9, "print(9)", "9")
    assert "Nothing is edited" in reminders.note(10, "print(10)", "10")
    assert "Nothing is edited" in reminders.note(11, EDIT, "[error]")
    assert "Nothing is edited" not in reminders.note(12, EDIT, EDITED)


def test_an_edit_that_was_not_printed_counts() -> None:
    """Seen on scikit-learn-13439: the fix was made, then never submitted."""
    reminders = SWEBenchReminders(30, edit_reminder_step=1)

    note = reminders.note(1, 'edit_file("/testbed/a.py", "x", "y")', "")

    assert "Your edit was made" in note
    assert "has not been run" in note
    assert "Nothing is edited" not in reminders.note(2, "print(2)", "2")


def test_a_refused_edit_that_was_not_printed_does_not_count() -> None:
    reminders = SWEBenchReminders(30, edit_reminder_step=1)

    note = reminders.note(1, 'edit_file("/a.py", "x", "y")', "[error]\nno")

    assert "Your edit was made" not in note
    assert "Nothing is edited" in note


def test_tests_are_asked_for_after_each_edit() -> None:
    reminders = SWEBenchReminders(30)

    assert "has not been run" in reminders.note(1, EDIT, EDITED)
    assert "has not" not in reminders.note(2, "print(run_tests())", "ok")
    assert "has not been run" in reminders.note(3, EDIT, EDITED)


def test_a_tested_fix_is_to_be_submitted() -> None:
    reminders = SWEBenchReminders(30)
    edit_and_test = f"{EDIT}\nprint(run_tests())"

    assert "submit now" in reminders.note(1, edit_and_test, EDITED + "ok")
    assert "submit now" in reminders.note(2, read(1, 9), "...")
    assert "submit now" not in reminders.note(3, EDIT, EDITED)


def test_the_last_replies_ask_for_the_submission() -> None:
    reminders = SWEBenchReminders(30)
    reminders.note(1, EDIT, EDITED)

    assert "Submit your fix" not in reminders.note(24, "print(1)", "1")
    assert "Submit your fix" in reminders.note(25, "print(2)", "2")


def test_reads_use_the_defaults_and_skip_the_unknown() -> None:
    assert find_reads('read_file(filepath="a.py", end_line=3)') == [
        ("a.py", {1, 2, 3})
    ]
    assert find_reads("read_file(path, 1, 3)") == []
    assert find_reads("not python") == []
