// The ids of a clash result's joints: `ada.clash.joint_ids`, rule for rule, so that a joint picked
// from a browser check is the joint a server-side detail run finds. The reasons are written there.
// `tests/core/clash/vectors/joint_id_vectors.json` holds the two to each other.

export interface JointToIdentify {
  /** The pass that found it. */
  origin: string;
  names: readonly string[];
  /** In metres. */
  centre: readonly number[];
}

/** As `_ROUND_OFFSET`: puts the rounding boundary where no usual coordinate is. */
const ROUND_OFFSET = 0.381966;

async function hash(parts: readonly string[]): Promise<string> {
  const data = new TextEncoder().encode(parts.join("|"));
  const digest = await crypto.subtle.digest("SHA-256", data);
  return [...new Uint8Array(digest)]
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("")
    .slice(0, 12);
}

/** Python's order of strings, by code point. JavaScript's own is by UTF-16 unit, which differs for
 *  characters beyond the basic plane. */
function byCodePoint(a: string, b: string): number {
  const x = [...a];
  const y = [...b];
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    const d = (x[i].codePointAt(0) as number) - (y[i].codePointAt(0) as number);
    if (d) return d;
  }
  return x.length - y.length;
}

function cell(centre: readonly number[], perUnit: number): number[] {
  return centre.map((c) => Math.floor(c * perUnit + ROUND_OFFSET));
}

function groupBy<K>(keys: readonly K[]): Map<K, number[]> {
  const groups = new Map<K, number[]>();
  keys.forEach((key, k) => {
    const group = groups.get(key);
    if (group) group.push(k);
    else groups.set(key, [k]);
  });
  return groups;
}

/** One id for each of `joints`, all the joints of one result, in their order. */
export async function jointIds(
  joints: readonly JointToIdentify[],
): Promise<string[]> {
  const parts = joints.map((j) => [
    j.origin,
    ...[...j.names].sort(byCodePoint),
  ]);
  const ids = await Promise.all(parts.map(hash));

  const sharing = [...groupBy(ids).values()].filter((ks) => ks.length > 1).flat();
  const placed = sharing.map((k) => [
    ...parts[k],
    cell(joints[k].centre, 1e3).join(","),
  ]);
  // Grouped by the hash again, not by the names: different names can read alike once joined.
  const placedIds = await Promise.all(placed.map(hash));
  for (const [id, at] of groupBy(placedIds)) {
    if (at.length === 1) {
      ids[sharing[at[0]]] = id;
      continue;
    }
    const fine = new Map(at.map((i) => [i, cell(joints[sharing[i]].centre, 1e5)]));
    at.sort((a, b) => {
      const x = fine.get(a) as number[];
      const y = fine.get(b) as number[];
      return x[0] - y[0] || x[1] - y[1] || x[2] - y[2] || sharing[a] - sharing[b];
    });
    for (const [n, i] of at.entries()) {
      ids[sharing[i]] = await hash([...placed[i], String(n + 1)]);
    }
  }
  return ids;
}
