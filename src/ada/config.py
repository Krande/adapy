import json
import logging
import os
import pathlib
import sys
import tempfile
from typing import (
    Any,
    Dict,
    List,
    NamedTuple,
    Optional,
    Type,
    Union,
    get_args,
    get_origin,
)

_filename = "ada_config.toml"
_env_prefix = "ADA_"
_env_config_file = "CONFIG_FILE"


def _working_dir() -> pathlib.Path:
    """The working directory, or the system temp directory if it no longer exists."""
    try:
        return pathlib.Path.cwd()
    except FileNotFoundError:
        return pathlib.Path(tempfile.gettempdir())


# Fixed when this module is imported, as is the Config singleton that `import ada` creates, so a
# later chdir moves neither. To place these elsewhere, set ADA_GENERAL_TEMP_DIR and friends.
_tmp_dir = _working_dir() / "temp"
_home_dir = pathlib.Path.home() / "ADA"


class ConfigError(Exception):
    pass


def _merged(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """``base`` with ``override`` on top, table by table, so overriding one key keeps the rest of its table."""
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            value = _merged(out[key], value)
        out[key] = value
    return out


def strtobool(val: str) -> int:
    """
    Convert a string representation of truth to 1 or 0.

    True values are 'y', 'yes', 't', 'true', 'on', and '1';
    False values are 'n', 'no', 'f', 'false', 'off', and '0'.
    Raises ValueError if 'val' is anything else.
    """
    val = val.lower()
    if val in {"y", "yes", "t", "true", "on", "1"}:
        return 1
    elif val in {"n", "no", "f", "false", "off", "0"}:
        return 0
    else:
        raise ValueError(f"invalid truth value {val!r}")


#: The values of ``geom_beam_no_offset_reference``: what a beam that states no offset has on its node line.
BEAM_NO_OFFSET_REFERENCES = ("centroid", "origin")


def _beam_no_offset_reference(value) -> str:
    """``geom_beam_no_offset_reference``: one of :data:`BEAM_NO_OFFSET_REFERENCES`, case and spaces ignored."""
    text = str(value).strip().lower()
    if text not in BEAM_NO_OFFSET_REFERENCES:
        raise ConfigError(
            f"geom_beam_no_offset_reference (ADA_GEOM_BEAM_NO_OFFSET_REFERENCE): {value!r} is not one of "
            f"{', '.join(repr(v) for v in BEAM_NO_OFFSET_REFERENCES)}"
        )
    return text


def _default_ngeom_blob_cache_mb() -> float:
    """The default cap of the NGEOM blob cache in MB: smaller in a browser (pyodide)."""
    return 32.0 if sys.platform == "emscripten" else 256.0


class ConfigEntry(NamedTuple):
    name: str
    cast: Type
    default: Any = None
    required: bool = True

    def full_name(self, section=""):
        if section:
            section += "_"
        return f"{section}{self.name}"

    def env_var(self, section=""):
        return f"{_env_prefix}{self.full_name(section).upper()}"

    def casted(self, value):
        if self.cast is bool:
            try:
                value = strtobool(str(value))
            except ValueError as e:
                raise ConfigError(f"{self.name}: {e}")
        elif self.cast is list or get_origin(self.cast) is list:
            # A scalar is one item, not a string to iterate: list("/data") would give
            # ['/', 'd', 'a', 't', 'a']. Apply the element type where the cast names one
            # (list[pathlib.Path]), leave the values alone otherwise.
            if isinstance(value, str):
                value = [value]
            args = get_args(self.cast)
            elem = args[0] if args and args[0] is not str else None
            return [elem(v) if elem is not None else v for v in value]

        return self.cast(value)


class ConfigSection(NamedTuple):
    name: str
    entries: List[ConfigEntry]
    required: bool = True


class Config:
    # Singleton ("danger danger!" yeah I know).
    # Config class structure based on the wonderful https://github.com/mamba-org/quetz
    _config_map = [
        ConfigSection(
            "general",
            [
                ConfigEntry("point_tol", float, 1e-4),
                ConfigEntry("precision", int, 6),
                ConfigEntry("mtol", float, 1e-3),
                ConfigEntry("mmtol", int, 1),
                ConfigEntry("valid_units", list, ["m", "mm"]),
                ConfigEntry("safe_deletion", bool, True),
                ConfigEntry("convert_bad_names", bool, False),
                ConfigEntry("convert_bad_names_for_fem", bool, True),
                ConfigEntry("use_occ_bounding_box_algo", bool, False),
                ConfigEntry("force_param_profiles", bool, True),
                ConfigEntry("silence_display", bool, False),
                ConfigEntry("use_experimental_cache", bool, False),
                ConfigEntry("use_duplicate_log_filter", bool, True),
                ConfigEntry("debug", bool, False),
                ConfigEntry("debug_dir", pathlib.Path, _tmp_dir / "logs"),
                ConfigEntry("temp_dir", pathlib.Path, _tmp_dir),
                ConfigEntry("home_dir", pathlib.Path, _home_dir),
                ConfigEntry("tools_dir", pathlib.Path, _home_dir / "tools"),
                ConfigEntry("occ_silent_fail", bool, False),
                # Per-shape BRepCheck_Analyzer in the STEP/XCAF writer. Off by
                # default: shapes come from adapy's own parametric builders, and
                # genuinely-malformed ones already raise at build time (and are
                # skipped). The full geometric check is ~17% of STEP export time
                # on a 50k-plate model — pure redundant work in the hot loop.
                # Enable for strict interop where a subtly-invalid (but non-null)
                # shape must be dropped rather than written.
                ConfigEntry("occ_step_check_shapes", bool, False),
                # Write 2D parametric curves (pcurves) into STEP. Off by default:
                # pcurves are redundant — CAD consumers recompute them from the
                # 3D geometry on import — and OCCT's write.surfacecurve.mode=0
                # roughly halves both STEP file size AND write time on plate-heavy
                # models (validated ~-49% size / -60% time on a large ship model). Enable for
                # the rare strict consumer that needs pcurves written explicitly.
                ConfigEntry("occ_step_write_pcurves", bool, False),
                ConfigEntry("add_trace_to_exception", bool, False),
                # Controls caching of guids
                ConfigEntry("guid_cache_num", int, 25000),
                ConfigEntry("guid_cache_enabled", bool, True),
                ConfigEntry("guid_cache_refill_threshold", int, 500),
                #
                ConfigEntry("target_id_support", bool, False),
            ],
        ),
        ConfigSection(
            "ifc",
            [
                ConfigEntry("export_props", bool, True),
                ConfigEntry("import_props", bool, True),
                ConfigEntry("export_include_ecc", bool, True),
                ConfigEntry("import_shape_geom", bool, True),
                ConfigEntry("include_plan_context", bool, False),
                ConfigEntry("use_index_poly_curve_segments", bool, True),
            ],
        ),
        ConfigSection(
            "gxml",
            [
                ConfigEntry("import_advanced_faces", bool, True),
                # When the SAT spline-surface peel can't reconstruct
                # the face's surface (~60% of curved faces in the
                # Genie-emitted SAT format we see in practice — the
                # outer "spline-surface { ref → exppc → ... }" wrapper
                # encodes a procedural sweep we don't synthesise), build
                # a smooth filled face from the wire boundary using
                # OCC's BRepOffsetAPI_MakeFilling. Boundary is exact
                # (from SAT 3D edge curves), filling is G2-smooth.
                # Eliminates the rotated-flat fallback for these faces;
                # sacrifices the original ACIS surface parameterisation.
                ConfigEntry("curved_fallback_via_fill", bool, True),
                # Reject a peeled surface whose centre lands outside the flat
                # boundary's box, or which is parameterised over a much larger
                # patch than that boundary, and use the flat points instead.
                # It is a heuristic over the *control points*, which for a
                # b-spline need not lie near the surface, so it can fire on a
                # face that is perfectly good. Off means trust the peel.
                #
                # Off by default: it was a fallback from when the reader could
                # not yet take these faces and imports crashed, and it now costs
                # more than it saves. A face it flattens keeps its corners and
                # loses its curved edges, so it no longer shares an edge with
                # the curved neighbours it was cut from — on a hull export it
                # flattened 119 good faces, and the SAT writer then wrote 24
                # non-manifold vertices and split one shell into six islands
                # that ACIS rejects. With it off the same model welds into the
                # two connected lumps Genie itself writes. Kept as an escape
                # hatch pending confidence that nothing needs it.
                ConfigEntry("reject_deformed_curved_faces", bool, False),
            ],
        ),
        ConfigSection(
            "sat",
            [
                ConfigEntry("read_curve_ignore_bspline", bool, False),
                ConfigEntry("import_raise_exception_on_failed_advanced_face", bool, False),
                # A flat plate's boundary keeps only its edge ENDPOINTS, so an edge that follows a
                # curve (intcurve/ellipse) collapses to the chord between its corners — e.g. a deck
                # plate meeting a curved hull skin renders straight while the skin beside it curves.
                # On => sample the curve and carry the samples as extra outline points, so the plate
                # follows the curve. STOPGAP: Plate/CurvePoly2d has only line+arc segments, so the
                # samples are ours, not the neighbour's, and the seam still isn't shared. Off =>
                # the pre-2026-07-14 chord. See the internal design notes.
                ConfigEntry("plate_curved_edges", bool, True),
            ],
        ),
        ConfigSection(
            "cad",
            [
                # Lazy shape store: keep imported CAD solids as compact blobs (NGEOM
                # buffers from the native readers / pickled ada.geom otherwise) in a
                # shared ShapeStore, minting ShapeProxy objects that hydrate geometry
                # on demand (weakref-cached). ~5x lower resident memory on large STEP
                # imports (a 778 MB / 7291-solid STEP: 2.6 GB -> ~0.5 GB settled). On by default; set
                # ADA_CAD_LAZY_SHAPE_STORE=false to materialise eager Shapes as before.
                ConfigEntry("lazy_shape_store", bool, True, required=False),
                # Compress stored blobs (zlib-1, ~3x on B-rep buffers) at the cost of a
                # decompress copy per hydration/fast-path access — trades the zero-copy
                # property for a smaller resident floor.
                ConfigEntry("shape_store_compress", bool, False, required=False),
                # Native NGEOM-record export (adacpp stream_ngeom_to_step/ifc): serialize
                # each object's solid_geom() to an NGEOM blob and emit STEP/IFC through the
                # C++ writers instead of the per-entity Python ones (~ms/face -> ~µs/face;
                # a 5.5k-curved-shell hull's thickened to_ifc drops 31 s -> seconds). Gates
                # the Genie-XML converter legs (xml -> step/ifc); the Python writers remain
                # the wholesale fallback whenever adacpp is absent or any object fails to
                # serialize. Env: ADA_CAD_NATIVE_NGEOM_EXPORT.
                ConfigEntry("native_ngeom_export", bool, True, required=False),
                # Keep the encoded NGEOM blob of each plain straight beam and polygonal plate between
                # exports (ada.cadit.ngeom.blob_cache), keyed on every input its solid_geom() reads, so
                # an unchanged object is not rebuilt and re-encoded. Env: ADA_CAD_NGEOM_BLOB_CACHE.
                ConfigEntry("ngeom_blob_cache", bool, True, required=False),
                # The cap on the cached blobs' total size, in MB (least recently used out first):
                # 256 by default, 32 under emscripten. Env: ADA_CAD_NGEOM_BLOB_CACHE_MB.
                ConfigEntry("ngeom_blob_cache_mb", float, _default_ngeom_blob_cache_mb, required=False),
            ],
        ),
        ConfigSection(
            "geom",
            [
                # Where the modeled reference surface sits within the thickness when a
                # plate/shell is thickened to a solid (flat Plate extrusions AND the
                # thickened PlateCurved shells alike). "as_is" = base at the modeled
                # surface, material extruded along +normal (the historical behaviour —
                # flat-plate output stays byte-identical); "flipped" = material extruded
                # along -normal (base translated by -t*normal); "centerline" = the
                # modeled surface is the mid-surface (base translated by -t/2*normal).
                # Env: ADA_GEOM_THICKNESS_ANCHOR.
                ConfigEntry("thickness_anchor", str, "as_is"),
                # Export curved shells (PlateCurved) as real thickness-t solids — an
                # analytic ClosedShell built kernel-free from the shell face (bottom =
                # the modeled surface, top = the same surface translated t along the
                # sense-corrected normal, one side face per boundary edge). Off => the
                # historical zero-thickness bare face. Env: ADA_GEOM_THICKEN_CURVED_SHELLS.
                ConfigEntry("thicken_curved_shells", bool, True),
                # Where a beam that states no offset (no e1/e2, justification NA/unset) sits on its
                # node line. "centroid" (the default) = the section's centroid is on the node line,
                # as GeniE does. "origin" = the profile's origin is on it: an angle's or a bulb
                # flat's web top, a T's mid-height (for an I, a box or a tube the two are the same
                # point). Under "origin" a no-offset angle or T carries the centroid shift as a FEM
                # eccentricity (Sesam GECCEN, Code_Aster offset nodes). Read by every consumer through
                # ``ada.api.beams.justification.beam_no_offset_reference``.
                # Env: ADA_GEOM_BEAM_NO_OFFSET_REFERENCE.
                ConfigEntry("beam_no_offset_reference", _beam_no_offset_reference, "centroid"),
            ],
        ),
        ConfigSection(
            "occ_tess",
            [
                # OCC tessellation quality. linear_deflection 0 → the default relative
                # ShapeTesselator (mesh_quality) path (lean GLB / mobile-friendly). Set a
                # positive value to switch to the BRepMesh path with an EXPLICIT chordal +
                # angular deflection (curvature-adaptive smoothness, step2glb's 1 mm + 25°
                # model): chordal drives cylinders/cones, angular drives spheres/tori/
                # B-splines. ``relative`` makes linear_deflection a fraction of each
                # shape's bbox instead of absolute model units. Env: ADA_OCC_TESS_*.
                ConfigEntry("linear_deflection", float, 0.0),
                ConfigEntry("angular_deg", float, 20.0),
                ConfigEntry("relative", bool, False),
            ],
        ),
        ConfigSection(
            "fea",
            [
                # Where run.bat/stop.bat are written, one folder per analysis; the solver runs in the deck's folder.
                # A relative path (ADA_FEA_EXECUTE_DIR=exec) resolves against the process's working directory,
                # as a relative scratch_dir does.
                ConfigEntry("execute_dir", pathlib.Path, None, False),
                ConfigEntry(
                    "fem_exe_paths",
                    dict,
                    dict(abaqus=None, ccx=None, sestra=None, usfos=None, code_aster=None, opencourant=None),
                ),
                ConfigEntry("scratch_dir", pathlib.Path, _tmp_dir / "scratch"),
                ConfigEntry("test_dir", pathlib.Path, _tmp_dir / "tests"),
            ],
        ),
        ConfigSection(
            "meshing",
            [
                ConfigEntry("open_viewer_breakpoint_names", list[str], None, required=False),
                # Post-mesh conformality guard: detect hanging (T-junction) nodes left
                # when adjacent plates fail to imprint a shared edge. On by default
                # (warns); set raise_on_hanging_nodes to escalate to an exception.
                ConfigEntry("check_hanging_nodes", bool, True, required=False),
                ConfigEntry("raise_on_hanging_nodes", bool, False, required=False),
                # Array-backed mesh substrate: store FEM nodes/elements as packed
                # numpy arrays with lazy Node/Elem proxies instead of millions of
                # Python objects (40-130x smaller; readers ~22% faster). On by
                # default; the full test suite passes on both CAD backends with the
                # substrate active. Set ADA_MESHING_ARRAY_BACKED=false to opt out.
                ConfigEntry("array_backed", bool, True, required=False),
            ],
        ),
        ConfigSection(
            "code_aster",
            [ConfigEntry("ca_experimental_id_numbering", bool, False)],
        ),
        ConfigSection(
            "fem_convert_options",
            [
                ConfigEntry("ecc_to_mpc", bool, True),
                ConfigEntry("hinges_to_coupling", bool, True),
                ConfigEntry("fem2concepts_include_ecc", bool, True),
            ],
        ),
        ConfigSection(
            "procedures",
            [
                ConfigEntry("script_dir", pathlib.Path, None, required=False),
                ConfigEntry("use_ifc_convert", bool, False, required=False),
            ],
        ),
        ConfigSection(
            "websockets",
            [
                ConfigEntry("server_temp_dir", pathlib.Path, None, False),
                ConfigEntry("auto_load_temp_files", bool, False, False),
                ConfigEntry("external_files_dirs", list[pathlib.Path], None, required=False),
            ],
        ),
    ]

    _instances: Dict[Optional[str], "Config"] = {}

    def __new__(cls, deployment_config: str = None):
        if not deployment_config and None in cls._instances:
            return cls._instances[None]

        try:
            path = os.path.abspath(cls.find_file(deployment_config))
        except TypeError:
            # if not config path exists, set it to empty string.
            path = ""

        if path not in cls._instances:
            config = super().__new__(cls)
            config.init(path)
            cls._instances[path] = config
            # optimization - for default config path we also store the instance
            # under None key
            if not deployment_config:
                cls._instances[None] = config
        return cls._instances[path]

    @classmethod
    def find_file(cls, deployment_config: str = None):
        """The one file to load, or None: ADA_CONFIG_FILE, then deployment_config, then ./ada_config.toml.

        The first of those that exists wins. The files are not merged.
        """
        config_file_env = os.getenv(f"{_env_prefix}{_env_config_file}")
        for f in (config_file_env, deployment_config, str(_working_dir() / _filename)):
            if f and os.path.isfile(f):
                return f

    def reload_config(self):
        self._apply_sources()

    def update_config_globally(self, key: str, value: Any):
        """Updates an environment variable and triggers a config reload."""
        key_upper = f"{_env_prefix}{key.upper()}"
        os.environ[key_upper] = str(value)
        self._apply_sources()

    def _apply_sources(self) -> None:
        """Rebuild from the file and the environment as they are now, so a variable that has gone stops applying."""
        self.config = _merged(self._file_config, self._get_environ_config())
        self._trigger_update_config()

    def init(self, path: str) -> None:
        """Load the configuration. Later sources override earlier ones: defaults, the file, ADA_* variables.

        Parameters
        ----------
        path : str
            The file chosen by `find_file`, or an empty string when there is none
        """

        # only try to get config from config file if it exists.
        self._file_config: Dict[str, Any] = self._read_config(path) if path else {}
        self._apply_sources()

    def _trigger_update_config(self):
        def set_entry_attr(entry, section=""):
            value = self._get_value(entry, section)

            setattr(self, entry.full_name(section), value)

        for item in self._config_map:
            if isinstance(item, ConfigSection) and (item.required or item.name in self.config):
                for entry in item.entries:
                    set_entry_attr(entry, item.name)
            elif isinstance(item, ConfigEntry):
                set_entry_attr(item)

    def _get_value(self, entry: ConfigEntry, section: str = "") -> Union[str, bool, None]:
        """Get an entry value from a configuration mapping.

        Parameters
        ----------
        entry : ConfigEntry
            The entry to search
        section : str
            The section the entry belongs to

        Returns
        -------
        value : Union[str, bool]
            The entry value
        """
        try:
            if section:
                value = self.config[section][entry.name]
            else:
                value = self.config[entry.name]

            return entry.casted(value)

        except (TypeError, ValueError) as e:
            if entry.cast is dict:
                raise ConfigError(f"{entry.env_var(section)}: expected a table, got {value!r}") from e
            raise

        except KeyError:
            if entry.default is not None:
                if callable(entry.default):
                    return entry.default()
                return entry.default

        msg = f"'{entry.name}' unset but no default specified"
        if section:
            msg += f" for section '{section}'"

        if entry.required:
            raise ConfigError(msg)

        return None

    def _read_config(self, filename: str) -> Dict[str, Any]:
        """Read a configuration file from its path.

        Parameters
        ----------
        filename : str
            The path of the configuration file

        Returns
        -------
        configuration : Dict[str, str]
            The mapping of configuration variables found in the file
        """
        import tomllib as toml

        with open(filename, "rb") as f:
            try:
                return dict(toml.load(f))
            except toml.TOMLDecodeError as e:
                raise ConfigError(f"failed to load config file '{filename}': {e}")

    def _find_first_level_config(self, section_name: str) -> Union[ConfigSection, ConfigEntry, None]:
        """Find the section or entry at first level of config_map.

        Parameters
        ----------
        section_name : str
            The name of the section to find.

        Returns
        -------
        section : Union[ConfigSection, ConfigEntry, None]
            The section or entry found, else None.
        """
        for item in self._config_map:
            if section_name == item.name:
                return item
        return None

    def _correct_environ_config_list_value(
        self, value: str, var: str = "", entry: Optional[ConfigEntry] = None
    ) -> Union[str, List[str], Dict[str, Any]]:
        """Correct a value from environ according to the type of the entry it is for.

        Only list-typed entries are parsed as lists (a JSON list, or comma separated items), and
        only dict-typed entries as tables: those accept nothing but a JSON object (single or double
        quoted) and raise ``ConfigError`` naming the variable otherwise. Every other entry keeps
        its string, so a path with a comma or a '[' in it stays a path.

        Parameters
        ----------
        value : str
            The env variable value to correct.
        var : str
            The variable's name, for the error when a value isn't valid.
        entry : ConfigEntry
            The entry the variable sets. Without one, the value is returned as is.
        Returns
        -------
        corrected_value : Union[str, List[str], Dict[str, Any]]
            Original value if no correction needed, else the parsed list or table.
        """
        if entry is None or not isinstance(value, str):
            return value
        if entry.cast is dict or get_origin(entry.cast) is dict:
            return self._parse_environ_table(value, var)
        if not (entry.cast is list or get_origin(entry.cast) is list):
            return value

        corrected_value = value
        if "[" in value:
            if "'" in value:
                value = value.replace("'", '"')
            try:
                corrected_value = json.loads(value)
            except json.JSONDecodeError as e:
                raise ConfigError(f"{var}: not a valid JSON list: {e}") from e
        elif "," in value:
            corrected_value = value.split(",")

        # clear all empty strings in list
        if isinstance(corrected_value, list):
            corrected_value = [v for v in corrected_value if v]

        return corrected_value

    @staticmethod
    def _parse_environ_table(value: str, var: str) -> Dict[str, Any]:
        """A table from the environment: a JSON object, and nothing else."""
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            try:
                parsed = json.loads(value.replace("'", '"'))
            except json.JSONDecodeError as e:
                raise ConfigError(f"{var}: not a valid JSON object: {e}") from e
        if not isinstance(parsed, dict):
            raise ConfigError(f"{var}: expected a JSON object, got {type(parsed).__name__}")
        return parsed

    def _get_environ_config(self) -> Dict[str, Any]:
        """Looks into environment variables if some matches with config_map.

        Returns
        -------
        configuration : Dict[str, str]
            The mapping of configuration variables found in environment variables.
        """
        config: Dict[str, Any] = {}
        # get QUETZ environment variables.
        quetz_var = {key: value for key, value in os.environ.items() if key.startswith(_env_prefix)}
        for var, value in quetz_var.items():
            splitted_key = var.split("_")
            config_key = splitted_key[1].lower()
            idx = 2

            # look for the first level of config_map.
            # It must be done in loop as the key itself can contains '_'.
            first_level = None
            while idx < len(splitted_key):
                first_level = self._find_first_level_config(config_key)
                if first_level:
                    break
                config_key += f"_{splitted_key[idx].lower()}"
                idx += 1

            # no first_level found, the variable is useless. It is ignored before its value
            # is corrected, so an unrelated ADA_* variable holding '[::1]' or a '{' does not
            # crash the lookup with a JSON error.
            if not first_level:
                continue
            # the first level is an entry, add it to the config.
            if isinstance(first_level, ConfigEntry):
                config[first_level.name] = self._correct_environ_config_list_value(value, var, first_level)
            # the first level is a section.
            elif isinstance(first_level, ConfigSection):
                entry = "_".join(splitted_key[idx:]).lower()
                # the entry does not exist in section, the variable is useless.
                section_entry = next((e for e in first_level.entries if e.name == entry), None)
                if section_entry is None:
                    continue
                # add the entry to the config.
                if first_level.name not in config:
                    config[first_level.name]: Dict[str, Any] = {}
                config[first_level.name][entry] = self._correct_environ_config_list_value(value, var, section_entry)

        return config


class DuplicateFilter(logging.Filter):
    MAX_NUM = 5

    def __init__(self, name="", logger=None):
        super().__init__(name)
        self.last_log = None
        self.count = 0
        self.logger = logger

    def filter(self, record):
        # add other fields if you need more granular comparison, depends on your app
        if getattr(record, "suppress_filters", False):
            return True

        max_num = self.MAX_NUM
        current_log = (record.module, record.levelno, record.msg)

        if current_log == self.last_log:
            self.count += 1
            if self.count == max_num:
                record.msg = f"The previous message is repeated {self.count} times and will be ignored."
                return True
            elif self.count > max_num:
                return False

            return True

        if self.count > max_num:
            sup_str = f"It was suppressed {self.count - max_num} time(s)."
            self.logger.info(
                f"... The previous log message was suppressed after {max_num} repetitions. {sup_str}",
                extra={"suppress_filters": True},
            )

        self.last_log = current_log
        self.count = 1
        return True


def configure_logger():
    _logger = logging.getLogger("ada")

    if not _logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("[%(asctime)s: %(levelname)s/%(name)s] | %(message)s"))
        _logger.addHandler(handler)

    # Avoid double-logging if root also logs
    _logger.propagate = False


def get_logger():
    return logging.getLogger("ada")


logger = get_logger()
