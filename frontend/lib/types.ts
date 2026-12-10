export type DispatchMode = "included" | "explicit" | "regulated" | "not_applicable" | "unknown";
export type LossClassification = "netto_esplicito" | "lordo_esplicito" | "netto_dedotto" | "lordo_dedotto" | "netto_presunto" | "ambiguo";
export type ReviewStatus = "verified" | "normalized" | "legacy_unverified" | "insufficient";
export type EconomicDetails = {
  schema_version: 1;
  original_price: { value: string | null; unit: string | null; label: string | null; scope: "energy_only" | "all_in" | "unknown" };
  loss_classification: LossClassification | null;
  spread: { pure: string | null; coefficient: string; normalized: string | null; unit: string | null; status: "documented" | "explicit_zero" | "proposed_zero" | "confirmed_zero" | "unknown" };
  dispatch: { mode: DispatchMode; value: string | null; unit: string | null; regulatory_reference: string | null };
  reference_index: string | null; documentary_formula: string | null; documentary_components: Record<string, unknown>[];
  evidence: { page: number | null; text: string | null };
  review_status: ReviewStatus; warning: string | null;
};
export type EconomicScope = {
  status: "verified" | "manual_review" | "not_applicable" | string;
  reason?: string | null;
  source?: string | null;
  sales_semantics?: string | null;
  sales_includes_fixed?: boolean | null;
};
export type Offerta = {
  fornitore: string; nome_offerta: string; tipologia_cliente: string; tariffa: string;
  prezzo_kwh: number | null; spread: number | null; costo_fisso: number | null;
  index_coefficient: number; loss_coefficient: number; additional_unit_cost: number;
  economic_details: EconomicDetails | Record<string, never>;
  economic_preview?: { fixed_price_with_losses: number | null; archive_eligible: boolean; economically_verified: boolean; comparison_eligible: boolean };
  min_power_kw?: number | null; max_power_kw?: number | null;
  validita?: string | null; valid_from?: string | null; valid_until?: string | null; fonte_cte: string | null; vincoli: string | null; notes?: string | null; tipo_fornitura: string;
};
export type Bolletta = {
  cliente?: string; indirizzo?: string; pod?: string; kwh_totali: number;
  mesi_bolletta: number; spesa_materia_energia: number; spesa_vendita_energia: number; quota_fissa_vendita: number;
  tipo_fornitura: string; tipologia_cliente: string; economic_scope?: EconomicScope | null;
};
export type Confronto = {
  id?: string; fornitore: string; nome_offerta: string; tariffa: string;
  prezzo_kwh: number; costo_fisso: number; totale_simulato: number;
  prezzo_effettivo_pagato: number | null; differenza_mensile: number; risparmio_annuo: number; tipo_differenza: string; percentuale: number; notes?: string | null; valid_from?: string | null; valid_until?: string | null;
  unita_prezzo?: "EUR/kWh" | "EUR/Smc"; economic_status?: string; economic_warnings?: string[]; centralized_charge_reference_date?: string | null;
  cte?: { filename: string; url: string } | null;
};
export type BillResult = { bolletta: Bolletta; offerte: Confronto[] };
