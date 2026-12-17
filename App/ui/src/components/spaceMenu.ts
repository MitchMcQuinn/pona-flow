export interface SpaceMenuSpace {
  id: string;
  label: string;
}

export type SpaceMenuEntry =
  | { kind: "space"; id: string; label: string }
  | { kind: "create"; label: "create space" };

/**
 * Menu order for the top-bar space name: the caller's spaces, then "create space"
 * when this account may add one. The create row is last so the list ends on it.
 */
export function spaceMenuEntries(spaces: SpaceMenuSpace[], canCreate: boolean): SpaceMenuEntry[] {
  const entries: SpaceMenuEntry[] = spaces.map((space) => ({
    kind: "space",
    id: space.id,
    label: space.label
  }));
  if (canCreate) entries.push({ kind: "create", label: "create space" });
  return entries;
}
