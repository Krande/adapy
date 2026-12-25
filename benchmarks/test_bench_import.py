import subprocess
import sys


def test_import_ada(measure):
    out = measure(
        lambda _: subprocess.run([sys.executable, "-c", "import ada; print(ada.__name__)"], capture_output=True)
    )
    assert out.stdout.strip() == b"ada"
