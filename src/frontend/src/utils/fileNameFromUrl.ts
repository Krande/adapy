/** One or more `%XX` in a row: a character outside ASCII is several. */
const ESCAPES = /(?:%[0-9a-f]{2})+/gi;

function decoded(escapes: string): string {
  try {
    return decodeURIComponent(escapes);
  } catch {
    // Not UTF-8: shown as it is.
    return escapes;
  }
}

/** The name to show for the file a URL points at. A stored file's key is one encoded part of its
 *  URL (`.../blobs/folder%2Fa.glb`), so an encoded slash ends a folder as a plain one does, and the
 *  name is decoded; a "%" in it that starts no escape stays. For display only: not a key to load or
 *  match by. "" when the URL names no file. */
export function fileNameFromUrl(url: string): string {
  const last = url.split(/[?#]/, 1)[0].split(/\/|%2F/i).pop() ?? "";
  return last.replace(ESCAPES, decoded);
}
