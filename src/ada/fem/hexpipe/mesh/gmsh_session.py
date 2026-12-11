"""The mesher's gmsh session. gmsh meshes here only (the free cap meshes on given boundary nodes);
every geometric question goes to the CAD backend."""

from __future__ import annotations

import contextlib


@contextlib.contextmanager
def gmsh_session(threads: int = 1, verbose: bool = False):
    """A gmsh session for one mesh run (an already open session is reused and left open)."""
    import gmsh

    own = not gmsh.isInitialized()
    if own:
        gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 1 if verbose else 0)
        gmsh.option.setNumber("General.Verbosity", 5 if verbose else 2)
        gmsh.option.setNumber("General.NumThreads", int(threads))
        gmsh.model.add("hexpipe-mesh")
        yield gmsh
    finally:
        if own:
            gmsh.finalize()
        else:
            gmsh.model.remove()


@contextlib.contextmanager
def scratch_model(name: str):
    """A temporary model inside the open session (each gmsh model has its own data)."""
    import gmsh

    prev = gmsh.model.getCurrent()
    gmsh.model.add(name)
    try:
        yield gmsh
    finally:
        gmsh.model.remove()
        gmsh.model.setCurrent(prev)
