/**
 * How a unit is named on a document: by its ITEM and its code, never the code alone
 * (2026-12-13).
 *
 * A serial is unique within an item, not across items — a phone and its charger may
 * both be `A1001`, and the GRN has always accepted that. Every check that counted
 * codes alone treated the second item's `A1001` as the first's: "selected in more
 * than one package", and a picker that hid the charger's unit once the phone's was
 * packed. The server keys the same way (`warehouse/service.py` `unit_key`).
 */

export type UnitKey = string;

export const unitKey = (itemId: number | string, code: string): UnitKey =>
  `${itemId}|${code.trim().toLowerCase()}`;

type PackedLine = { item_id: number; item_name?: string | null; item_code?: string | null;
  serial_numbers?: string[] | null };

/** The codes packed more than once across a consignment's cartons — per item. */
export function packedTwice(packages: { items: PackedLine[] }[]): { code: string; item: string }[] {
  const seen = new Map<UnitKey, number>();
  const twice: { code: string; item: string }[] = [];
  packages.forEach((pkg) => pkg.items.forEach((line) => {
    (line.serial_numbers ?? []).forEach((code) => {
      const key = unitKey(line.item_id, code);
      const count = (seen.get(key) ?? 0) + 1;
      seen.set(key, count);
      if (count === 2) twice.push({ code, item: line.item_name || line.item_code || `item ${line.item_id}` });
    });
  }));
  return twice;
}

/** The unit keys carried by every row except the one being edited. */
export function unitsElsewhere(
  packages: { items: PackedLine[] }[], isThisRow: (packageIndex: number, line: PackedLine) => boolean,
): Set<UnitKey> {
  const used = new Set<UnitKey>();
  packages.forEach((pkg, index) => pkg.items.forEach((line) => {
    if (isThisRow(index, line)) return;
    (line.serial_numbers ?? []).forEach((code) => used.add(unitKey(line.item_id, code)));
  }));
  return used;
}
