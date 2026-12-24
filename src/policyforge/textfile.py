"""Text this tool writes ends its lines with LF on every platform.

`Path.write_text` opens the file in text mode with universal newlines, and
on Windows that turns every `\\n` into `\\r\\n` on the way out. Every
markdown writer here passed `encoding="utf-8"` and none passed `newline`,
so a Standard drafted on Windows, a page pulled from Confluence on Windows,
or a revision `edit-topic --apply` wrote into `docs/` arrived with CRLF —
and `mdformat`, which the repository's own gate runs over every markdown
file, rejects any file containing a CR. The tool produced files its own
check then failed on, and only on the platform the check could not see
from CI. `.gitattributes` fixes what git checks *out*; it says nothing
about what a program writes, and `output/` is not tracked at all.

One function rather than a `newline=` argument at each site, because the
site that forgets is the one that ships. `tests/test_lf_output.py` holds
the writers to it.
"""

from __future__ import annotations

from pathlib import Path


def normalize_newlines(text: str) -> str:
    """`text` with every `\\r\\n` and bare `\\r` folded to `\\n`.

    What `write_text_lf` writes, exposed so a caller can compare text it is
    about to write against a file it reads back through universal newlines
    — `Path.read_text` folds CRLF on the way in, and a comparison against
    the unfolded string reads an unchanged file as changed every time.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def write_text_lf(path: Path, text: str) -> Path:
    """Write `text` to `path` as UTF-8 with LF line endings, whatever the OS, or leave it alone.

    Incoming `\\r\\n` and bare `\\r` are folded to `\\n` first. Markdown that
    reaches this function has been through a model reply, a Confluence
    page, or a file a person edited, any of which can carry CRLF, and the
    guarantee callers want is "no CR in the file", not "no CR added".

    **A write that can't finish leaves what was there** (848): the previous
    bytes, or no file where there was none. The text is encoded before anything
    on disk changes, and written as a new file moved over `path`. Opening `path`
    for writing emptied it first, so text no encoding takes, a lone surrogate,
    left a Standard at 0 bytes.

    **A hard link or a symlink at `path` is replaced by a regular file, not
    written through** (#319). Opening it for writing changed the other file too:
    a licensed catalog written to an `--out` hard-linked into the bundled
    `data/frameworks/` landed in the bundled file that way, with exit 0 (measured
    on Windows and Linux). Moving a new file over the name replaces the directory
    entry only, so the other file keeps its bytes. A link through `/dev` or `/proc`
    is the exception: see `through_the_system`.
    """
    return replace_bytes(path, normalize_newlines(text).encode("utf-8"))


#: Where a link stands for a stream or a descriptor, not for a file a person keeps.
_SYSTEM_DIRECTORIES = ("/dev/", "/proc/")

#: Windows' extended-length prefix, and its form for a share.
_EXTENDED = "\\\\?\\"
_EXTENDED_SHARE = _EXTENDED + "UNC\\"


def _link_target(target: str) -> str:
    """A link's target as `os.path.realpath` names a path it wasn't handed in extended form.

    On Windows `os.readlink` gives an absolute target in extended-length form, the prefix
    `_EXTENDED` before the drive or `_EXTENDED_SHARE` before a share (Python 3.8 on), and
    `realpath` keeps a prefix it is handed. Read as given, the second link of a chain never
    started with a directory named without one, so a link to a link through the system was
    replaced and the file the chain ends at stayed empty (1155, trial 3 on Windows). The
    prefix comes off only before a drive's root (`C:\\`) or a share: a target with no other
    absolute name, such as a volume's `\\\\?\\Volume{...}\\` or a bare `\\\\?\\D:`, is kept
    whole, since without its prefix it would read as relative (`D:` names the drive's current
    folder). Elsewhere the target is as given: on POSIX that prefix is an ordinary relative
    name.
    """
    import os

    if os.name == "nt":
        if target.startswith(_EXTENDED_SHARE):
            return "\\\\" + target[len(_EXTENDED_SHARE) :]
        rest = target[len(_EXTENDED) :]
        drive = rest[:1].isascii() and rest[:1].isalpha() and rest[1:2] == ":"
        if target.startswith(_EXTENDED) and drive and rest[2:3] == "\\":
            return rest
    return target


def through_the_system(path: Path) -> bool:
    """Whether `path` follows a link kept in `/dev` or `/proc`, as `/dev/stdout` does.

    Such a link stats as what it points at, so with stdout sent to a file it reads as a regular
    file. Moved over as root, the text went to a new file at `/dev/stdout` and the redirected
    file stayed empty, with exit 0 (eng5 at PR 853). Only links count: a file in `/dev/shm` is a
    file, and a link to one is a link to a file. Each target is read through `_link_target`.
    """
    import os

    name = os.fspath(path)
    for _ in range(40):  # Linux follows no more than this.
        name = os.path.join(os.path.realpath(os.path.dirname(name) or "."), os.path.basename(name))
        try:
            target = _link_target(os.readlink(name))
        except OSError:
            return False
        if name.startswith(_SYSTEM_DIRECTORIES):
            return True
        name = os.path.join(os.path.dirname(name), target)
    return False


#: The kernel's list of what is mounted where, as this process sees it.
_MOUNTS = "/proc/self/mountinfo"


def _mounted_on_its_own(path: Path) -> bool:
    """Whether `path` is a mount point, by the kernel's list. Comparing `st_dev` with the directory
    wouldn't do: a file bound from the same filesystem has the same one. No list, as on macOS and
    Windows, reads as no. The list is bytes in no encoding. It parts fields at a space and lines at
    a newline, and escapes only those, a tab and a backslash, so any other white space belongs to a
    name."""
    import os

    try:
        with open(_MOUNTS, "rb") as mounts:
            points = {line.split(b" ")[4] for line in mounts}
    except OSError:
        return False
    name = os.fsencode(
        os.path.join(os.path.realpath(os.path.dirname(path) or "."), os.path.basename(path))
    )
    for character, escaped in (
        (b"\\", b"\\134"),
        (b" ", b"\\040"),
        (b"\t", b"\\011"),
        (b"\n", b"\\012"),
    ):
        name = name.replace(character, escaped)
    return name in points


def refuse_what_a_move_would(path: Path) -> None:
    """Raise if a move over the existing file `path` would be refused for what has hold of it.
    Nothing is moved, and nothing about the file changes.

    **A file mounted on its own**, as `docker run -v ./x.md:/out/x.md` makes one: `rename` says
    `EBUSY`, and as root nothing else has refused by then (eng3 at PR 853). **On Windows, a file
    another program has open**, whatever that program lets others do. Opening it with nothing
    shared asks that; `open` can't ask for no sharing, hence `_winapi`.

    Moving the file onto itself asked neither. Linux returns early for the same file, Windows
    passed a holder that shares deletion, `tail -f` for one, and took the case of the name it was
    given (eng3 and eng5 at PR 853). This still isn't the move's own answer, as measured there.
    It passes and the move refuses for a handle that asks for none of reading, writing, running or
    deleting the file, and for a file mounted on its own reached by another name, as through its
    directory itself or a second mount of it. It refuses and the move goes for a holder of the
    file's other hard-link name, a writable view mapped before its handles closed, and a mount
    since covered by another over its directory.
    """
    import errno
    import os

    if _mounted_on_its_own(path):
        raise OSError(errno.EBUSY, os.strerror(errno.EBUSY), str(path))
    if os.name != "nt":
        return
    import _winapi

    handle = _winapi.CreateFile(
        os.fspath(path),
        _winapi.GENERIC_WRITE,
        0,
        _winapi.NULL,
        _winapi.OPEN_EXISTING,
        0,
        _winapi.NULL,
    )
    _winapi.CloseHandle(handle)


def temporary_beside(path: Path) -> Path:
    """A name for the new file `replace_bytes` writes, unused, in `path`'s directory. Only the
    start of `path`'s name, or a name a directory takes would be too long here."""
    import secrets

    return path.parent / f".{path.name[:40]}.{secrets.token_hex(6)}.tmp"


def replace_bytes(path: Path, data: bytes) -> Path:
    """Write `data` to a new file beside `path`, then move it over `path`.

    The new file is created in the same directory, so `os.replace` stays on
    one filesystem and doesn't fall back to a copy. It's opened like any
    other new file, so the umask applies. A `path` that already exists lends
    it its mode, before it holds anything. If anything fails, the new file is
    removed and `path` is left as it was.

    Three things at `path` aren't moved over. **A file that can't be written** is
    refused by its own name, as opening it was: `os.replace` asks only the
    directory, so on Linux a file a person made read-only would go, and on
    Windows the refusal named the new file and left it, read-only, undeletable.
    **What isn't a regular file** is opened and written, once the caller has
    encoded: moved over as root, `/dev/null` would stop being a device, and a
    directory's error should name the directory. **A link through the system**
    (`through_the_system`) is opened and written the same way.
    """
    import contextlib
    import errno
    import os
    import stat

    mode = None
    with contextlib.suppress(OSError):
        mode = os.stat(path).st_mode
    if through_the_system(path) or (mode is not None and not stat.S_ISREG(mode)):
        with path.open("wb") as handle:
            handle.write(data)
        return path
    if mode is not None and not os.access(path, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
    temporary = temporary_beside(path)
    try:
        with temporary.open("xb") as handle:
            if mode is not None:
                with contextlib.suppress(OSError):
                    os.chmod(temporary, stat.S_IMODE(mode))
            handle.write(data)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise
    return path


#: The byte-order mark some editors and Windows PowerShell 5.1 (`Out-File`,
#: `Set-Content -Encoding utf8`) put at the start of a UTF-8 file.
BOM = "\ufeff"


def without_bom(text: str) -> str:
    """`text` without one leading U+FEFF, if it has one."""
    return text[1:] if text.startswith(BOM) else text


def loads_frontmatter(text: str):
    """`frontmatter.loads(text)`, with one leading BOM dropped first (#424).

    A BOM hides the `---` that opens the frontmatter, so the whole block was
    read as body: `export-confluence` (until 1.9) published it as page text, and
    `read_synthesis` returned no metadata, losing a licensed synthesis's
    `content_class`. **The one frontmatter reader**: every module parses
    frontmatter through this, and `tests/test_frontmatter_bom.py` fails on a
    direct `frontmatter.loads` or `frontmatter.load` anywhere else. The bytes
    on disk are left as they are (80's ruling on #424)."""
    import frontmatter

    return frontmatter.loads(without_bom(text))


def _frontmatter_split(text: str) -> tuple[str, str] | None:
    """`(before, body)` of `text`, cut where the block `loads_frontmatter`
    reads ends, by that reader's own steps: one leading BOM dropped, leading
    white space skipped (`frontmatter.parse` strips the text before it looks
    for a fence), the handler `frontmatter` itself picks, and that handler's
    split. `before + body == text`. None when that reader finds no block: no
    fence where it looks, or an opening fence it never finds closed (1052)."""
    import frontmatter

    stripped = without_bom(text).lstrip()
    handler = frontmatter.detect_format(stripped, frontmatter.handlers)
    if handler is None:
        return None
    try:
        _metadata, body = handler.split(stripped)
    except ValueError:
        return None
    return text[: len(text) - len(body)], body


def frontmatter_body(text: str) -> str:
    """The body of `text` exactly as written: everything after the frontmatter
    block that `loads_frontmatter` reads, unstripped, or all of `text` when
    that reader finds no block (including an opening fence that is never
    closed). The two read one shape (1052): a blank line, a space or a BOM and
    a blank line before the fence is read as the block's by both. A writer that
    edits the body in place splits here, so the frontmatter's bytes are never
    re-serialized."""
    split = _frontmatter_split(text)
    return text if split is None else split[1]


def unclosed_frontmatter(text: str) -> bool:
    """Whether `text` opens, where `loads_frontmatter` looks, with a fence that
    reader never finds closed: it reads no keys and the whole text as body, so
    a writer that keeps "the frontmatter" has none to keep (1052)."""
    import frontmatter

    stripped = without_bom(text).lstrip()
    return (
        frontmatter.detect_format(stripped, frontmatter.handlers) is not None
        and _frontmatter_split(text) is None
    )
