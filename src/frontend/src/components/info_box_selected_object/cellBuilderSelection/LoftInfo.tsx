// A loft's stations and faces in the selection detail: editable station values and the
// faces each band of the loft makes.

import React from "react";
import { useCellBuilderStore, type BuilderCell, type BuilderSelection } from "@/state/cellBuilderStore";
import { useLoftProfile } from "@/state/cellbuilder/loftProfile";
import { bandFaceIds, type LoftAxis, type LoftStation, type LoftBand } from "@/utils/cellbuilder/loft";
import { asMetaObject } from "@/utils/cellbuilder/metadata";
import { btn, inputCls, lengthStep } from "./fields";
import { MetadataFields } from "./MetadataFields";

/** Every section TYPE a station could be (independent of what any one engine resolves). */
const ALL_STATION_TYPES: readonly LoftStation["TYPE"][] = ["rectangle", "circle", "intersection"];

// One editable station param bound to setLoftStationParam. Controlled by the
// live station value (regenerated on every edit); WIDTH/HEIGHT/RADIUS clamp to
// >= 0 in the store. Z/X/Y/Radius/Width/Height are all lengths, so every one of
// these fields steps by the builder's own grid step (lengthStep), not a fixed 0.1.
const LoftNumberField: React.FC<{
  label: string;
  member: string;
  stationIndex: number;
  paramKey: string;
  value: number;
  min?: number;
}> = ({ label, member, stationIndex, paramKey, value, min }) => {
  const setLoftStationParam = useCellBuilderStore((s) => s.setLoftStationParam);
  const gridStep = useCellBuilderStore((s) => s.gridStep);
  return (
    <label className="flex items-center gap-1">
      <span className="text-gray-400 w-12">{label}</span>
      <input
        type="number"
        step={lengthStep(gridStep)}
        min={min}
        className={`${inputCls} w-20`}
        value={Number.isFinite(value) ? value : 0}
        onChange={(e) => {
          const v = Number(e.target.value);
          if (Number.isFinite(v))
            setLoftStationParam(member, stationIndex, paramKey, v);
        }}
      />
    </label>
  );
};

// One station's editable params: label/TYPE/NAME/INCLUDE in a header row, then position Z/X/Y
// and the section dims for its TYPE (WIDTH/HEIGHT + CORNER_RADIUS for a rectangle, RADIUS +
// SEGMENTS for a circle; an intersection has no dims of its own -- its outline is interpolated
// from its neighbours, utils/cellbuilder/loft.ts's `includedStationRings`).
//
// NAME/INCLUDE and the "intersection" TYPE choice are shown only for an engine that actually
// ACTS on them (`loft_profile.honours`/`station_types` -- `useLoftProfile`), never a hardcoded
// adapy-default assumption: an engine that merely round-trips NAME/INCLUDE unread, or cannot
// resolve an intersection station, would otherwise offer a control with no effect. CORNER_RADIUS
// and SEGMENTS are not gated: every engine that builds a rectangle/circle station already reads
// them (they are not optional the way the additive NAME/INCLUDE/LOFT_AXIS fields are).
const EditableStation: React.FC<{
  label: string;
  member: string;
  stationIndex: number;
  station: LoftStation;
  /** True for an included, explicit (non-"intersection") station that is one of only 2 left --
   * unchecking it would drop the member below TopoLoftMember's own minimum of 2 included
   * explicit stations, which the backend now refuses at doc-commit time (comms/rest/procedural.py),
   * not only at build. Disables the INCLUDE checkbox so the viewer never authors that doc in the
   * first place, mirroring "Delete station"'s own `atMin` refusal below the 2-STATION floor. */
  refuseExclude?: boolean;
}> = ({ label, member, stationIndex, station, refuseExclude }) => {
  const setLoftStationType = useCellBuilderStore((s) => s.setLoftStationType);
  const setLoftStationName = useCellBuilderStore((s) => s.setLoftStationName);
  const setLoftStationIncluded = useCellBuilderStore((s) => s.setLoftStationIncluded);
  const profile = useLoftProfile();
  const stationTypes = profile?.station_types?.length ? profile.station_types : ["rectangle", "circle"];
  const typeOptions = ALL_STATION_TYPES.filter((t) => stationTypes.includes(t));
  const honours = profile?.honours ?? [];
  const showName = honours.includes("NAME");
  const showStationInclude = honours.includes("INCLUDE");
  return (
    <div className="flex flex-col gap-0.5 border border-gray-700/50 rounded-sm p-1">
      <div className="flex items-center gap-1 flex-wrap">
        <span className="text-gray-300 font-medium">{label}</span>
        {typeOptions.length > 1 ? (
          <select
            className={`${inputCls} text-xs`}
            aria-label={`${label} type`}
            value={station.TYPE}
            onChange={(e) => setLoftStationType(member, stationIndex, e.target.value as LoftStation["TYPE"])}
          >
            {typeOptions.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
        ) : (
          <span className="text-gray-500">({station.TYPE})</span>
        )}
        {showName && (
          <input
            type="text"
            className={`${inputCls} w-24`}
            aria-label={`${label} name`}
            placeholder="name"
            value={station.NAME ?? ""}
            onChange={(e) => setLoftStationName(member, stationIndex, e.target.value)}
          />
        )}
        {showStationInclude && (
          <label
            className="flex items-center gap-1 text-gray-400"
            title={refuseExclude ? "A loft member needs at least 2 included explicit (non-intersection) stations" : undefined}
          >
            <input
              type="checkbox"
              checked={station.INCLUDE !== false}
              disabled={refuseExclude}
              onChange={(e) => setLoftStationIncluded(member, stationIndex, e.target.checked)}
            />
            included
          </label>
        )}
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-0.5">
        <LoftNumberField
          label="Z"
          member={member}
          stationIndex={stationIndex}
          paramKey="Z"
          value={Number(station.Z ?? 0)}
        />
        <LoftNumberField
          label="X"
          member={member}
          stationIndex={stationIndex}
          paramKey="X"
          value={Number(station.X ?? 0)}
        />
        <LoftNumberField
          label="Y"
          member={member}
          stationIndex={stationIndex}
          paramKey="Y"
          value={Number(station.Y ?? 0)}
        />
        {station.TYPE === "circle" && (
          <>
            <LoftNumberField
              label="Radius"
              member={member}
              stationIndex={stationIndex}
              paramKey="RADIUS"
              value={Number(station.RADIUS ?? 0)}
              min={0}
            />
            <LoftNumberField
              label="Segments"
              member={member}
              stationIndex={stationIndex}
              paramKey="SEGMENTS"
              value={Number(station.SEGMENTS ?? 36)}
              min={3}
            />
          </>
        )}
        {station.TYPE === "rectangle" && (
          <>
            <LoftNumberField
              label="Width"
              member={member}
              stationIndex={stationIndex}
              paramKey="WIDTH"
              value={Number(station.WIDTH ?? 0)}
              min={0}
            />
            <LoftNumberField
              label="Height"
              member={member}
              stationIndex={stationIndex}
              paramKey="HEIGHT"
              value={Number(station.HEIGHT ?? 0)}
              min={0}
            />
            <LoftNumberField
              label="Corner r"
              member={member}
              stationIndex={stationIndex}
              paramKey="CORNER_RADIUS"
              value={Number(station.CORNER_RADIUS ?? 0)}
              min={0}
            />
          </>
        )}
        {station.TYPE === "intersection" && (
          <span className="text-gray-500 italic">interpolated from its neighbours</span>
        )}
      </div>
    </div>
  );
};

// The band's per-face list: each side panel + end cap with an
// EXCLUDE checkbox bound to setLoftFaceExcluded. Checked = the face's
// member-relative id is in the member's EXCLUDE_FACES, i.e. its plate is dropped
// on recompile. The row order matches the 3D proxy's material groups
// (edge0..edgeN, cap_lo, cap_hi) so a face picked in the scene highlights its
// row. Mirrors the box SE{n} side-exclude idiom, but keyed by loft face id.
const LoftFaces: React.FC<{
  band: LoftBand;
  pickedFaceIndex?: number;
}> = ({ band, pickedFaceIndex }) => {
  const setLoftFaceExcluded = useCellBuilderStore((s) => s.setLoftFaceExcluded);
  const [open, setOpen] = React.useState(true);
  const { edges, caps } = React.useMemo(() => bandFaceIds(band), [band]);
  // Flat row order MUST match the swept-band material groups in
  // CellBuilderController (side panels, then cap_lo, cap_hi) so a scene pick's
  // faceIndex resolves to the right row.
  const rows = React.useMemo(
    () => [
      ...edges.map((id, k) => ({ id, label: `Side ${k}` })),
      { id: caps[0], label: "Bottom cap (cap_lo)" },
      { id: caps[1], label: "Top cap (cap_hi)" },
    ],
    [edges, caps],
  );
  const excluded = new Set(band.excludeFaces);
  const pickedId =
    pickedFaceIndex !== undefined && pickedFaceIndex < rows.length
      ? rows[pickedFaceIndex].id
      : undefined;
  return (
    <div className="border border-gray-700/50 rounded-sm p-1">
      <button
        className="flex items-center gap-1 w-full text-left hover:bg-gray-700/40 rounded-sm px-1"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <span className={"transition-transform " + (open ? "rotate-90" : "")}>
          ▸
        </span>
        <span className="font-semibold">Faces</span>
        <span className="text-gray-400">({excluded.size} excluded)</span>
      </button>
      {open && (
        <div className="flex flex-col gap-0.5 px-1 pt-1">
          {rows.map((row) => (
            <label
              key={row.id}
              className={
                "flex items-center gap-1 rounded-sm px-0.5 " +
                (row.id === pickedId ? "bg-rose-500/25" : "")
              }
              title={`Loft face ${band.member}:${row.id} — exclude to omit its plate at build`}
            >
              <input
                type="checkbox"
                checked={excluded.has(row.id)}
                onChange={(e) =>
                  setLoftFaceExcluded(band.member, row.id, e.target.checked)
                }
              />
              <span className={excluded.has(row.id) ? "text-gray-500" : ""}>
                {row.label}
              </span>
              {excluded.has(row.id) && (
                <span className="ml-auto text-amber-400/80">removed</span>
              )}
            </label>
          ))}
          <div className="text-gray-600 italic pt-0.5">
            Exclude drops the face's plate on recompile (interior end caps are
            unplated — excluding them is a no-op).
          </div>
        </div>
      )}
    </div>
  );
};

// Editable detail for a loft (swept-band) cell: the two bounding stations'
// params, insert/remove-station, a Move gizmo that translates the
// WHOLE member, and the per-face EXCLUDE list. A face picked in the
// scene (face select-mode) arrives as selection.faceIndex and highlights its
// row. Openings on loft faces remain deferred (backend geometry pending).
export const LoftInfo: React.FC<{
  cell: BuilderCell;
  selection: BuilderSelection;
}> = ({ cell, selection }) => {
  const band = cell.loft;
  const gizmoMode = useCellBuilderStore((s) => s.gizmoMode);
  const setGizmoMode = useCellBuilderStore((s) => s.setGizmoMode);
  const insertLoftStation = useCellBuilderStore((s) => s.insertLoftStation);
  const removeLoftStation = useCellBuilderStore((s) => s.removeLoftStation);
  const loftMembers = useCellBuilderStore((s) => s.loftMembers);
  const setLoftMemberMetadata = useCellBuilderStore((s) => s.setLoftMemberMetadata);
  const groups = useCellBuilderStore((s) => s.groups);
  const setCellGroup = useCellBuilderStore((s) => s.setCellGroup);
  const setLoftMemberAxis = useCellBuilderStore((s) => s.setLoftMemberAxis);
  const engines = useCellBuilderStore((s) => s.engines);
  const selectedEngine = useCellBuilderStore((s) => s.selectedEngine);
  const profile = useLoftProfile();
  const supportsGrouping = Boolean(engines.find((e) => e.slug === selectedEngine)?.supports_grouping);
  const showAxis = (profile?.honours ?? []).includes("LOFT_AXIS");
  if (!band) return null;
  const member = band.member;
  const memberDoc = loftMembers.find((m) => m.NAME === member);
  const axis: LoftAxis = memberDoc?.LOFT_AXIS === "X" || memberDoc?.LOFT_AXIS === "Y" ? memberDoc.LOFT_AXIS : "Z";
  // The RAW `STATIONS` index of this bay's two bounding stations -- distinct from `band.bay`,
  // which counts only among INCLUDED stations and is the wrong index to edit/insert/delete by
  // the moment any station in the member is excluded (bug: editing the station at
  // `band.bay`/`band.bay + 1` silently edited a DIFFERENT station past the first exclusion).
  const loIndex = band.stationLoIndex;
  const hiIndex = band.stationHiIndex;
  // 2 stations -> a single bay: deleting the hi station would drop below the
  // TopoLoftMember minimum, so disable it.
  const atMin = band.bandCount <= 1;
  // Every station of the member, raw order, INCLUDING excluded ones -- so one can be
  // re-included from here, not just the current bay's two bounding stations. Falls back to
  // just those two when the member's own STATIONS have not (yet) loaded into the store (the
  // band's own cell metadata can arrive first) -- never an empty panel.
  const allStations: { index: number; station: LoftStation }[] = memberDoc?.STATIONS?.length
    ? memberDoc.STATIONS.map((station, index) => ({ index, station }))
    : [
        { index: loIndex, station: band.stationLo },
        { index: hiIndex, station: band.stationHi },
      ];
  // TopoLoftMember._station_poly_loops (and now the doc validator, comms/rest/procedural.py)
  // refuse a member with fewer than 2 included explicit (non-"intersection") stations -- so
  // excluding one more once only 2 remain must be refused HERE, before it ever reaches a doc
  // the server rejects.
  const explicitIncludedCount = allStations.filter(
    ({ station }) => station.TYPE !== "intersection" && station.INCLUDE !== false,
  ).length;
  const stationLabel = (index: number): string =>
    index === loIndex ? "Station" : index === hiIndex ? "→ next" : `Station ${index + 1}`;
  return (
    <div className="flex flex-col gap-1.5 px-1 pt-1">
      <div className="text-gray-400">
        Loft band — member <span className="text-gray-200">{member}</span>, bay{" "}
        {band.bay + 1} of {band.bandCount}
      </div>
      {/* The MEMBER's own fields -- distinct from a station's: which structure it belongs to
          (setCellGroup routes a loft band onto the member's STRUCTURE_NAME, never the band
          cell's own, unread, `cell.group`) and, for an engine that acts on it, its spine axis. */}
      <div className="flex items-center gap-2 flex-wrap">
        {supportsGrouping && (
          <label className="flex items-center gap-1" title="Which structure this loft belongs to (STRUCTURE_NAME)">
            <span className="text-gray-400">Structure</span>
            <select
              className={`${inputCls} flex-1 min-w-0`}
              aria-label="Structure (STRUCTURE_NAME)"
              value={memberDoc?.STRUCTURE_NAME ?? ""}
              onChange={(e) => setCellGroup(cell.id, e.target.value || null)}
            >
              <option value="">— none —</option>
              {groups.map((g) => (
                <option key={g.name} value={g.name}>
                  {g.name}
                </option>
              ))}
            </select>
          </label>
        )}
        {showAxis && (
          <label className="flex items-center gap-1" title="Spine axis the stations stack along, rotated before PLACEMENT">
            <span className="text-gray-400">Axis</span>
            <select
              className={inputCls}
              aria-label="Loft axis (LOFT_AXIS)"
              value={axis}
              onChange={(e) => setLoftMemberAxis(member, e.target.value as LoftAxis)}
            >
              <option value="X">X</option>
              <option value="Y">Y</option>
              <option value="Z">Z</option>
            </select>
          </label>
        )}
      </div>
      <div
        className="flex items-center gap-1"
        title="Move the whole loft member (drag the widget in the scene, or use the grid nudge)"
      >
        <span className="text-gray-300">gizmo</span>
        {(
          [
            ["translate", "Move"],
            ["none", "Off"],
          ] as const
        ).map(([m, label]) => (
          <button
            key={m}
            className={
              "px-1.5 py-0.5 rounded-sm " +
              (gizmoMode === m
                ? "bg-blue-600 text-white"
                : "bg-gray-700 text-gray-300 hover:bg-gray-600")
            }
            onClick={() => setGizmoMode(m)}
            aria-pressed={gizmoMode === m}
          >
            {label}
          </button>
        ))}
      </div>
      {allStations.map(({ index, station }) => (
        <EditableStation
          key={index}
          label={stationLabel(index)}
          member={member}
          stationIndex={index}
          station={station}
          refuseExclude={
            station.TYPE !== "intersection" && station.INCLUDE !== false && explicitIncludedCount <= 2
          }
        />
      ))}
      <div className="flex items-center gap-1">
        <button
          className={btn}
          onClick={() => insertLoftStation(member, loIndex)}
          title="Insert a station after this bay's lo station (splits the bay in two)"
        >
          Insert station
        </button>
        <button
          className={btn}
          disabled={atMin}
          onClick={() => removeLoftStation(member, hiIndex)}
          title={
            atMin
              ? "A loft member needs at least 2 stations"
              : "Delete this bay's hi station (merges the adjacent bays)"
          }
        >
          Delete station
        </button>
      </div>
      <LoftFaces
        band={band}
        pickedFaceIndex={
          selection.kind === "face" ? selection.faceIndex : undefined
        }
      />
      {/* Member-level user metadata (shared by all bays of this loft member). */}
      <MetadataFields
        idPrefix={member}
        meta={asMetaObject(memberDoc?.METADATA)}
        onCommit={(next) => setLoftMemberMetadata(member, next ?? {})}
      />
    </div>
  );
};
