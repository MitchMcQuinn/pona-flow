import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { createPortal } from "react-dom";
import { spaceMenuEntries } from "./spaceMenu";

interface SpaceSwitcherProps {
  spaces: Array<{ id: string; label: string }>;
  selectedSpaceId: string | null;
  canCreateSpace: boolean;
  onSelectSpace: (spaceId: string) => void;
  onCreateSpace: () => void;
}

function Caret() {
  return (
    <span className="topbarSpaceCaret" aria-hidden="true">
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8">
        <path d="M3.2 6.1 8 11 12.8 6.1" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </span>
  );
}

/**
 * The space name in the top bar. Opening it lists this user's spaces and, when
 * they may add one, ends with "create space".
 */
export function SpaceSwitcher({
  spaces,
  selectedSpaceId,
  canCreateSpace,
  onSelectSpace,
  onCreateSpace
}: SpaceSwitcherProps) {
  const [open, setOpen] = useState(false);
  const [menuStyle, setMenuStyle] = useState<CSSProperties>({});
  const toggleRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const entries = useMemo(
    () => spaceMenuEntries(spaces, canCreateSpace),
    [spaces, canCreateSpace]
  );
  const spaceLabel =
    spaces.find((space) => space.id === selectedSpaceId)?.label || selectedSpaceId || "";

  useLayoutEffect(() => {
    if (!open) return;

    function position() {
      const toggle = toggleRef.current;
      if (!toggle) return;
      const rect = toggle.getBoundingClientRect();
      const measured = menuRef.current?.scrollWidth ?? rect.width;
      const width = Math.min(420, Math.max(220, rect.width, measured));
      let left = rect.left;
      const maxLeft = window.innerWidth - width - 12;
      if (left > maxLeft) left = Math.max(12, maxLeft);
      const next: CSSProperties = {
        position: "fixed",
        top: rect.bottom + 6,
        left,
        width,
        zIndex: 1100
      };
      setMenuStyle((prev) =>
        prev.top === next.top && prev.left === next.left && prev.width === next.width ? prev : next
      );
    }

    position();
    const frame = window.requestAnimationFrame(position);
    window.addEventListener("resize", position);
    window.addEventListener("scroll", position, true);
    return () => {
      window.cancelAnimationFrame(frame);
      window.removeEventListener("resize", position);
      window.removeEventListener("scroll", position, true);
    };
  }, [open, entries]);

  useEffect(() => {
    if (!open) return;
    function onDocClick(event: MouseEvent) {
      const target = event.target as Node;
      if (toggleRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      setOpen(false);
      toggleRef.current?.focus();
    }
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  function chooseSpace(spaceId: string) {
    setOpen(false);
    onSelectSpace(spaceId);
  }

  function chooseCreate() {
    setOpen(false);
    onCreateSpace();
  }

  const menu = open ? (
    <div
      ref={menuRef}
      id="space-selector-menu"
      className="builderPickerMenu builderPickerMenuFloating builderPickerMenuHug topbarSpaceMenu"
      data-testid="space-selector-menu"
      role="menu"
      aria-label="spaces"
      style={menuStyle}
    >
      {entries.map((entry) =>
        entry.kind === "space" ? (
          <button
            key={entry.id}
            type="button"
            role="menuitemradio"
            aria-checked={entry.id === selectedSpaceId}
            className={"builderPickerItem" + (entry.id === selectedSpaceId ? " is-selected" : "")}
            data-testid="space-menu-item"
            data-space-id={entry.id}
            onClick={() => chooseSpace(entry.id)}
          >
            {entry.label}
          </button>
        ) : (
          <button
            key="create"
            type="button"
            role="menuitem"
            className="builderPickerCreate"
            data-testid="space-menu-create"
            onClick={chooseCreate}
          >
            {entry.label}
          </button>
        )
      )}
    </div>
  ) : null;

  return (
    <>
      <button
        ref={toggleRef}
        id="space-selector"
        type="button"
        className="topbarSpaceName"
        data-tour="space-picker"
        data-testid="space-selector"
        data-space-id={selectedSpaceId || ""}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls="space-selector-menu"
        aria-label={spaceLabel ? `spaces, ${spaceLabel}` : "spaces"}
        title="spaces"
        onClick={() => setOpen((value) => !value)}
      >
        <span className="topbarSpaceLabel">{spaceLabel}</span>
        <Caret />
      </button>
      {menu ? createPortal(menu, document.body) : null}
    </>
  );
}
