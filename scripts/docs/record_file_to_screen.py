"""Record the way of one small model through the service again, for docs/explain/file_to_screen.html.

    pixi run -e viewer-api-tests python scripts/docs/record_file_to_screen.py

In the page it replaces the JSON block "recording" and nothing else. The same recording goes beside the recorder,
tests/comms/rest/file_to_screen_recording.py, for the test that records again (the recorder says why it is there).
Two runs give the same bytes.
"""

from __future__ import annotations

import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
PAGE = REPO / "docs" / "explain" / "file_to_screen.html"
BLOCK = re.compile(r'(<script type="application/json" id="recording">\n).*?(\n</script>)', re.DOTALL)


def with_recording(page: str, recording: str) -> str:
    """``page`` with ``recording``, a JSON text, in its block."""
    inside = recording.strip().replace("<", "\\u003c")  # no text of it can end the block
    page, count = BLOCK.subn(lambda m: m[1] + inside + m[2], page)
    if count != 1:
        raise SystemExit(f"{PAGE} has {count} blocks for the recording, not one")
    return page


def main() -> None:
    # This checkout's library and recorder, also for the job process the service starts.
    sys.path[:0] = [str(REPO), str(REPO / "src")]
    from tests.comms.rest.file_to_screen_recording import RECORDING, dumps, record

    text = dumps(record())
    page = with_recording(PAGE.read_text(encoding="utf-8"), text)
    RECORDING.write_text(text, encoding="utf-8", newline="\n")
    PAGE.write_text(page, encoding="utf-8", newline="\n")
    print(f"wrote {RECORDING.relative_to(REPO)} and the recording in {PAGE.relative_to(REPO)}")


if __name__ == "__main__":
    main()
