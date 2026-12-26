/** The name to show for the file a URL points at. A stored file's key is one encoded part of its
 *  URL (`.../blobs/folder%2Fa.glb`), so the last part is decoded before the name is taken from it;
 *  one that is not valid encoding is shown as it is. For display only: not a key to load or match by.
 *  "" when the URL names no file. */
export function fileNameFromUrl(url: string): string {
  const last = url.split(/[?#]/, 1)[0].split("/").pop() ?? "";
  let decoded = last;
  try {
    decoded = decodeURIComponent(last);
  } catch {
    // A lone "%": not encoded.
  }
  return decoded.split("/").pop() ?? "";
}
