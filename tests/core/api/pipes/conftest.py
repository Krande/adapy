import pytest

from ada import Pipe


@pytest.fixture
def pipe_w_single_90_deg_bend(pipe_sec) -> Pipe:
    pipe1 = Pipe(
        "pipe_single_90_deg_bend",
        [
            (0, 0, 0),
            (5, 0, 0),
            (5, 5, 0),
        ],
        pipe_sec,
    )
    return pipe1
