"""Tests for bin/claude_export.py. All conversations here are made up."""

import json
import sys
import zipfile
from types import SimpleNamespace

import pytest

import claude_export as ce


def text(value, citations=None):
    return {"type": "text", "text": value, "citations": citations}


def create_file(path, content):
    return {
        "type": "tool_use",
        "name": "create_file",
        "input": {"path": path, "file_text": content},
    }


def bash(command):
    return {"type": "tool_use", "name": "bash_tool", "input": {"command": command}}


def message(*blocks, sender="assistant", **extra):
    return {"sender": sender, "content": list(blocks), **extra}


def chat(*messages, name="Test chat"):
    return {
        "name": name,
        "created_at": "2026-01-02T03:04:05Z",
        "chat_messages": list(messages),
    }


def citation(start, end, url="https://example.com"):
    return {"start_index": start, "end_index": end, "details": {"url": url}}


def run_cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["claude_export.py", *map(str, args)])
    ce.main()


# ── Message text ──────────────────────────────────────────────────────────────


def test_all_text_blocks_are_exported_in_order_with_scripts():
    conversation = chat(
        message(text("FIRST"), create_file("a.py", "SCRIPT"), text("SECOND"))
    )
    md = ce.conversation_to_markdown(conversation, inline_scripts=True)
    assert md.index("FIRST") < md.index("SCRIPT") < md.index("SECOND")

    md = ce.conversation_to_markdown(conversation)
    assert "SECOND" in md
    assert "SCRIPT" not in md


@pytest.mark.parametrize("content", [None, [], [text(None)], [text("  ")]])
def test_falls_back_to_top_level_text(content):
    msg = {"sender": "human", "content": content, "text": "hello"}
    assert ce.message_parts(msg, inline_scripts=False) == ["hello"]


def test_top_level_text_does_not_duplicate_blocks():
    msg = message(text("hello"), text="hello")
    assert ce.message_parts(msg, inline_scripts=False) == ["hello"]


def test_null_fields_do_not_crash():
    conversation = {
        "name": None,
        "created_at": None,
        "chat_messages": [
            {"sender": "human", "content": None, "text": None},
            message(
                text(None),
                {"type": "tool_use", "name": "bash_tool", "input": None},
                {"type": "tool_use", "name": "bash_tool", "input": {"command": None}},
                {"type": "tool_result", "name": "web_search", "content": None},
                {
                    "type": "tool_result",
                    "name": "web_search",
                    "content": [
                        {"type": "knowledge", "url": "https://a.example", "title": None}
                    ],
                },
                attachments=None,
                files=None,
            ),
        ],
    }
    md = ce.conversation_to_markdown(conversation, inline_scripts=True)
    assert "Untitled" in md
    assert "[https://a.example](https://a.example)" in md
    assert ce.extract_scripts(conversation) == []
    assert ce.count_messages(conversation) == 0
    assert ce.count_messages({"chat_messages": None}) == 0


# ── Headings ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("# A\n###### B", "## A\n###### B"),
        ("```python\n# comment\n```\n# A", "```python\n# comment\n```\n## A"),
        ("~~~\n```\n# comment\n~~~\n# A", "~~~\n```\n# comment\n~~~\n## A"),
        ("````\n```\n# comment\n````\n# A", "````\n```\n# comment\n````\n## A"),
        ("```inline``` code\n# A", "```inline``` code\n## A"),
    ],
)
def test_downshift_headings_skips_code(source, expected):
    assert ce.downshift_headings(source) == expected


# ── Citations ─────────────────────────────────────────────────────────────────


def test_citation_offsets_count_leading_whitespace():
    msg = message(text("\n\nHello world", [citation(2, 7)]))
    assert ce.message_parts(msg, inline_scripts=False) == [
        "[Hello](https://example.com) world"
    ]


def test_several_citations():
    assert (
        ce.apply_citations("one two", [citation(4, 7, "u2"), citation(0, 3, "u1")])
        == "[one](u1) [two](u2)"
    )


def test_overlapping_citations_do_not_nest():
    cits = [citation(0, 9, "u1"), citation(6, 15, "u2"), citation(0, 9, "u1")]
    assert ce.apply_citations("Hello big world", cits) == "[Hello big](u1) world"


@pytest.mark.parametrize(
    "cit",
    [
        citation(0, 99),
        citation(-1, 3),
        citation(3, 3),
        citation(None, None),
        citation(0, 3, None),
        {"start_index": 0, "end_index": 3, "details": None},
    ],
)
def test_invalid_citations_are_ignored(cit):
    assert ce.apply_citations("Hello", [cit]) == "Hello"


# ── Attachments ───────────────────────────────────────────────────────────────


def test_attachments_are_exported():
    msg = message(
        sender="human",
        attachments=[{"file_name": "a.py", "extracted_content": "print(1)"}],
        files=[{"file_name": "a.py"}, {"file_name": "photo.png"}],
    )
    assert ce.message_parts(msg, inline_scripts=False) == [
        "**📎 `a.py`**\n\n```python\nprint(1)\n```",
        "**📎 `photo.png`**",
    ]
    assert ce.count_messages(chat(msg)) == 1


def test_attachments_with_the_same_name_are_both_kept():
    msg = message(
        attachments=[
            {"file_name": "a.txt", "extracted_content": "one"},
            {"file_name": "a.txt", "extracted_content": "two"},
        ]
    )
    assert ce.get_attachments(msg) == [("a.txt", "one"), ("a.txt (2)", "two")]


def test_fence_is_longer_than_backticks_in_content():
    assert ce.fenced("```sh\nls\n```", "markdown") == (
        "````markdown\n```sh\nls\n```\n````"
    )


# ── Scripts ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "header",
    [
        "cat << 'EOF' > /tmp/a.sh",
        "cat > /tmp/a.sh << 'EOF'",
        "cat <<'EOF' > /tmp/a.sh",
        "cat > /tmp/a.sh <<EOF",
        "cat >/tmp/a.sh<<EOF",
        'cat > "/tmp/a.sh" << "EOF"',
        "cat > /tmp/a.sh << 'EOF' && chmod +x /tmp/a.sh",
    ],
)
def test_heredoc_forms(header):
    # EOF inside a line must not end the heredoc
    [script] = ce._scripts_from_bash(f"{header}\necho EOF\nEOF2\nEOF\necho done\n")
    assert script["path"] == "/tmp/a.sh"
    assert script["filename"] == "a.sh"
    assert script["content"] == "echo EOF\nEOF2"


def test_heredoc_marker_with_underscore_and_tabs():
    [script] = ce._scripts_from_bash("cat > a <<-'PY_1'\n\tone\n\t\ttwo\n\tPY_1")
    assert script["content"] == "one\ntwo"


@pytest.mark.parametrize(
    "command",
    [
        "cat >> a.sh << 'EOF'\nx\nEOF",
        "cat > a.sh <<< EOF\nx\nEOF",
        "cat << 'EOF'\nx\nEOF",
        "cat > a.sh << 'EOF'\nnever closed",
    ],
)
def test_not_a_complete_file(command):
    assert ce._scripts_from_bash(command) == []


def test_several_heredocs_and_nested_text():
    command = (
        "cat > outer.sh << 'OUTER'\ncat > inner.sh << EOF\nx\nEOF\nOUTER\n"
        "cat << 'EOF' > b.sh\nb\nEOF\n"
    )
    scripts = ce._scripts_from_bash(command)
    assert [s["filename"] for s in scripts] == ["outer.sh", "b.sh"]


def test_versions_that_start_the_same_are_all_kept(tmp_path):
    header = "#!/usr/bin/env python3\n" + "# licence " * 20
    scripts = ce.extract_scripts(
        chat(
            message(create_file("a.py", header + "old")),
            message(create_file("a.py", header + "new")),
            message(create_file("a.py", header + "new")),
        )
    )
    assert len(scripts) == 2
    ce.save_scripts(scripts, tmp_path)
    assert (tmp_path / "a.py").read_text().endswith("old")
    assert (tmp_path / "a_v2.py").read_text().endswith("new")


def test_unique_name():
    used = set()
    names = [ce.unique_name(n, used) for n in ("a.sh", "a_v2.sh", "a.sh", "A.sh")]
    assert names == ["a.sh", "a_v2.sh", "a_v3.sh", "A_v4.sh"]


# ── Command line ──────────────────────────────────────────────────────────────


def test_all_keeps_chats_with_the_same_title_apart(tmp_path, monkeypatch):
    export = tmp_path / "conversations.json"
    export.write_text(
        json.dumps(
            [
                chat(message(create_file("a.sh", "one")), name="Same"),
                chat(message(create_file("a.sh", "two")), name="Same"),
            ]
        )
    )
    out, scripts = tmp_path / "out", tmp_path / "scripts"
    run_cli(monkeypatch, export, "--all", "-o", out, "--scripts", scripts)
    assert len(list(out.glob("*.md"))) == 2
    assert (scripts / "000_Same" / "a.sh").read_text() == "one"
    assert (scripts / "001_Same" / "a.sh").read_text() == "two"


def test_list_and_export_by_name(tmp_path, monkeypatch, capsys):
    export = tmp_path / "conversations.json"
    export.write_text(
        json.dumps({"conversations": [chat(message(text("hi")), name="Garden plan")]})
    )
    run_cli(monkeypatch, export)
    assert "Garden plan" in capsys.readouterr().out

    out = tmp_path / "garden.md"
    run_cli(monkeypatch, export, "garden", "-o", out)
    assert out.read_text(encoding="utf-8").startswith("## Garden plan")

    with pytest.raises(SystemExit):
        run_cli(monkeypatch, export, "no such chat")


def test_tui_keeps_chats_with_the_same_title_apart(tmp_path, monkeypatch):
    class Answer:
        def __init__(self, value):
            self.ask = lambda: value

    class FakeQuestionary:
        Choice = staticmethod(lambda title, value: value)
        checkbox = staticmethod(lambda _prompt, choices: Answer(choices))
        text = staticmethod(lambda _prompt, default: Answer(str(tmp_path)))

    monkeypatch.setitem(sys.modules, "questionary", FakeQuestionary)
    ce.run_tui([chat(message(text(t)), name="Same") for t in ("one", "two")])
    assert "one" in (tmp_path / "2026-01-02_Same.md").read_text(encoding="utf-8")
    assert "two" in (tmp_path / "2026-01-02_Same_v2.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("cancel_at", ["inline", "separate", "directory", "output"])
def test_cancelling_any_tui_question_exports_nothing(tmp_path, monkeypatch, cancel_at):
    asked = []

    def answer(name, value):
        asked.append(name)
        # questionary returns None when the user presses Ctrl-C
        return SimpleNamespace(ask=lambda: None if name == cancel_at else value)

    def confirm(prompt, **_):
        return answer("inline" if "inline" in prompt else "separate", True)

    def ask_text(prompt, **_):
        name = "directory" if "Scripts" in prompt else "output"
        return answer(name, str(tmp_path / name))

    fake = SimpleNamespace(
        Choice=lambda title, value: value,
        checkbox=lambda _prompt, choices: answer("select", choices),
        confirm=confirm,
        text=ask_text,
    )
    monkeypatch.setitem(sys.modules, "questionary", fake)
    ce.run_tui([chat(message(create_file("a.sh", "x")))])
    assert asked[-1] == cancel_at
    assert list(tmp_path.iterdir()) == []


# ── Reading exports ───────────────────────────────────────────────────────────


def make_zip(path, *names, content=None):
    """Write a .zip that also has the other files of a real export."""
    if content is None:
        content = json.dumps([chat(message(text("Blåbär 🫐")), name="Zipped")])
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("users.json", "[]")
        for name in names:
            archive.writestr(name, content)
    return path


@pytest.mark.parametrize(
    "names",
    [
        ["conversations.json"],
        ["data-2026/conversations.json"],
        ["conversations.json", "__MACOSX/conversations.json"],
    ],
)
def test_zip_is_read_directly(tmp_path, monkeypatch, names):
    export = make_zip(tmp_path / "export.zip", *names)
    out = tmp_path / "out.md"
    run_cli(monkeypatch, export, "zipped", "-o", out)
    assert "Blåbär 🫐" in out.read_text(encoding="utf-8")
    # Nothing is unpacked next to the export
    assert {p.name for p in tmp_path.iterdir()} == {"export.zip", "out.md"}


def test_zip_is_recognised_by_content_not_name(tmp_path):
    export = make_zip(tmp_path / "download", "conversations.json")
    assert ce.load_export(export)[0]["name"] == "Zipped"


def corrupt_zip(path):
    make_zip(path, "conversations.json", content="[" + " " * 1000 + "]")
    data = bytearray(path.read_bytes())
    at = data.index(b"conversations.json") + len("conversations.json")
    data[at : at + 4] = b"\xff" * 4
    path.write_bytes(data)


@pytest.mark.parametrize(
    ("write", "reason"),
    [
        (lambda p: make_zip(p), "found 0"),
        (lambda p: make_zip(p, "a/conversations.json", "b/conversations.json"), "2"),
        (lambda p: make_zip(p, "conversations.json", content="{"), "Expecting"),
        (lambda p: make_zip(p, "conversations.json", content="{}"), "Unexpected JSON"),
        (corrupt_zip, "cannot read"),
        (lambda p: p.write_bytes(b"\xff\xfe not an export"), "decode"),
        (lambda p: p.mkdir(), "directory"),
    ],
)
def test_unreadable_export_gives_a_clear_error(
    tmp_path, monkeypatch, capsys, write, reason
):
    export = tmp_path / "export.zip"
    write(export)
    with pytest.raises(SystemExit) as error:
        run_cli(monkeypatch, export)
    assert error.value.code == 1
    output = capsys.readouterr().out
    assert "Error: cannot read" in output
    assert reason in output
