import type { ParseToggles } from "./Overlays";

export function ParseToggleBar({
  toggles,
  onChange,
}: {
  toggles: ParseToggles;
  onChange: (next: ParseToggles) => void;
}) {
  const items: [keyof ParseToggles, string][] = [
    ["blocks", "Blocks"],
    ["glyphs", "Glyph boxes"],
    ["cells", "Table cells"],
    ["order", "Order"],
    ["labels", "Roles"],
  ];
  return (
    <fieldset className="insp-toggles">
      <legend className="visually-hidden">Layers</legend>
      {items.map(([key, label]) => (
        <label key={key}>
          <input
            type="checkbox"
            checked={toggles[key]}
            onChange={(event) => onChange({ ...toggles, [key]: event.target.checked })}
          />{" "}
          {label}
        </label>
      ))}
    </fieldset>
  );
}
