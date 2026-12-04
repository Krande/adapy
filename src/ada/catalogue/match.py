"""The catalogue matcher, under its first name: it lives in :mod:`ada.assets.catalogue_match`, which
imports only the standard library so the slim API image can run it."""

from ada.assets.catalogue_match import *  # noqa: F401,F403
from ada.assets.catalogue_match import (  # noqa: F401
    GOVERNING,
    DimsCheck,
    MatchOptions,
    canon_type,
    compare_dims,
    completed_dims,
    governing_dims,
    match_material,
    match_plate,
    match_references,
    match_section,
    material_row,
    same_name,
    section_row,
)
