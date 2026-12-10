"use client";
import type { EconomicDetails, LossClassification, Offerta } from "@/lib/types";

const lossLabels: Record<LossClassification, string> = {
  netto_esplicito: "Netto esplicito", lordo_esplicito: "Lordo esplicito",
  netto_dedotto: "Netto dedotto", lordo_dedotto: "Lordo dedotto",
  netto_presunto: "Netto presunto", ambiguo: "Ambiguo",
};
const dispatchLabels = { included: "Già incluso", explicit: "Importo documentale", regulated: "Valore centralizzato", not_applicable: "Non applicabile", unknown: "Non determinato" } as const;
const asDetails = (value: Offerta["economic_details"]): EconomicDetails | null => value && "schema_version" in value ? value as EconomicDetails : null;
const value = (input: string) => input === "" ? null : input;

export default function EconomicVerification({ offer, onChange, onPreview, busy = false }: { offer: Offerta; onChange: (offer: Offerta) => void; onPreview: () => void; busy?: boolean }) {
  const details = asDetails(offer.economic_details);
  if (!details) return <section className="economic-verification"><h3>Verifica economica</h3><div className="alert">Offerta storica non verificata. I coefficienti predefiniti non costituiscono dati documentali. Completa le informazioni economiche prima di considerarla verificata o confrontabile.</div></section>;
  const update = (patch: Partial<EconomicDetails>) => onChange({ ...offer, economic_details: { ...details, ...patch } });
  const original = details.original_price, spread = details.spread, dispatch = details.dispatch;
  const gas = offer.tipo_fornitura === "Gas", variable = offer.tariffa === "Variabile";
  const unit = gas ? "EUR/Smc" : "EUR/kWh";
  const status = details.review_status === "verified" || details.review_status === "normalized";
  return <section className="economic-verification"><div className="economic-heading"><div><span className="panel-number">CONTROLLO DOCUMENTALE</span><h3>Verifica economica</h3></div><span className={`economic-status ${status ? "ready" : "review"}`}>{status ? "Economicamente verificata" : "Verifica richiesta"}</span></div>
    <div className="form-grid">
      <label>Prezzo originale<input type="number" step="any" value={original.value ?? ""} onChange={e => update({ original_price: { ...original, value: value(e.target.value) } })} /></label>
      <label>Unità<select value={original.unit ?? unit} onChange={e => update({ original_price: { ...original, unit: e.target.value } })}><option>EUR/kWh</option><option>EUR/Smc</option></select></label>
      <label>Denominazione documentale<input value={original.label ?? ""} onChange={e => update({ original_price: { ...original, label: value(e.target.value) } })} /></label>
      <label>Perimetro del prezzo<select value={original.scope} onChange={e => update({ original_price: { ...original, scope: e.target.value as EconomicDetails["original_price"]["scope"] } })}><option value="energy_only">Sola energia</option><option value="all_in">Omnicomprensivo</option><option value="unknown">Non determinato</option></select></label>
      {!gas && !variable && <><label>Classificazione perdite<select value={details.loss_classification ?? "ambiguo"} onChange={e => update({ loss_classification: e.target.value as LossClassification })}>{Object.entries(lossLabels).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select></label><label>Coefficiente perdite<input type="number" step="any" min="0.000001" value={offer.loss_coefficient} onChange={e => onChange({ ...offer, loss_coefficient: e.target.value === "" ? 1 : Number(e.target.value) })} /></label><label>Prezzo netto normalizzato<input readOnly value={offer.prezzo_kwh ?? ""} /></label><label>Prezzo con perdite<input readOnly value={offer.economic_preview?.fixed_price_with_losses ?? "Aggiorna anteprima"} /></label></>}
      {variable && <><label>Indice<input value={details.reference_index ?? (gas ? "PSV" : "PUN")} onChange={e => update({ reference_index: value(e.target.value) })} /></label><label>Coefficiente indice<input type="number" step="any" min="0.000001" value={offer.index_coefficient} onChange={e => onChange({ ...offer, index_coefficient: e.target.value === "" ? 1 : Number(e.target.value) })} /></label><label>Spread originale<input type="number" step="any" value={spread.pure ?? ""} onChange={e => update({ spread: { ...spread, pure: value(e.target.value) } })} /></label><label>Coefficiente spread<input type="number" step="any" value={spread.coefficient} onChange={e => update({ spread: { ...spread, coefficient: e.target.value } })} /></label><label>Maggiorazione normalizzata<input type="number" step="any" value={spread.normalized ?? ""} onChange={e => update({ spread: { ...spread, normalized: value(e.target.value) } })} /></label><label>Stato spread<select value={spread.status} onChange={e => update({ spread: { ...spread, status: e.target.value as EconomicDetails["spread"]["status"] } })}><option value="documented">Documentato</option><option value="explicit_zero">Zero documentale</option><option value="proposed_zero">Zero proposto da confermare</option><option value="confirmed_zero">Zero confermato</option><option value="unknown">Non determinato</option></select></label></>}
      <label>Modalità {gas ? "CCR" : "dispacciamento"}<select value={dispatch.mode} onChange={e => update({ dispatch: { ...dispatch, mode: e.target.value as EconomicDetails["dispatch"]["mode"], value: e.target.value === "explicit" ? dispatch.value : null } })}>{Object.entries(dispatchLabels).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      {dispatch.mode === "explicit" && <label>Importo documentale<input type="number" step="any" value={dispatch.value ?? ""} onChange={e => update({ dispatch: { ...dispatch, value: value(e.target.value), unit } })} /></label>}
      <label>Altri corrispettivi unitari<input type="number" step="any" value={offer.additional_unit_cost} onChange={e => onChange({ ...offer, additional_unit_cost: e.target.value === "" ? 0 : Number(e.target.value) })} /></label>
      <label>Quota commerciale mensile<input type="number" step="any" value={offer.costo_fisso ?? ""} onChange={e => onChange({ ...offer, costo_fisso: e.target.value === "" ? null : Number(e.target.value) })} /></label>
      <label>Stato revisione<select value={details.review_status} onChange={e => update({ review_status: e.target.value as EconomicDetails["review_status"] })}><option value="verified">Verificata</option><option value="normalized">Normalizzata</option><option value="insufficient">Informazioni insufficienti</option><option value="legacy_unverified">Legacy non verificata</option></select></label>
    </div>
    {details.loss_classification === "netto_presunto" && <div className="alert">Perdite di rete non specificate nella CTE. Prezzo considerato netto secondo la convenzione NET BILLY.</div>}
    {(details.loss_classification === "ambiguo" || dispatch.mode === "unknown" || spread.status === "proposed_zero" || spread.status === "unknown") && <div className="alert error">Verifica operatore richiesta: l’offerta può essere archiviata, ma non deve essere considerata economicamente verificata o utilizzabile nel confronto.</div>}
    {dispatch.mode === "regulated" && <p className="form-note">Verrà utilizzato il valore centralizzato del periodo; un valore mancante non viene convertito in zero.</p>}
    <button className="button outline" type="button" disabled={busy} onClick={onPreview}>{busy ? "Normalizzazione…" : "Aggiorna anteprima normalizzata"}</button>
  </section>;
}
