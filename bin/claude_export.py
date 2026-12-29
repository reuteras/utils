#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "questionary>=2.0",
# ]
# ///
"""
claude_export.py — Export Claude.ai conversations to Markdown.

The export can be given as the .zip file from Claude.ai or as the conversations.json
in it.

Usage:
    uv run claude_export.py export.zip --tui              # interactive TUI (recommended)

    python3 claude_export.py conversations.json           # list all conversations
    python3 claude_export.py conversations.json 2         # export by index
    python3 claude_export.py conversations.json "Mounjaro"  # export by name search
    python3 claude_export.py conversations.json --all     # export all conversations
    python3 claude_export.py conversations.json 2 -o ~/notes/mounjaro.md  # custom path
    python3 claude_export.py conversations.json 2 --scripts ./scripts/    # save scripts to dir
    python3 claude_export.py conversations.json 2 --inline-scripts        # scripts inline in markdown
    python3 claude_export.py conversations.json 2 --scripts ./s/ --inline-scripts  # both
"""

import argparse
import json
import re
import sys
import zipfile
import zlib
from datetime import datetime
from pathlib import Path, PurePosixPath

# The file with all conversations in an export .zip
EXPORT_MEMBER = "conversations.json"

_EXT_LANG: dict[str, str] = {
    ".py": "python",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".js": "javascript",
    ".ts": "typescript",
    ".jsx": "javascript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".md": "markdown",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".toml": "toml",
    ".ini": "ini",
    ".html": "html",
    ".css": "css",
    ".sql": "sql",
}


# ── Helpers ───────────────────────────────────────────────────────────────────


def ext_to_lang(path: str) -> str:
    """Get language based on extension."""
    return _EXT_LANG.get(Path(path).suffix.lower(), "")


# ── Parsing ────────────────────────────────────────────────────────────────────


def read_export(path: Path) -> bytes:
    """Return the conversations JSON from a JSON file or an export .zip file."""
    if not zipfile.is_zipfile(path):
        return path.read_bytes()
    with zipfile.ZipFile(path) as archive:
        # Usually at the top level, but one level down if it was zipped again
        names = [
            n for n in archive.namelist() if PurePosixPath(n).name == EXPORT_MEMBER
        ]
        # macOS adds a "__MACOSX" folder with metadata when it creates a .zip
        names = [n for n in names if not n.startswith("__MACOSX/")]
        if len(names) != 1:
            raise ValueError(
                f"expected one {EXPORT_MEMBER} in the .zip file, found {len(names)}"
            )
        try:
            return archive.read(names[0])
        except (RuntimeError, zlib.error) as e:  # encrypted or damaged
            raise ValueError(str(e)) from e


def load_export(path: Path) -> list[dict]:
    """Load the conversations from an export, either .zip or JSON."""
    data = json.loads(read_export(path).decode("utf-8"))
    if isinstance(data, dict):
        for key in ("conversations", "chats", "data"):
            if key in data and isinstance(data[key], list):
                return data[key]
    if isinstance(data, list):
        return data
    raise ValueError("Unexpected JSON structure — expected a list of conversations.")


def get_blocks(message: dict) -> list[dict]:
    """Return the content blocks of a message, tolerating null content."""
    return [b for b in message.get("content") or [] if isinstance(b, dict)]


def get_text_blocks(message: dict) -> list[dict]:
    """
    Return every non-empty text block of a message, in order.

    A reply that uses tools has several: text before, between and after the
    tool calls. Old exports have no content blocks, only a top-level text.
    """
    blocks = [
        b
        for b in get_blocks(message)
        if b.get("type") == "text" and (b.get("text") or "").strip()
    ]
    if not blocks and (message.get("text") or "").strip():
        blocks = [
            {
                "type": "text",
                "text": message["text"],
                "citations": message.get("citations"),
            }
        ]
    return blocks


def get_attachments(message: dict) -> list[tuple[str, str]]:
    """Return (file name, extracted text) for each file attached to a message."""
    found: dict[str, str] = {}
    for item in (message.get("attachments") or []) + (message.get("files") or []):
        name = item.get("file_name") or "attachment"
        content = item.get("extracted_content") or ""
        # The same file can be listed in both; keep the entry that has the text
        if content or name not in found:
            key, n = name, 2
            while found.get(key) and found[key] != content:
                key, n = f"{name} ({n})", n + 1
            found[key] = content
    return list(found.items())


def count_messages(chat: dict) -> int:
    """Count the messages that have text or attachments."""
    return sum(
        1
        for m in chat.get("chat_messages") or []
        if any(clean_text(b["text"]) for b in get_text_blocks(m)) or get_attachments(m)
    )


def extract_search_links(messages: list[dict]) -> dict[str, str]:
    """Collect URL → title pairs from all web_search tool_result blocks."""
    links: dict[str, str] = {}
    for msg in messages:
        for block in get_blocks(msg):
            if block.get("type") == "tool_result" and block.get("name") == "web_search":
                items = block.get("content")
                for item in items if isinstance(items, list) else []:
                    if isinstance(item, dict) and item.get("type") == "knowledge":
                        url = (item.get("url") or "").strip()
                        title = re.sub(r"\s+", " ", item.get("title") or url).strip()
                        if url:
                            links[url] = title
    return links


def clean_text(text: str) -> str:
    """Strip artefacts from the Claude export format."""
    text = re.sub(
        r"```\nThis block is not supported on your current device yet\.\n```\n*",
        "",
        text,
    )
    return text.strip()


# ── Script extraction ─────────────────────────────────────────────────────────

# The first line of a heredoc that writes a file, in either order and with the
# marker unquoted, single-quoted or double-quoted:
#   cat << 'EOF' > /path/file   and   cat > /path/file <<EOF
# Appending (>>) is not matched: the text is only part of a file.
_MARKER = r"<<(?P<dash{n}>-?)[ \t]*(?P<q{n}>['\"]?)(?P<marker{n}>\w+)(?P=q{n})"
_TARGET = r">[ \t]*(?P<path{n}>'[^'\n]+'|\"[^\"\n]+\"|[^\s<>|;&'\"]+)"
_HEREDOC = re.compile(
    r"\bcat[ \t]*(?:"
    + (_MARKER + r"[ \t]*" + _TARGET).replace("{n}", "1")
    + "|"
    + (_TARGET + r"[ \t]*" + _MARKER).replace("{n}", "2")
    + r")[^\n]*\n"
)


def _scripts_from_bash(command: str) -> list[dict]:
    """
    Get the files a bash command writes with heredocs.

    The text is returned as written; variables in an unquoted heredoc are not
    expanded.
    """
    found = []
    pos = 0
    while m := _HEREDOC.search(command, pos):
        n = "1" if m["marker1"] else "2"
        path = m[f"path{n}"].strip("'\"")
        tabs = r"\t*" if m[f"dash{n}"] else ""
        # Only a line with nothing but the marker ends the heredoc
        end = re.compile(rf"^{tabs}{re.escape(m[f'marker{n}'])}$", re.MULTILINE).search(
            command, m.end()
        )
        if not end:
            pos = m.end()
            continue
        pos = end.end()
        content = command[m.end() : end.start()].removesuffix("\n")
        if tabs:
            content = re.sub(r"^\t+", "", content, flags=re.MULTILINE)
        found.append(
            {
                "filename": Path(path).name,
                "path": path,
                "content": content,
                "source": "bash_heredoc",
            }
        )
    return found


def extract_scripts(chat: dict) -> list[dict]:
    """Return list of {filename, path, content, source} from create_file and bash heredocs."""
    scripts: list[dict] = []
    seen: set[tuple[str, str]] = set()

    for msg in chat.get("chat_messages") or []:
        for block in get_blocks(msg):
            if block.get("type") != "tool_use":
                continue
            name = block.get("name", "")
            inp = block.get("input") or {}

            if name == "create_file":
                path = inp.get("path", "")
                content = inp.get("file_text", "")
                if path and content:
                    key = (path, content)
                    if key not in seen:
                        seen.add(key)
                        scripts.append(
                            {
                                "filename": Path(path).name,
                                "path": path,
                                "content": content,
                                "source": "create_file",
                            }
                        )

            elif name == "bash_tool":
                for entry in _scripts_from_bash(inp.get("command") or ""):
                    key = (entry["path"], entry["content"])
                    if key not in seen:
                        seen.add(key)
                        scripts.append(entry)

    return scripts


def fenced(content: str, lang: str = "") -> str:
    """Wrap content in a code fence longer than any backtick run inside it."""
    longest = max((len(run) for run in re.findall(r"`+", content)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{content}\n{fence}"


def format_inline_script(block: dict) -> str | None:
    """Render a create_file or bash heredoc tool_use block as a markdown fenced code block."""
    name = block.get("name", "")
    inp = block.get("input") or {}

    if name == "create_file":
        path = inp.get("path", "")
        content = inp.get("file_text", "")
        if not (path and content):
            return None
        lang = ext_to_lang(path)
        return f"**`{Path(path).name}`**\n\n{fenced(content, lang)}"

    if name == "bash_tool":
        parts = []
        for entry in _scripts_from_bash(inp.get("command") or ""):
            lang = ext_to_lang(entry["path"])
            parts.append(
                f"**`{entry['filename']}`**\n\n{fenced(entry['content'], lang)}"
            )
        return "\n\n".join(parts) if parts else None

    return None


def unique_name(filename: str, used: set[str]) -> str:
    """
    Return filename, or name_v2.ext, name_v3.ext, … if it is already used.

    Names are compared case-insensitively, as macOS and Windows do.
    """
    stem, suffix = Path(filename).stem, Path(filename).suffix
    candidate, n = filename, 2
    while candidate.lower() in used:
        candidate, n = f"{stem}_v{n}{suffix}", n + 1
    used.add(candidate.lower())
    return candidate


def save_scripts(scripts: list[dict], out_dir: Path) -> None:
    """Save scripts to files."""
    out_dir.mkdir(parents=True, exist_ok=True)
    used: set[str] = set()
    for entry in scripts:
        dest = out_dir / unique_name(entry["filename"], used)
        dest.write_text(entry["content"], encoding="utf-8")
        print(f"  ✓ Script  → {dest}")


# ── Citation injection ─────────────────────────────────────────────────────────


def apply_citations(text: str, citations: list[dict] | None) -> str:
    """
    Insert inline markdown links using the start_index/end_index offsets
    stored in each citation entry.

    The export format stores citations as:
        {"start_index": N, "end_index": N,
         "details": {"type": "web_search_citation", "url": "https://..."}}

    We sort descending by start_index so that inserting from the end of the
    string doesn't shift the indices of earlier spans. The offsets refer to the
    text as exported, so call this before stripping or cleaning it.

    Markdown links cannot nest: of citations that overlap, only the first is
    linked.
    """
    if not citations:
        return text

    unique: list[dict] = []
    covered = 0
    for cit in sorted(citations, key=lambda c: c.get("start_index") or 0):
        url = (cit.get("details") or {}).get("url")
        s, e = cit.get("start_index"), cit.get("end_index")
        if not url or s is None or e is None or e <= s or e > len(text):
            continue
        if s >= covered:
            unique.append(cit)
            covered = e

    # Apply from the end so earlier indices stay valid
    for cit in reversed(unique):
        url = cit["details"]["url"]
        s, e = cit["start_index"], cit["end_index"]
        span = text[s:e]
        # Avoid double-linking (span already contains a markdown link)
        if "](" in span:
            continue
        text = text[:s] + f"[{span}]({url})" + text[e:]

    return text


# ── Formatting ─────────────────────────────────────────────────────────────────


def format_date(iso: str | None) -> str:
    """Format date."""
    iso = iso or ""
    try:
        return datetime.fromisoformat(iso).strftime("%Y-%m-%d")
    except ValueError:
        return iso[:10]


_FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")


def downshift_headings(text: str) -> str:
    """
    Move headings down one level (## → ###), except inside code fences,
    where a leading # is usually a comment.
    """
    lines = text.split("\n")
    fence = ""
    for i, line in enumerate(lines):
        m = _FENCE.match(line)
        if fence:
            if m and m[1].startswith(fence) and not m[2].strip():
                fence = ""
        elif m and not (m[1][0] == "`" and "`" in m[2]):
            fence = m[1]
        elif re.match(r"#{1,5} ", line):
            lines[i] = "#" + line
    return "\n".join(lines)


def format_attachment(name: str, content: str) -> str:
    """Render an attached file: its name, and its text if the export has it."""
    header = f"**📎 `{name}`**"
    return f"{header}\n\n{fenced(content, ext_to_lang(name))}" if content else header


def message_parts(msg: dict, inline_scripts: bool) -> list[str]:
    """Return the Markdown parts of a message, in their original order."""
    is_assistant = msg.get("sender") == "assistant"
    parts: list[str] = []

    blocks = get_blocks(msg)
    text_blocks = get_text_blocks(msg)
    if text_blocks and text_blocks[0] not in blocks:
        blocks = text_blocks + blocks  # text only at the top level

    for block in blocks:
        if block.get("type") == "text":
            text = block.get("text") or ""
            if is_assistant:
                text = apply_citations(text, block.get("citations"))
            text = clean_text(text)
            if is_assistant:
                # Keep headings below the H3 speaker headers
                text = downshift_headings(text)
            parts.append(text)
        elif block.get("type") == "tool_use" and inline_scripts and is_assistant:
            parts.append(format_inline_script(block) or "")

    parts += [format_attachment(name, text) for name, text in get_attachments(msg)]
    return [p for p in parts if p]


def conversation_to_markdown(chat: dict, inline_scripts: bool = False) -> str:
    """Create markdown from conversation."""
    title = chat.get("name") or "Untitled"
    created = format_date(chat.get("created_at"))
    messages = chat.get("chat_messages") or []
    links = extract_search_links(messages)

    lines: list[str] = []
    # H2 so the document can be pasted under an existing H1
    lines.append(f"## {title}")
    lines.append(f"\n*Exported from Claude.ai — {created}*\n")
    lines.append("---\n")

    for msg in messages:
        parts = message_parts(msg, inline_scripts)
        if not parts:
            continue
        body = "\n\n".join(parts)
        if msg.get("sender") == "human":
            lines.append(f"### 🧑 User\n\n{body}\n")
        elif msg.get("sender") == "assistant":
            lines.append(f"### 🤖 Claude\n\n{body}\n")

    if links:
        lines.append("---\n\n### 🔗 Referenced Links\n")
        for url, link_title in links.items():
            lines.append(f"- [{link_title}]({url})")

    return "\n".join(lines)


# ── Listing ────────────────────────────────────────────────────────────────────


def list_conversations(chats: list[dict]) -> None:
    """List conversations."""
    if not chats:
        print("No conversations found in export file.")
        return

    print(f"\n{'#':>4}  {'Date':<12}  {'Messages':>8}  Title")
    print("─" * 72)
    for i, chat in enumerate(chats):
        name = chat.get("name") or "(untitled)"
        date = format_date(chat.get("created_at", ""))
        print(f"{i:>4}  {date:<12}  {count_messages(chat):>8}  {name}")
    print()


# ── Export ─────────────────────────────────────────────────────────────────────


def find_chat(chats: list[dict], selector: str) -> tuple[int, dict]:
    """Return (index, chat) by numeric index or case-insensitive name search."""
    if selector.isdigit():
        idx = int(selector)
        if idx >= len(chats):
            print(f"Error: index {idx} out of range (0–{len(chats) - 1}).")
            sys.exit(1)
        return idx, chats[idx]

    needle = selector.lower()
    matches = [
        (i, c) for i, c in enumerate(chats) if needle in (c.get("name") or "").lower()
    ]
    if not matches:
        print(f"No conversation found matching '{selector}'.")
        sys.exit(1)
    if len(matches) > 1:
        print(f"Multiple matches for '{selector}':")
        for i, c in matches:
            print(f"  [{i}] {c.get('name')}")
        print("Use the numeric index to be specific.")
        sys.exit(1)
    return matches[0]


def export_chat(
    chat: dict,
    output_path: Path,
    inline_scripts: bool = False,
    scripts_dir: Path | None = None,
) -> None:
    """Export chats."""
    md = conversation_to_markdown(chat, inline_scripts=inline_scripts)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(md, encoding="utf-8")
    print(f"✓ Exported → {output_path}")
    if scripts_dir is not None:
        scripts = extract_scripts(chat)
        if scripts:
            save_scripts(scripts, scripts_dir)
        else:
            print("  (no scripts found in this conversation)")


def safe_filename(name: str) -> str:
    """Make filename safe."""
    name = re.sub(r"[^\w\s-]", "", name).strip()
    name = re.sub(r"\s+", "_", name)
    return name[:80] or "untitled"


# ── TUI ────────────────────────────────────────────────────────────────────────


def _build_choices(chats: list[dict]) -> list:
    import questionary

    choices = []
    for i, chat in enumerate(chats):
        name = chat.get("name") or "(untitled)"
        date = format_date(chat.get("created_at", ""))
        title = name[:55] + ("…" if len(name) > 55 else "")
        label = f"{i:>4}  {date:<12}  {count_messages(chat):>4} msgs  {title}"
        choices.append(questionary.Choice(title=label, value=i))
    return choices


def _prompt_scripts_options() -> tuple[bool, Path | None] | None:
    """Return (inline, scripts directory), or None if the user cancelled."""
    import questionary

    inline = questionary.confirm(
        "Include scripts inline in markdown?", default=False
    ).ask()
    if inline is None:
        return None
    separate = questionary.confirm(
        "Export scripts as separate files?", default=False
    ).ask()
    if separate is None:
        return None
    scripts_dir = None
    if separate:
        dir_str = questionary.text(
            "Scripts output directory:", default="./scripts"
        ).ask()
        if dir_str is None:
            return None
        scripts_dir = Path(dir_str)
    return inline, scripts_dir


def _prompt_output_dir() -> "Path | None":
    import questionary

    dir_str = questionary.text(
        "Markdown output directory:", default=str(Path.cwd())
    ).ask()
    return Path(dir_str) if dir_str is not None else None


def run_tui(chats: list[dict]) -> None:
    try:
        import questionary
    except ImportError:
        print(
            "Error: questionary is required for --tui. Install with: pip install questionary"
        )
        print("Or run via: uv run claude_export.py ... --tui")
        sys.exit(1)

    if not chats:
        print("No conversations found in export file.")
        return

    choices = _build_choices(chats)
    selected_indices: list[int] | None = questionary.checkbox(
        "Select conversations to export  (Space = toggle, Enter = confirm, Ctrl-C = quit):",
        choices=choices,
    ).ask()

    if not selected_indices:
        print("No conversations selected.")
        return

    selected = [(i, chats[i]) for i in selected_indices]

    inline_scripts = False
    scripts_dir: Path | None = None
    if any(extract_scripts(chat) for _, chat in selected):
        print(
            f"\n{sum(1 for _, c in selected if extract_scripts(c))} of the selected conversation(s) contain scripts.\n"
        )
        options = _prompt_scripts_options()
        if options is None:
            return
        inline_scripts, scripts_dir = options

    out_dir = _prompt_output_dir()
    if out_dir is None:
        return
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"\nExporting {len(selected)} conversation(s) to {out_dir}/\n")
    used: set[str] = set()
    for i, chat in selected:
        name = chat.get("name") or f"conversation_{i}"
        slug = safe_filename(name)
        date = format_date(chat.get("created_at", ""))
        filename = unique_name(f"{date}_{slug}.md", used)
        chat_scripts_dir = (scripts_dir / f"{i:03d}_{slug}") if scripts_dir else None
        export_chat(
            chat,
            out_dir / filename,
            inline_scripts=inline_scripts,
            scripts_dir=chat_scripts_dir,
        )

    print(f"\nDone. Exported {len(selected)} conversation(s).")


# ── CLI ────────────────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export Claude.ai conversations from a data export to Markdown.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "file",
        type=Path,
        help="Path to the Claude.ai export: the .zip file or conversations.json",
    )
    parser.add_argument(
        "selector",
        nargs="?",
        help="Conversation index (0-based) or name search string",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output file path (default: ./<safe_title>.md)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Export all conversations (use -o to set output directory)",
    )
    parser.add_argument(
        "--scripts",
        metavar="DIR",
        type=Path,
        help="Extract scripts (create_file / bash heredocs) and save them to DIR",
    )
    parser.add_argument(
        "--inline-scripts",
        action="store_true",
        help="Render scripts as fenced code blocks inline in the markdown export",
    )
    parser.add_argument(
        "--tui",
        action="store_true",
        help="Launch interactive TUI for selecting and exporting conversations (requires uv run)",
    )
    args = parser.parse_args()

    if not args.file.exists():
        print(f"Error: file not found: {args.file}")
        sys.exit(1)

    try:
        chats = load_export(args.file)
    except (OSError, ValueError, zipfile.BadZipFile) as e:
        print(f"Error: cannot read {args.file}: {e}")
        sys.exit(1)

    if args.tui:
        run_tui(chats)
        return

    if not args.selector and not args.all:
        list_conversations(chats)
        return

    if args.all:
        out_dir = args.output or Path(".")
        out_dir.mkdir(parents=True, exist_ok=True)
        for i, chat in enumerate(chats):
            name = chat.get("name") or f"conversation_{i}"
            slug = safe_filename(name)
            filename = f"{i:03d}_{slug}.md"
            scripts_dir = (args.scripts / f"{i:03d}_{slug}") if args.scripts else None
            export_chat(
                chat,
                out_dir / filename,
                inline_scripts=args.inline_scripts,
                scripts_dir=scripts_dir,
            )
        print(f"\nExported {len(chats)} conversations to {out_dir}/")
        return

    idx, chat = find_chat(chats, args.selector)
    name = chat.get("name") or f"conversation_{idx}"
    out_path = args.output or Path(f"{safe_filename(name)}.md")
    export_chat(
        chat,
        out_path,
        inline_scripts=args.inline_scripts,
        scripts_dir=args.scripts,
    )


if __name__ == "__main__":
    """Main function."""
    main()
