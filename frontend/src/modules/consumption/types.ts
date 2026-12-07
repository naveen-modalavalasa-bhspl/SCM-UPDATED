export interface Page<T> { items: T[]; total: number; page: number; size: number }

export type EntryType = "CONSUMPTION" | "WASTAGE";
export type EntryStatus = "POSTED" | "REVERSED";

export interface Meta {
  entry_types: { value: EntryType; label: string; hint: string }[];
  wastage_reasons: { value: string; label: string }[];
}

export interface Point { id: number; name: string | null }

/** One shelf row the signed-in user holds and may take from. */
export interface StockLine {
  item_id: number;
  item_code: string | null;
  item_name: string | null;
  uom_code: string | null;
  warehouse_id: number;
  warehouse_name: string | null;
  bin_id: number;
  bin_code: string | null;
  batch_id: number;
  batch_no: string | null;
  expiry_date: string | null;
  brand_id: number;
  variant_id: number;
  model_id: number;
  brand_name: string | null;
  variant_name: string | null;
  model_name: string | null;
  available_qty: number | string;
  recordable: boolean;
  blocked_reason: string | null;
}

export interface EntryLine {
  id: number;
  item_id: number;
  item_code: string | null;
  item_name: string | null;
  uom_code: string | null;
  quantity: number | string;
  batch_no: string | null;
  expiry_date: string | null;
  brand_id: number;
  variant_id: number;
  model_id: number;
  brand_name?: string | null;
  variant_name?: string | null;
  model_name?: string | null;
}

export interface Entry {
  id: number;
  consumption_no: string;
  entry_type: EntryType;
  status: EntryStatus;
  warehouse_id: number;
  warehouse_name: string | null;
  consumed_on: string;
  reason: string | null;
  remarks: string | null;
  total_qty: number | string;
  line_count: number;
  created_by_name: string | null;
  created_at: string | null;
  reversed_by_name: string | null;
  reversed_at: string | null;
  reversal_reason: string | null;
  can_reverse: boolean;
  items: EntryLine[];
}

export interface EntryLineInput {
  item_id: number;
  quantity: number;
  bin_id: number;
  batch_id: number;
  brand_id: number;
  variant_id: number;
  model_id: number;
}

export interface EntryInput {
  entry_type: EntryType;
  warehouse_id: number;
  consumed_on?: string;
  reason?: string | null;
  remarks?: string | null;
  items: EntryLineInput[];
}
