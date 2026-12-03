"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const make = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (className) node.className = className;
    return node;
  };
  const keyOf = (row) => row.player_id + "\u001f" + row.season;
  const modelName = (name) => name === "median" ? "Position median" : "Ridge · alpha 1";
  const words = {
    pending_acquisition: "Pending acquisition", source_unavailable: "Source unavailable", excluded: "Excluded",
    eligible: "Eligible input", zero_minutes: "Zero minutes", no_training_for_position: "Unsupported position",
    ok: "Scored", unsupported_model: "Estimator not saved", not_scored: "Not in saved evaluation"
  };
  const number = (value) => value === undefined || value === null ? "Unavailable" : String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const money = (value, signed = false) => {
    if (value === undefined || value === null) return "Unavailable";
    const text = String(value), negative = text.startsWith("-"), positive = signed && !negative && !/^0(?:\.0+)?$/.test(text);
    const parts = text.replace(/^[+-]/, "").split(".");
    const integer = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    return (negative ? "−" : positive ? "+" : "") + "€" + integer + "." + (parts[1] || "00").padEnd(2, "0");
  };
  const compactMoney = (value) => {
    if (value === undefined || value === null) return "Unavailable";
    const integer = String(value).split(".")[0];
    if (integer.length > 12) return "€" + integer.slice(0, 3) + "…";
    if (integer.length >= 7) return "€" + integer.slice(0, -6) + "." + integer.slice(-6, -5) + "m";
    return money(value);
  };
  const date = (value) => {
    if (!value) return "Unavailable";
    const parsed = new Date(value + "T12:00:00Z");
    return Number.isNaN(parsed.valueOf()) ? String(value) : new Intl.DateTimeFormat("en-GB", {day: "numeric", month: "short", year: "numeric", timeZone: "UTC"}).format(parsed);
  };
  const cell = (row, value, className) => row.append(make("td", value, className));
  const fail = (message) => {
    $("integrity").textContent = message;
    $("integrity").className = "notice error";
    $("integrity").setAttribute("role", "alert");
    $("report-content").hidden = true;
  };
  async function start() {
    const raw = $("report-data").textContent;
    if (!window.crypto || !window.crypto.subtle) throw new Error("This browser cannot check local display integrity. Open the bundle in a current browser or regenerate the report.");
    const digest = Array.from(new Uint8Array(await window.crypto.subtle.digest("SHA-256", new TextEncoder().encode(raw))), (part) => part.toString(16).padStart(2, "0")).join("");
    if (digest !== $("report-data").dataset.sha256) throw new Error("Display integrity failed. Regenerate this report from the original verified saved run.");
    const data = JSON.parse(raw);
    if (data.schema_version !== 1 || !data.result || !Array.isArray(data.result.players) || !data.manifest) throw new Error("This report has an unsupported display schema. Regenerate it with a supported version.");
    const result = data.result, manifest = data.manifest, context = data.context;
    const players = result.players.map((row) => ({...row, disposition: "eligible"}));
    const byKey = new Map(players.map((row) => [keyOf(row), row]));
    const inventory = context.coverage ? context.coverage.candidates : [];
    for (const candidate of inventory) {
      const existing = byKey.get(keyOf(candidate));
      if (existing) { existing.disposition = candidate.status; existing.reason = candidate.reason; }
      else {
        const row = {...candidate, disposition: candidate.status, predictions: {}};
        players.push(row); byKey.set(keyOf(row), row);
      }
    }
    players.sort((left, right) => left.player_name.localeCompare(right.player_name, "en") || left.player_id.localeCompare(right.player_id, "en") || left.season.localeCompare(right.season, "en"));
    const models = Object.keys(result.models);
    const failedPhotos = new Set();
    const initial = players.find((row) => row.season === result.evaluation_season && Object.values(row.predictions).some((prediction) => prediction.status === "ok")) || players.find((row) => row.season === result.evaluation_season) || players[0];
    let selected = initial ? keyOf(initial) : null;
    let activeModel = models.includes("median") ? "median" : models[0];
    const select = $("model-select");
    for (const option of select.options) {
      option.disabled = !models.includes(option.value);
      if (option.disabled) option.textContent += " (not saved)";
    }
    select.value = activeModel;
    $("season-stamp").textContent = result.evaluation_season;
    $("integrity").textContent = "Saved-run checks passed at generation. This display’s content digest also matches. Digests detect changes; they do not authenticate the source.";
    $("integrity").className = "notice verified";
    $("report-content").hidden = false;
    $("player-count").textContent = number(players.length) + " player-seasons";
    for (const [id, field] of [["club-filter", "club"], ["position-filter", "position"], ["season-filter", "season"]]) {
      for (const value of [...new Set(players.map((row) => row[field]))].sort()) {
        const option = make("option", value); option.value = value; $(id).append(option);
      }
    }
    $("season-filter").value = result.evaluation_season;
    const buttons = new Map();
    let filtered = players;
    const rosterState = (row) => row.disposition !== "eligible" ? row.disposition : (row.predictions[activeModel] || {}).status || "not_scored";
    function showRoster() {
      const query = $("player-search").value.trim().toLocaleLowerCase("en");
      filtered = players.filter((row) => (!query || row.player_name.toLocaleLowerCase("en").includes(query) || row.player_id.toLocaleLowerCase("en").includes(query))
        && (!$("club-filter").value || row.club === $("club-filter").value)
        && (!$("position-filter").value || row.position === $("position-filter").value)
        && (!$("season-filter").value || row.season === $("season-filter").value));
      if (!filtered.some((row) => keyOf(row) === selected)) selected = filtered.length ? keyOf(filtered[0]) : null;
      $("player-list").replaceChildren(); buttons.clear();
      const fragment = document.createDocumentFragment();
      for (const row of filtered) {
        const item = make("li"), button = make("button", null, "player-button");
        button.type = "button"; button.dataset.playerId = row.player_id; button.dataset.season = row.season;
        button.setAttribute("aria-pressed", String(keyOf(row) === selected));
        button.setAttribute("aria-label", row.player_name + ", " + row.club + ", " + row.season + ", player ID " + row.player_id);
        const initials = row.player_name.trim().split(/\s+/).slice(0, 2).map((part) => part[0]).join("");
        button.append(make("span", initials, "player-initials"));
        const label = make("span", null, "player-label");
        label.append(make("strong", row.player_name), make("small", row.club + " / " + row.position));
        button.append(label);
        const state = rosterState(row);
        const reference = make("span", state === "ok" ? compactMoney(row.reference_eur) : (words[state] || state), state === "ok" ? "row-value" : "row-value row-state");
        if (state === "ok") { reference.title = money(row.reference_eur); reference.setAttribute("aria-label", "Dated market reference " + money(row.reference_eur)); }
        button.append(reference);
        button.addEventListener("click", () => { selected = keyOf(row); updateSelection(); });
        item.append(button); fragment.append(item); buttons.set(keyOf(row), button);
      }
      $("player-list").append(fragment);
      $("empty-search").hidden = filtered.length !== 0;
      $("search-count").textContent = number(filtered.length) + " of " + number(players.length) + " player-seasons";
      updateSelection();
    }
    function renderPortrait(row) {
      const host = $("portrait"); host.replaceChildren();
      const photo = Object.hasOwn(context.photos, row.player_id) ? context.photos[row.player_id] : null;
      const fallback = (broken = false) => {
        host.replaceChildren();
        const block = make("div", null, "portrait-fallback");
        const silhouette = make("div", null, "portrait-placeholder");
        silhouette.setAttribute("aria-hidden", "true");
        silhouette.append(make("span", null, "placeholder-head"), make("span", null, "placeholder-shirt"));
        block.append(silhouette, make("small", "Portrait unavailable"));
        host.append(block);
        $("photo-caption").textContent = broken ? "The local portrait asset could not be loaded. Restore the complete report or regenerate it; this identity is included in the photo gap list." : "Authentic portrait not available. This identity remains on the photo gap list.";
      };
      if (!photo) { fallback(); return; }
      const image = make("img");
      image.alt = (photo.kind === "fictional" ? "Clearly fictional demo portrait of " : "Verified portrait of ") + row.player_name;
      image.width = photo.width; image.height = photo.height; image.src = photo.path;
      image.addEventListener("error", () => {
        failedPhotos.add(row.player_id);
        if (host.contains(image)) fallback(true);
        renderCoverage();
      }, {once: true});
      image.addEventListener("load", () => {
        if (failedPhotos.delete(row.player_id)) renderCoverage();
      }, {once: true});
      host.append(image);
      $("photo-caption").textContent = photo.kind === "fictional" ? "Fictional demo identity and portrait. " + photo.permission + " Source: " + photo.source + "." : "Identification portrait; its kit does not establish historical club membership. " + photo.permission + " Source: " + photo.source + ".";
    }
    function renderFee(row) {
      const fee = context.fees[keyOf(row)];
      $("fee-source").textContent = "";
      if (!fee || fee.status === "unavailable") {
        $("fee-value").textContent = "Unavailable";
        $("fee-detail").textContent = fee ? fee.reason : "No qualified cached permanent-transfer record was supplied for this player-season.";
        return;
      }
      $("fee-value").textContent = fee.status === "free" ? "Free transfer" : fee.status === "undisclosed" ? "Undisclosed fee" : money(fee.amount_eur);
      $("fee-detail").textContent = fee.origin + " to " + fee.destination + ". " + date(fee.transfer_date) + ", " + fee.elapsed_days + " days after the valuation cutoff.";
      $("fee-source").textContent = "Source: " + fee.source + (fee.basis ? ". Fee basis: " + fee.basis.replaceAll("_", " ") + "." : ". Amount not disclosed; no zero has been substituted.");
    }
    function updateSelection() {
      for (const [key, button] of buttons) button.setAttribute("aria-pressed", String(key === selected));
      const row = byKey.get(selected);
      $("selected-detail").hidden = !row; $("detail-empty").hidden = Boolean(row);
      if (!row) return;
      $("selection-context").textContent = row.season + " / " + (words[row.disposition] || row.disposition);
      for (const [id, field] of [["selected-name", "player_name"], ["selected-club", "club"], ["selected-role", "position"], ["selected-season", "season"], ["selected-id", "player_id"]]) $(id).textContent = row[field];
      $("selected-age").textContent = row.age_at_cutoff === undefined ? "Unverified" : row.age_at_cutoff;
      for (const [id, field] of [["selected-minutes", "minutes"], ["selected-goals", "goals"], ["selected-assists", "assists"]]) $(id).textContent = number(row[field]);
      $("selected-cutoff").textContent = date(row.feature_cutoff_date);
      const prediction = row.predictions[activeModel];
      const state = row.disposition !== "eligible" ? row.disposition : prediction ? prediction.status : "not_scored";
      $("estimate-label").textContent = modelName(activeModel) + " estimate";
      $("estimate-value").textContent = prediction && state === "ok" ? money(prediction.estimate_eur) : "Unavailable";
      $("estimate-value").classList.toggle("long-value", $("estimate-value").textContent.length > 19);
      $("estimate-state").textContent = state === "ok" ? "Saved historical estimate · EUR" : words[state] || state;
      $("reference-value").textContent = money(row.reference_eur);
      $("reference-date").textContent = row.reference_valuation_date ? date(row.reference_valuation_date) : "Reference not qualified";
      $("gap-value").textContent = prediction && state === "ok" ? money(prediction.signed_gap_eur, true) : "Unavailable";
      const reasons = {
        ok: "A retrospective estimate of a published market reference. This is not a guaranteed sale price or a bargain recommendation.",
        zero_minutes: "This row has zero playing minutes and is not scored. A known zero is preserved; it is not missing data.",
        no_training_for_position: "This estimator has no eligible historical training rows for this position. No substitute estimate is shown.",
        not_scored: "This candidate is not present in the saved evaluation. Generate a new run from qualified input to obtain a prediction.",
        pending_acquisition: "Registered source inputs are still pending. No source failure or model estimate is inferred.",
        source_unavailable: "The source input is unavailable. This is distinct from an endpoint that has not been acquired.",
        excluded: "This candidate did not meet the recorded source qualification rules and is excluded from fitting and scoring."
      };
      $("status-reason").textContent = reasons[state] + (row.reason ? " " + row.reason : "");
      renderPortrait(row); renderFee(row);
    }
    function renderLedger() {
      const count = result.coverage.paired_row_count;
      $("paired-caption").textContent = number(count) + " shared paired rows / " + number(result.coverage.holdout_row_count) + " input holdout rows";
      $("model-ledger").replaceChildren();
      for (const name of models) {
        const model = result.models[name], metrics = model.paired_metrics;
        const row = make("tr");
        cell(row, modelName(name), "model-name");
        cell(row, number(count) + " paired / " + number(model.scored_row_count) + " available");
        for (const field of ["mean_absolute_error_eur", "median_absolute_error_eur", "mean_signed_error_eur"]) cell(row, money(metrics[field], field === "mean_signed_error_eur"));
        $("model-ledger").append(row);
      }
      const model = result.models[activeModel];
      const sensitivity = model.unseen_to_fit;
      $("overlap-caption").textContent = modelName(activeModel) + ": " + number(model.training_id_overlap_count) + " paired player IDs also occur in training. Unseen-to-fit sensitivity: " + number(sensitivity.scored_row_count) + " scored rows; MAE " + money(sensitivity.metrics.mean_absolute_error_eur) + ", median absolute error " + money(sensitivity.metrics.median_absolute_error_eur) + ", mean signed error " + money(sensitivity.metrics.mean_signed_error_eur, true) + ". Derived from the same saved predictions; no refit.";
      $("largest-misses").replaceChildren();
      $("misses-caption").textContent = modelName(activeModel) + "; ranked by absolute error on the paired comparison keys.";
      if (!model.largest_misses.length) $("largest-misses").append(make("li", "No scored rows; error metrics are unavailable."));
      for (const miss of model.largest_misses) {
        const item = make("li"), label = make("span"), button = make("button", miss.player_name);
        button.type = "button";
        button.addEventListener("click", () => {
          $("player-search").value = ""; $("club-filter").value = ""; $("position-filter").value = ""; $("season-filter").value = "";
          selected = keyOf(miss); showRoster(); $("workspace").scrollIntoView(); buttons.get(selected)?.focus({preventScroll: true});
        });
        label.append(button, make("small", miss.player_id + " / " + miss.season));
        item.append(label, make("strong", money(miss.signed_gap_eur, true))); $("largest-misses").append(item);
      }
      renderGroups();
    }
    function renderGroups() {
      const groups = result.models[activeModel].subgroups[$("group-select").value] || [];
      $("subgroup-table").replaceChildren();
      for (const group of groups) {
        const row = make("tr"); cell(row, group.group); cell(row, number(group.scored_row_count) + " / " + number(group.candidate_row_count));
        cell(row, money(group.mean_absolute_error_eur ?? group.metrics?.mean_absolute_error_eur)); $("subgroup-table").append(row);
      }
      if (!groups.length) { const row = make("tr"); const empty = make("td", "No groups in this saved evaluation."); empty.colSpan = 3; row.append(empty); $("subgroup-table").append(row); }
    }
    function renderCoverage() {
      $("coverage-counts").replaceChildren();
      const counts = context.coverage ? context.coverage.counts : {eligible: result.coverage.holdout_row_count};
      $("coverage-basis").textContent = context.coverage ? "Supplied candidate inventory, snapshot " + date(context.coverage.snapshot_date) + "." : "Only rows supplied in the input CSV. No provider candidate population was supplied.";
      $("coverage-total").textContent = number(players.length) + " displayed player-seasons / " + number(result.coverage.holdout_row_count) + " saved input holdout rows";
      for (const state of ["eligible", "pending_acquisition", "source_unavailable", "excluded"]) {
        const block = make("div"); block.append(make("dt", words[state]), make("dd", context.coverage || state === "eligible" ? number(counts[state] || 0) : "Not supplied")); $("coverage-counts").append(block);
      }
      const scored = result.models[activeModel].scored_row_count;
      $("coverage-explanation").textContent = number(result.coverage.training_row_count) + " training rows. " + number(result.coverage.holdout_row_count) + " holdout rows. " + number(scored) + " rows scored by " + modelName(activeModel) + "; " + number(result.coverage.paired_row_count) + " shared paired keys. Zero-minute rows: " + number(result.coverage.zero_minutes_count) + ". Unsupported position rows: " + number(result.coverage.unsupported_position_count) + ". Candidate eligibility, available predictions and paired comparisons use separate denominators.";
      $("coverage-table").replaceChildren();
      for (const player of players) {
        const row = make("tr"); cell(row, player.player_name + " / " + player.player_id); cell(row, player.season + " / " + player.club);
        cell(row, words[player.disposition]); cell(row, player.reason || (words[(player.predictions[activeModel] || {}).status] || "Not in saved evaluation")); $("coverage-table").append(row);
      }
      const identities = [...new Set(players.map((row) => row.player_id))];
      const authentic = identities.filter((id) => (Object.hasOwn(context.photos, id) ? context.photos[id].kind : null) === "authentic" && !failedPhotos.has(id)).length;
      const fictional = identities.filter((id) => (Object.hasOwn(context.photos, id) ? context.photos[id].kind : null) === "fictional" && !failedPhotos.has(id)).length;
      const gaps = identities.filter((id) => (Object.hasOwn(context.photos, id) ? context.photos[id].kind : null) !== "authentic" || failedPhotos.has(id));
      $("photo-coverage").textContent = "Authentic verified portraits: " + authentic + " / " + identities.length + " displayed identities. " + (fictional ? fictional + " explicitly fictional demo portrait(s). " : "") + gaps.length + " authentic portraits still missing. " + (failedPhotos.size ? failedPhotos.size + " local portrait asset(s) failed to load. " : "") + "A labeled fallback does not complete portrait coverage.";
      $("photo-gaps").hidden = gaps.length === 0;
      $("photo-gap-summary").textContent = "Inspect " + gaps.length + " missing portrait identities";
      $("photo-gap-list").replaceChildren();
      const identityRows = new Map(players.map((row) => [row.player_id, row]));
      for (const id of gaps) {
        const item = make("li"), row = identityRows.get(id);
        item.append(make("strong", row.player_name), make("span", id));
        $("photo-gap-list").append(item);
      }
    }
    function renderEvidence() {
      $("evidence-timing").textContent = "Saved run created " + manifest.created_at + ". Estimates are fixed to " + result.evaluation_season + "; current imagery does not change dated football features.";
      const items = [
        ["Input file SHA-256", manifest.input_sha256], ["Canonical input SHA-256", manifest.canonical_input_sha256],
        ["Result SHA-256", manifest.result_sha256], ["Display SHA-256", digest],
        ["Implementation", JSON.stringify(manifest.implementation)], ["Environment", JSON.stringify(manifest.environment)],
        ["Model settings", JSON.stringify(manifest.settings)], ["Split and paired keys", number(manifest.split.training_keys.length) + " training / " + number(manifest.split.holdout_keys.length) + " holdout / " + number(manifest.split.paired_keys.length) + " paired"]
      ];
      for (const [label, value] of items) { const row = make("div"); row.append(make("dt", label), make("dd", value)); $("evidence-data").append(row); }
    }
    for (const id of ["player-search", "club-filter", "position-filter", "season-filter"]) $(id).addEventListener(id === "player-search" ? "input" : "change", showRoster);
    $("reset-filters").addEventListener("click", () => { for (const id of ["player-search", "club-filter", "position-filter", "season-filter"]) $(id).value = ""; showRoster(); $("player-search").focus(); });
    select.addEventListener("change", () => { activeModel = select.value; showRoster(); renderLedger(); renderCoverage(); });
    $("group-select").addEventListener("change", renderGroups);
    showRoster(); renderLedger(); renderCoverage(); renderEvidence();
  }
  start().catch((error) => fail(error instanceof SyntaxError ? "Report data could not be read. Regenerate this bundle from a verified saved run." : error.message || "This workspace could not open. Regenerate it from a verified saved run."));
})();
