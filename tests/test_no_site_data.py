"""Static guarantee that no site data reaches this public repository.

The device stores the site's own information and hands it back on every poll: the four output names
are room names, the four input names are source names, and the network body carries the LAN
address and MAC. Any of it committed here is published.

Two layers:

* **Addresses.** Only documentation and loopback ranges are allowed to appear in any committed
  file. A real RFC1918 address that is not one of the fixtures' invented ones fails.
* **Named terms.** If ``local/site-terms.txt`` exists, in this checkout or, from a worktree, in
  the main checkout, it is read as a newline-separated denylist and every term is searched for,
  case-insensitively. That file is gitignored, so the denylist itself never enters the repo --
  which is the whole point, since the terms are the secret. Without it, the guard says it is
  INACTIVE.

The method matters as much as the check. Auditing by grepping for values already known misses
whatever was not thought of; this enumerates every committed file instead.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

#: The gitignored denylist, relative to a checkout's root.
DENYLIST = Path("local") / "site-terms.txt"

#: Addresses that may appear. 10.0.0.x and 255.255.255.0 are the fake device's invented network,
#: 192.0.2.x is the TEST-NET-1 documentation range, and 127.0.0.1 is loopback.
ALLOWED_ADDRESSES = {
    "127.0.0.1",
    "0.0.0.0",
    "255.255.255.0",
    "10.0.0.1",
    "10.0.0.254",
}
ALLOWED_PREFIXES = ("192.0.2.", "198.51.100.", "203.0.113.")

_RFC1918 = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
)
_MAC = re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b")

#: Invented MACs used by the fake device and the tests. Anything else that looks like one is
#: suspect, and must be justified by being added here deliberately rather than by loosening the
#: pattern -- widening the check to make a failure go away is how a real one gets through.
ALLOWED_MACS = {
    "AA:BB:CC:DD:EE:FF",  # the fake matrix
    "11:22:33:44:55:66",  # a deliberately *different* unit, for the reconfigure-mismatch test
}

TEXT_SUFFIXES = {".py", ".md", ".json", ".yaml", ".yml", ".toml", ".txt", ".cfg", ".ini", ""}


def _git(*args: str) -> list[str]:
    result = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def _tracked_files() -> list[Path]:
    """Everything that is committed *or about to be*.

    Untracked-but-not-ignored files are included deliberately. A guard that only looked at what
    is already committed would first complain one commit after the leak, which is exactly too
    late. Enumerating the whole set also beats grepping for values already suspected -- that is
    the method that produced three separate misses in an earlier repository audit.
    """
    paths = [*_git("ls-files"), *_git("ls-files", "--others", "--exclude-standard")]
    return [ROOT / line for line in dict.fromkeys(paths)]


def _readable(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in TEXT_SUFFIXES


def _contents() -> list[tuple[Path, str]]:
    out = []
    for path in _tracked_files():
        if not _readable(path):
            continue
        try:
            out.append((path, path.read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            continue
    return out


def test_the_audit_enumerates_a_real_set_of_files() -> None:
    """A guard that scans nothing passes forever."""
    scanned = _contents()
    assert len(scanned) > 5
    assert any(path.name == "client.py" for path, _ in scanned)


def test_no_private_network_address_is_committed() -> None:
    offenders = []
    for path, text in _contents():
        for number, line in enumerate(text.splitlines(), start=1):
            for found in _RFC1918.findall(line):
                if found in ALLOWED_ADDRESSES or found.startswith(ALLOWED_PREFIXES):
                    continue
                offenders.append(f"{path.relative_to(ROOT)}:{number}: {found}")
    assert not offenders, "private address in a public repo:\n" + "\n".join(offenders)


def test_no_unexpected_mac_address_is_committed() -> None:
    offenders = []
    for path, text in _contents():
        for number, line in enumerate(text.splitlines(), start=1):
            for found in _MAC.findall(line):
                if found.upper() in ALLOWED_MACS:
                    continue
                offenders.append(f"{path.relative_to(ROOT)}:{number}: {found}")
    assert not offenders, "MAC address in a public repo:\n" + "\n".join(offenders)


def _git_common_dir(root: Path) -> str | None:
    """What ``git rev-parse --git-common-dir`` prints in ``root``, or None if git can't say."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.strip() or None


def _find_denylist(root: Path, common_dir: str | None) -> Path | None:
    """This checkout's ``local/site-terms.txt``, else the main checkout's, else None.

    ``local/`` is gitignored, so a worktree never has its own: the denylist stays in the main
    checkout, whose ``.git`` is the worktree's common dir. Without this, the check skipped in
    every worktree, which is where the agents work. Git prints ``common_dir`` relative to
    ``root`` in the main checkout and absolute in a worktree; joining handles both.
    """
    own = root / DENYLIST
    if own.is_file():
        return own
    if common_dir is None:
        return None
    main = (root / common_dir).resolve().parent / DENYLIST
    return main if main.is_file() else None


def test_the_denylist_is_found_in_this_checkout_or_the_main_one(tmp_path: Path) -> None:
    main = tmp_path / "main"
    worktree = tmp_path / "worktree"
    (main / ".git").mkdir(parents=True)
    worktree.mkdir()
    absolute = str(main / ".git")

    # Neither checkout has one: nothing is found, so the guard says it is INACTIVE.
    assert _find_denylist(worktree, absolute) is None
    assert _find_denylist(main, ".git") is None
    assert _find_denylist(worktree, None) is None

    # Only the main checkout has one: a worktree finds it, whichever way git spells the path.
    (main / DENYLIST).parent.mkdir()
    (main / DENYLIST).write_text("invented\n", encoding="utf-8")
    expected = (main / DENYLIST).resolve()
    assert _find_denylist(worktree, absolute) == expected
    assert _find_denylist(worktree, "../main/.git") == expected
    assert _find_denylist(main, ".git") == main / DENYLIST

    # A checkout's own list comes first.
    (worktree / DENYLIST).parent.mkdir()
    (worktree / DENYLIST).write_text("invented\n", encoding="utf-8")
    assert _find_denylist(worktree, absolute) == worktree / DENYLIST


def test_git_reports_this_checkouts_common_dir() -> None:
    """The fallback depends on it; a git that can't say would turn the check off everywhere."""
    common = _git_common_dir(ROOT)
    assert common is not None
    assert (ROOT / common).resolve().is_dir()


def test_no_denylisted_site_term_is_committed() -> None:
    """Reads the gitignored ``local/site-terms.txt``, so the denylist never enters the repo.

    Looks in this checkout, then in the main one, so it runs in a worktree too. With no denylist,
    or an empty one, it skips and says the guard is INACTIVE: a fresh clone and CI have no local/,
    a failure there would train people to ignore it, and a silent pass would read as a check run.
    `.githooks/pre-push` refuses a push on that skip.
    """
    denylist_path = _find_denylist(ROOT, _git_common_dir(ROOT))
    if denylist_path is None:
        pytest.skip(
            "site-data guard is INACTIVE: no local/site-terms.txt in this checkout "
            "or in the main checkout, so the named-terms check is off"
        )

    terms = [
        line.strip().lower()
        for line in denylist_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    if not terms:
        pytest.skip(
            "site-data guard is INACTIVE: local/site-terms.txt lists no terms, "
            "so the named-terms check is off"
        )

    offenders = []
    for path, text in _contents():
        lowered = text.lower()
        # Report the file and the term's position, never the surrounding line -- a failure
        # message is itself output, and this one would quote the thing being protected.
        offenders.extend(
            f"{path.relative_to(ROOT)}: contains a denylisted term"
            for term in terms
            if term in lowered
        )
    assert not offenders, "site data in a public repo:\n" + "\n".join(sorted(set(offenders)))


def test_the_gitignore_keeps_local_and_probe_output_out() -> None:
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "local/" in ignored
    assert "scripts/output/" in ignored


def test_no_tracked_file_lives_under_local() -> None:
    assert not [p for p in _tracked_files() if "local" in p.relative_to(ROOT).parts[:1]]


# ---------------------------------------------------------------------------------------------
# Third-party names and internal tooling
# ---------------------------------------------------------------------------------------------
#
# Separate from the site-data checks above, and for a different reason. Nothing here is a secret;
# it is that a public product repository should not name a competing control system, carry the
# fingerprints of whatever internal process built it, or point at a private tracker. Those crept
# in naturally while the work was in flight, and would creep back the same way.

#: Words that should not appear in a repository whose audience is people installing an
#: integration. The rationale each one stands for is kept -- "a third-party control system" says
#: everything a brand name did, without putting somebody else's product in every other docstring.
FORBIDDEN_TERMS = (
    r"\bcontrol4\b",
    r"\bai-devkit\b",
    r"\bcrestron\b",
    r"\brti\b",
)

#: Files that may legitimately mention them, with the reason. An exception is argued for here
#: rather than assumed, so the list stays short enough to read.
TERM_EXEMPT: dict[str, str] = {
    ".gitignore": "has to name the lifecycle config in order to keep it out of the repository",
}


def test_no_third_party_or_internal_tooling_names() -> None:
    """A public product repository should read as one.

    Not a privacy rule -- a positioning one. The engineering reasoning that used to name a specific
    control system is unchanged; it just describes the category now, which is what actually made
    the argument in the first place.
    """
    offenders: list[str] = []
    for path, text in _contents():
        if path.name in TERM_EXEMPT or path.resolve() == Path(__file__).resolve():
            continue
        for pattern in FORBIDDEN_TERMS:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                line = text[: match.start()].count("\n") + 1
                offenders.append(f"{path.name}:{line}: {match.group(0)}")
    assert not offenders, "third-party or internal tooling names:\n  " + "\n  ".join(offenders)


def test_the_lifecycle_config_is_not_shipped() -> None:
    """It configures the tooling that built this, which nobody installing it needs."""
    assert ".ai-devkit.json" not in {p.name for p in _tracked_files()}
