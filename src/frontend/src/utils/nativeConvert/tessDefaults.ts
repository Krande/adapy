// The tessellation tolerances a browser conversion runs with when the caller names none.
//
// They must be the server's (ada.cad.registry DEFAULT_STREAM_TESS_DEFLECTION /
// DEFAULT_STREAM_TESS_ANGULAR_DEG): a browser conversion stores its product under the same
// derived key the server writes, so different defaults made what a user saw depend on who
// converted the file last. tests/core/cad/test_browser_tess_defaults.py pins the two together.
export const DEFAULT_DEFLECTION = 2.0;
export const DEFAULT_ANGULAR_DEG = 10.0;
