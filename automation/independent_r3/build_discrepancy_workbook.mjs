#!/usr/bin/env node
import fs from "node:fs/promises";
import path from "node:path";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";

const JBI_ITEMS = [
  "Were the two groups similar and recruited from the same population?",
  "Were exposures measured similarly to assign people to exposed and unexposed groups?",
  "Was exposure measured validly and reliably?",
  "Were confounding factors identified?",
  "Were strategies to deal with confounding factors stated?",
  "Were participants free of the outcome at the start of the study (or at the moment of exposure)?",
  "Were outcomes measured validly and reliably?",
  "Was follow-up time reported and sufficient for outcomes to occur?",
  "Was follow-up complete, and if not, were reasons described?",
  "Were strategies to address incomplete follow-up used?",
  "Was appropriate statistical analysis used?",
];

const QUANTITATIVE_ESTIMATE_FIELDS = [
  "effect_type",
  "effect_size",
  "ci_lower",
  "ci_upper",
  "ci_level",
  "total_n",
  "cases",
  "p_value",
];

const FIELD_LABELS = {
  decision: "Screening decision",
  exclusion_code: "Eligibility / exclusion code",
  population: "Primary estimate — population",
  exposure_measurement: "Primary estimate — exposure measurement",
  contrast: "Primary estimate — contrast / estimand",
  adjustment: "Primary estimate — adjustment set",
  effect_type: "Primary estimate — effect measure",
  effect_size: "Primary estimate — effect value",
  ci_lower: "Primary estimate — CI lower bound",
  ci_upper: "Primary estimate — CI upper bound",
  ci_level: "Primary estimate — CI level",
  total_n: "Primary estimate — total N",
  cases: "Primary estimate — cases",
  p_value: "Primary estimate — P value",
};

const WIDTHS = {
  summary: [13, 38, 25, 24, 26, 26, 19, 19, 42, 42, 68, 40],
  rationale: [13, 38, 25, 24, 52, 52],
  differences: [13, 26, 22, 38, 32, 43, 43, 56, 30, 30],
  jbi: [13, 33, 26, 40, 22, 22, 22, 68, 68],
  estimates: [13, 36, 25, 25, 20, 17, 18, 65, 24, 17, 17, 13, 13, 13, 17, 16, 15, 20, 17, 18, 62],
};

function help() {
  return `Usage: build_discrepancy_workbook.mjs --samples <source_index.json|batch-manifest.json> --source <run-directory|paired_extractions.jsonl> --output <workbook.xlsx> [--notes <context_id-to-note.json>] [--preview-dir <directory>]\n\nThe sample file supplies the PMID list. The source may be the run directory containing cohort.json and results/<PMID>/paired.json, or normalized paired_extractions.jsonl. Optional notes are keyed by exact context_id.`;
}

function parseArgs(argv) {
  const args = {};
  for (let i = 2; i < argv.length; i += 1) {
    const key = argv[i];
    if (key === "--help" || key === "-h") {
      args.help = true;
      continue;
    }
    if (!key.startsWith("--") || i + 1 >= argv.length) throw new Error(`Invalid argument near ${key}\n${help()}`);
    const option = key.slice(2).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
    args[option] = argv[++i];
  }
  if (args.help) return args;
  for (const required of ["samples", "source", "output"]) {
    if (!args[required]) throw new Error(`Missing --${required}\n${help()}`);
  }
  return args;
}

function isPmid(value) {
  return /^\d{6,10}$/.test(String(value ?? ""));
}

function getSamplePmids(input) {
  if (Array.isArray(input)) {
    const found = input.flatMap((item) => {
      if (typeof item === "string" && isPmid(item)) return [String(item)];
      if (item && typeof item === "object" && isPmid(item.pmid)) return [String(item.pmid)];
      return [];
    });
    if (found.length) return [...new Set(found)];
  }
  if (!input || typeof input !== "object") throw new Error("Sample list must be a JSON object or array.");
  for (const key of ["pmids", "samples", "records", "articles", "selected"]) {
    if (input[key] !== undefined) {
      const found = getSamplePmids(input[key]);
      if (found.length) return found;
    }
  }
  const keys = Object.keys(input);
  const pmidKeys = keys.filter(isPmid);
  if (pmidKeys.length) return pmidKeys;
  const found = [];
  const visit = (value) => {
    if (Array.isArray(value)) {
      for (const item of value) visit(item);
    } else if (value && typeof value === "object") {
      if (isPmid(value.pmid)) found.push(String(value.pmid));
      for (const [key, nested] of Object.entries(value)) {
        if (isPmid(key)) found.push(key);
        else if (nested && typeof nested === "object") visit(nested);
      }
    }
  };
  visit(input);
  const unique = [...new Set(found)];
  if (!unique.length) throw new Error("Could not find PMIDs in the sample list.");
  return unique;
}

async function readJson(file) {
  return JSON.parse(await fs.readFile(file, "utf8"));
}

function asText(value) {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

async function readInterpretations(file) {
  if (!file) return new Map();
  const input = await readJson(file);
  const entries = input.interpretations ?? input.notes ?? input;
  if (!entries || typeof entries !== "object" || Array.isArray(entries)) {
    throw new Error("The notes file must map exact context_id strings to interpretation text.");
  }
  return new Map(Object.entries(entries).map(([contextId, note]) => [contextId, asText(note)]));
}

function laneRow(doc) {
  return doc?.assessment?.results ?? doc?.results ?? [];
}

async function recordsFromRun(runDir, pmids) {
  const cohortPath = path.join(runDir, "cohort.json");
  const cohortDoc = await readJson(cohortPath);
  const cohortByPmid = new Map((cohortDoc.records ?? []).map((entry) => [String(entry.pmid), entry]));
  const records = [];
  for (const pmid of pmids) {
    const article = cohortByPmid.get(pmid);
    if (!article) throw new Error(`PMID ${pmid} is not present in ${cohortPath}`);
    const folder = path.join(runDir, "results", pmid);
    const pair = await readJson(path.join(folder, "paired.json"));
    if (String(pair.pmid) !== pmid) throw new Error(`paired.json identity mismatch for PMID ${pmid}`);
    if (pair.downloaded_components_deleted === false) throw new Error(`Source component cleanup receipt is incomplete for PMID ${pmid}`);
    const laneMaps = { luna: new Map(), haiku: new Map() };
    for (const filename of pair.results ?? []) {
      if (path.basename(filename) !== filename) throw new Error(`Unsafe result filename in PMID ${pmid} pair receipt`);
      const doc = await readJson(path.join(folder, filename));
      const lane = doc.reviewer ?? filename.split("-")[0];
      if (!(lane in laneMaps)) throw new Error(`Unknown reviewer lane ${lane} for PMID ${pmid}`);
      if (String(doc.pmid) !== pmid) throw new Error(`Result identity mismatch for PMID ${pmid}`);
      for (const row of laneRow(doc)) {
        const contextId = String(row.context_id ?? "");
        if (!contextId || laneMaps[lane].has(contextId)) throw new Error(`Missing or duplicate ${lane} context for PMID ${pmid}`);
        laneMaps[lane].set(contextId, row);
      }
    }
    const expectedContexts = article.contexts ?? [];
    for (const context of expectedContexts) {
      const contextId = String(context.context_id);
      const luna = laneMaps.luna.get(contextId);
      const haiku = laneMaps.haiku.get(contextId);
      if (!luna || !haiku) throw new Error(`Incomplete paired responses for PMID ${pmid}, context ${contextId}`);
      records.push({
        pmid,
        doi: article.doi ?? "",
        title: article.title ?? "",
        scope: context.scope ?? article.scope ?? "",
        context_id: contextId,
        exposure: context.exposure ?? "",
        cancer: context.cancer ?? "",
        outcome: context.outcome ?? "",
        luna,
        haiku,
      });
    }
    if (!expectedContexts.length) throw new Error(`No expected contexts listed for PMID ${pmid}`);
  }
  return records;
}

async function recordsFromJsonl(file, pmids) {
  const text = await fs.readFile(file, "utf8");
  const wanted = new Set(pmids);
  const records = [];
  for (const [index, line] of text.split(/\r?\n/).entries()) {
    if (!line.trim()) continue;
    let record;
    try {
      record = JSON.parse(line);
    } catch (error) {
      throw new Error(`Invalid JSONL at ${file}:${index + 1}: ${error.message}`);
    }
    const pmid = String(record.pmid ?? "");
    if (wanted.has(pmid)) records.push({ ...record, pmid });
  }
  return records;
}

function cleanString(value) {
  return asText(value)
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[‐‑‒–—]/g, "-")
    .replace(/[≥]/g, " greater than or equal to ")
    .replace(/[≤]/g, " less than or equal to ")
    .toLowerCase()
    .replace(/&/g, " and ")
    .replace(/\bversus\b|\bvs\.?\b|\bcompared with\b|\bcompared to\b/g, " ")
    .replace(/[^a-z0-9.<>=+%-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

const STOP_WORDS = new Set([
  "a", "an", "the", "and", "or", "of", "to", "in", "at", "with", "by", "for", "from", "among",
  "within", "between", "on", "as", "using", "use", "used", "was", "were", "is", "are", "be", "being",
  "this", "that", "these", "those", "reported", "assessed", "measured", "based", "study", "article",
]);

function tokens(value) {
  const synonyms = cleanString(value)
    .replace(/\bhighest\b|\btop\b|\buppermost\b/g, "high_group")
    .replace(/\blowest\b|\bbottom\b|\blow\b/g, "low_group")
    .replace(/\bper day\b/g, "daily")
    .split(" ")
    .filter((token) => token && !STOP_WORDS.has(token));
  return synonyms;
}

function textSimilarity(left, right) {
  const a = new Set(tokens(left));
  const b = new Set(tokens(right));
  if (!a.size && !b.size) return 1;
  if (!a.size || !b.size) return 0;
  let intersection = 0;
  for (const token of a) if (b.has(token)) intersection += 1;
  return intersection / (a.size + b.size - intersection);
}

function missing(value) {
  return value === null || value === undefined || value === "";
}

function numericValue(value) {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value !== "string") return null;
  const s = value.trim().replace(/,/g, "");
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(s)) return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

function parseP(value) {
  if (typeof value === "number" && Number.isFinite(value)) return { operator: "=", number: value };
  if (typeof value !== "string") return null;
  const s = value.toLowerCase().replace(/\s+/g, "").replace(/,/g, "");
  const match = s.match(/^(?:p(?:-?value)?=?)?([<>]=?|=)?([+-]?(?:\d*\.\d+|\d+)(?:e[+-]?\d+)?)$/i);
  if (!match) return null;
  const number = Number(match[2]);
  if (!Number.isFinite(number)) return null;
  return { operator: match[1] || "=", number };
}

function canonicalEffectType(value) {
  const s = cleanString(value).replace(/\./g, "").replace(/\s+/g, " ");
  const map = new Map([
    ["rr", "relative risk"], ["relative risk", "relative risk"], ["risk ratio", "relative risk"],
    ["or", "odds ratio"], ["odds ratio", "odds ratio"],
    ["hr", "hazard ratio"], ["hazard ratio", "hazard ratio"],
    ["irr", "incidence rate ratio"], ["incidence rate ratio", "incidence rate ratio"],
    ["rate ratio", "rate ratio"], ["pr", "prevalence ratio"], ["prevalence ratio", "prevalence ratio"],
    ["pcc", "partial correlation coefficient"], ["partial correlation coefficient", "partial correlation coefficient"],
    ["smd", "standardized mean difference"], ["standardized mean difference", "standardized mean difference"],
    ["md", "mean difference"], ["mean difference", "mean difference"],
  ]);
  return map.get(s) ?? s;
}

function canonicalJbiCategory(value) {
  const s = cleanString(value);
  if (["yes", "no", "unclear"].includes(s)) return s;
  if (["na", "n a", "not applicable", "not applicable to this study"].includes(s)) return "na";
  return s;
}

function equivalent(field, left, right) {
  if (missing(left) || missing(right)) return missing(left) && missing(right);
  if (["decision", "exclusion_code", "eligibility_code"].includes(field)) {
    return cleanString(left).replace(/\s+/g, " ") === cleanString(right).replace(/\s+/g, " ");
  }
  if (field === "grade") return cleanString(left) === cleanString(right);
  if (field === "answer") return canonicalJbiCategory(left) === canonicalJbiCategory(right);
  if (field === "p_value") {
    const a = parseP(left);
    const b = parseP(right);
    if (a && b) return a.operator === b.operator && Math.abs(a.number - b.number) < 1e-12;
  }
  if (field === "effect_type") return canonicalEffectType(left) === canonicalEffectType(right);
  const aNum = numericValue(left);
  const bNum = numericValue(right);
  if (aNum !== null && bNum !== null) return Math.abs(aNum - bNum) < 1e-12;
  const a = cleanString(left);
  const b = cleanString(right);
  if (a === b) return true;
  return textSimilarity(left, right) >= 0.86;
}

function display(value) {
  return missing(value) ? "Not reported in response" : value;
}

function percent(score) {
  if (missing(score)) return "Not reported";
  const n = numericValue(score);
  return n === null ? asText(score) : `${n.toFixed(1)}%`;
}

function estimateList(lane) {
  return Array.isArray(lane?.estimates) ? lane.estimates : [];
}

function primaryEstimate(lane) {
  const estimates = estimateList(lane);
  return estimates.find((estimate) => estimate.primary === true) ?? null;
}

function effectLabel(estimate) {
  if (!estimate) return "No primary estimate extracted";
  const type = asText(estimate.effect_type) || "Effect";
  const value = missing(estimate.effect_size) ? "not reported" : asText(estimate.effect_size);
  const level = missing(estimate.ci_level) ? "CI" : `${estimate.ci_level}% CI`;
  const hasLower = !missing(estimate.ci_lower);
  const hasUpper = !missing(estimate.ci_upper);
  let interval = "";
  if (hasLower && hasUpper) interval = ` (${level} ${estimate.ci_lower}–${estimate.ci_upper})`;
  else if (hasLower) interval = ` (${level} lower bound ${estimate.ci_lower})`;
  else if (hasUpper) interval = ` (${level} upper bound ${estimate.ci_upper})`;
  const contrast = asText(estimate.contrast) || "Contrast not reported";
  return `${type} ${value}${interval}. ${contrast}`;
}

function locator(estimate, field = "effect_size") {
  const evidence = estimate?.evidence ?? {};
  const preferred = evidence[field]?.location;
  const effect = evidence.effect_size?.location;
  const locations = [preferred, effect, evidence.ci_lower?.location, evidence.ci_upper?.location]
    .filter(Boolean);
  return [...new Set(locations)].join("; ") || "Source location not recorded";
}

function jbiScore(lane) {
  return lane?.jbi?.score_percent ?? lane?.jbi?.score ?? null;
}

function jbiGrade(lane) {
  return lane?.jbi?.grade ?? "";
}

function jbiItems(lane) {
  return Array.isArray(lane?.jbi?.items) ? lane.jbi.items : [];
}

function overallJbiRows(record) {
  const rows = [];
  for (const metric of ["Score (%)", "Grade"]) {
    const left = metric === "Score (%)" ? jbiScore(record.luna) : jbiGrade(record.luna);
    const right = metric === "Score (%)" ? jbiScore(record.haiku) : jbiGrade(record.haiku);
    rows.push({
      metric,
      left,
      right,
      same: equivalent(metric === "Score (%)" ? "ci_level" : "grade", left, right),
      leftBasis: "Overall JBI assessment reported by Luna.",
      rightBasis: "Overall JBI assessment reported by Haiku.",
    });
  }
  return rows;
}

function allJbiRows(record) {
  const leftItems = jbiItems(record.luna);
  const rightItems = jbiItems(record.haiku);
  const rows = overallJbiRows(record).map((row) => ({
    pmid: record.pmid,
    exposure: record.exposure ?? "",
    outcome: record.cancer ?? record.outcome ?? "",
    metric: `Overall JBI — ${row.metric}`,
    luna: row.metric === "Score (%)" ? (numericValue(row.left) ?? asText(row.left)) : asText(row.left),
    haiku: row.metric === "Score (%)" ? (numericValue(row.right) ?? asText(row.right)) : asText(row.right),
    status: missing(row.left) && missing(row.right)
      ? "Not reported by either response"
      : missing(row.left) || missing(row.right)
        ? "Missing in one response"
        : row.same ? "Matches after numeric/text normalization" : "Differs",
    lunaBasis: row.leftBasis,
    haikuBasis: row.rightBasis,
  }));
  for (let index = 0; index < JBI_ITEMS.length; index += 1) {
    const left = leftItems[index] ?? null;
    const right = rightItems[index] ?? null;
    const leftAnswer = left?.answer ?? null;
    const rightAnswer = right?.answer ?? null;
    rows.push({
      pmid: record.pmid,
      exposure: record.exposure ?? "",
      outcome: record.cancer ?? record.outcome ?? "",
      metric: `Item ${index + 1}: ${JBI_ITEMS[index]}`,
      luna: display(leftAnswer),
      haiku: display(rightAnswer),
      status: missing(leftAnswer) && missing(rightAnswer)
        ? "Not reported by either response"
        : missing(leftAnswer) || missing(rightAnswer)
          ? "Missing in one response"
          : equivalent("answer", leftAnswer, rightAnswer) ? "Matches" : "Differs",
      lunaBasis: left?.basis ?? "No item response recorded.",
      haikuBasis: right?.basis ?? "No item response recorded.",
    });
  }
  return rows;
}

function fieldDiffRows(record) {
  const rows = [];
  const left = record.luna ?? {};
  const right = record.haiku ?? {};
  const add = (field, label, l, r, classification, leftLoc = "", rightLoc = "", extra = "") => {
    if (equivalent(field, l, r)) return;
    rows.push([
      record.pmid,
      record.exposure ?? "",
      record.cancer ?? record.outcome ?? "",
      label,
      classification,
      display(l),
      display(r),
      extra,
      leftLoc,
      rightLoc,
    ]);
  };

  add("decision", FIELD_LABELS.decision, left.decision, right.decision, "Screening decision differs", "", "", "Source-recorded model decisions; see Screening Rationale.");
  add("exclusion_code", FIELD_LABELS.exclusion_code, left.exclusion_code, right.exclusion_code, "Eligibility / exclusion coding differs", "", "", "A blank code can be expected for an included record; this row appears only when the paired values differ.");

  const leftPrimary = primaryEstimate(left);
  const rightPrimary = primaryEstimate(right);
  if (!leftPrimary || !rightPrimary) {
    if (Boolean(leftPrimary) !== Boolean(rightPrimary)) {
      rows.push([
        record.pmid,
        record.exposure ?? "",
        record.cancer ?? record.outcome ?? "",
        "Primary estimate record",
        "Primary estimate present in one response only",
        leftPrimary ? "Present" : "Not reported in response",
        rightPrimary ? "Present" : "Not reported in response",
        "No quantitative comparison is available without a paired estimate.",
        leftPrimary ? locator(leftPrimary) : "",
        rightPrimary ? locator(rightPrimary) : "",
      ]);
    }
    return rows;
  }

  for (const field of QUANTITATIVE_ESTIMATE_FIELDS) {
    const l = leftPrimary[field] ?? null;
    const r = rightPrimary[field] ?? null;
    let classification = "Primary estimate field differs";
    let note = "";
    if (field === "effect_type") {
      classification = "Effect measure differs";
      note = "Known synonyms (for example RR and relative risk) are treated as equivalent.";
    } else if (["effect_size", "ci_lower", "ci_upper", "ci_level", "p_value"].includes(field)) {
      classification = "Primary estimate value differs";
      note = "Compare the model-specific contrast, adjustment, and article locators on All Estimates before treating this as a direct discrepancy.";
    }
    add(field, FIELD_LABELS[field], l, r, classification, locator(leftPrimary, field), locator(rightPrimary, field), note);
  }
  return rows;
}

function estimateRows(record) {
  const rows = [];
  for (const [model, lane] of [["Luna", record.luna], ["Haiku", record.haiku]]) {
    const estimates = estimateList(lane);
    estimates.forEach((estimate, index) => {
      rows.push([
        record.pmid,
        record.title ?? "",
        record.exposure ?? "",
        record.cancer ?? record.outcome ?? "",
        model,
        index + 1,
        estimate.primary === true ? "Primary" : "Secondary",
        asText(estimate.contrast),
        asText(estimate.population),
        asText(estimate.exposure_measurement),
        asText(estimate.adjustment),
        asText(estimate.effect_type),
        estimate.effect_size ?? "",
        estimate.ci_lower ?? "",
        estimate.ci_upper ?? "",
        estimate.ci_level ?? "",
        estimate.p_value ?? "",
        estimate.total_n ?? "",
        estimate.cases ?? "",
        locator(estimate),
        "Independent model output; compare contrast and locator before comparing values.",
      ]);
    });
  }
  return rows;
}

function contextRows(records, diffMap, jbiMap) {
  return records.map((record) => {
    const luna = record.luna ?? {};
    const haiku = record.haiku ?? {};
    const leftPrimary = primaryEstimate(luna);
    const rightPrimary = primaryEstimate(haiku);
    const flags = [];
    if (!equivalent("decision", luna.decision, haiku.decision)) flags.push("Screening differs");
    if (!equivalent("exclusion_code", luna.exclusion_code, haiku.exclusion_code)) flags.push("Eligibility code differs");
    const contextDiffs = diffMap.get(`${record.pmid}|${record.context_id}`) ?? [];
    if (contextDiffs.some((row) => String(row[3]).startsWith("Primary estimate"))) flags.push("Primary estimate reporting differs");
    if ((jbiMap.get(`${record.pmid}|${record.context_id}`) ?? 0) > 0) flags.push("JBI differs");
    return [
      record.pmid,
      record.title ?? "",
      record.exposure ?? "",
      record.cancer ?? record.outcome ?? "",
      `${asText(luna.decision) || "Not reported"}${missing(luna.exclusion_code) ? "" : ` / ${asText(luna.exclusion_code)}`}`,
      `${asText(haiku.decision) || "Not reported"}${missing(haiku.exclusion_code) ? "" : ` / ${asText(haiku.exclusion_code)}`}`,
      luna.jbi ? `${jbiGrade(luna)} (${percent(jbiScore(luna))})` : "Not assessed",
      haiku.jbi ? `${jbiGrade(haiku)} (${percent(jbiScore(haiku))})` : "Not assessed",
      effectLabel(leftPrimary),
      effectLabel(rightPrimary),
      record.manualNote ?? "",
      flags.join("; ") || "No structured field or JBI mismatch detected",
    ];
  });
}

function rationaleRows(records) {
  return records.map((record) => [
    record.pmid,
    record.title ?? "",
    record.exposure ?? "",
    record.cancer ?? record.outcome ?? "",
    `${asText(record.luna?.decision) || "Not reported"}${missing(record.luna?.exclusion_code) ? "" : ` / ${asText(record.luna.exclusion_code)}`}\n${asText(record.luna?.reason) || "No rationale recorded."}`,
    `${asText(record.haiku?.decision) || "Not reported"}${missing(record.haiku?.exclusion_code) ? "" : ` / ${asText(record.haiku.exclusion_code)}`}\n${asText(record.haiku?.reason) || "No rationale recorded."}`,
  ]);
}

function letter(index) {
  let result = "";
  let n = index + 1;
  while (n > 0) {
    const remainder = (n - 1) % 26;
    result = String.fromCharCode(65 + remainder) + result;
    n = Math.floor((n - 1) / 26);
  }
  return result;
}

function setColumnWidths(sheet, widths, lastRow) {
  widths.forEach((width, index) => {
    const col = letter(index);
    sheet.getRange(`${col}1:${col}${Math.max(20, lastRow)}`).format.columnWidth = width;
  });
}

function addTableSheet(workbook, spec) {
  const sheet = workbook.worksheets.add(spec.name);
  sheet.showGridLines = false;
  sheet.tabColor = spec.tabColor ?? "#5B9BD5";
  const lastCol = letter(spec.headers.length - 1);
  sheet.getRange("A2").values = [[spec.title]];
  sheet.getRange("A2").format = {
    font: { name: "Arial", size: 15, bold: true, color: "#17365D" },
    verticalAlignment: "center",
  };
  sheet.getRange("B3").values = [[spec.note]];
  sheet.getRange(`A3:${lastCol}3`).format = {
    font: { name: "Arial", size: 9, italic: true, color: "#596579" },
    wrapText: true,
    verticalAlignment: "center",
  };
  sheet.getRange("A3").format.rowHeight = spec.noteHeight ?? 42;
  const headerRow = 5;
  const endRow = headerRow + Math.max(1, spec.rows.length);
  sheet.getRange(`A${headerRow}:${lastCol}${headerRow}`).values = [spec.headers];
  sheet.getRange(`A${headerRow}:${lastCol}${headerRow}`).format = {
    fill: "#1F4E78",
    font: { name: "Arial", size: 10, bold: true, color: "#FFFFFF" },
    horizontalAlignment: "center",
    verticalAlignment: "center",
    wrapText: true,
    borders: { bottom: { style: "thin", color: "#FFFFFF" } },
  };
  sheet.getRange(`A${headerRow}:${lastCol}${headerRow}`).format.rowHeight = 34;
  let rows = spec.rows;
  if (!rows.length) rows = [spec.emptyRow ?? spec.headers.map((_, index) => index === 0 ? "No records" : "")];
  sheet.getRange(`A${headerRow + 1}:${lastCol}${headerRow + rows.length}`).values = rows;
  const body = sheet.getRange(`A${headerRow + 1}:${lastCol}${headerRow + rows.length}`);
  body.format = {
    font: { name: "Arial", size: 9, color: "#1F2937" },
    verticalAlignment: "center",
    wrapText: true,
    borders: { insideHorizontal: { style: "thin", color: "#E4E7EC" } },
  };
  const table = sheet.tables.add(`A${headerRow}:${lastCol}${headerRow + rows.length}`, true, spec.tableName);
  table.style = "TableStyleMedium2";
  table.showFilterButton = true;
  table.showBandedColumns = false;
  setColumnWidths(sheet, spec.widths, headerRow + rows.length);
  body.format.autofitRows();
  sheet.freezePanes.freezeRows(headerRow);
  sheet.freezePanes.freezeColumns(spec.freezeColumns ?? 2);
  return sheet;
}

function makeJbiRows(records) {
  return records.flatMap(allJbiRows).map((row) => [
    row.pmid,
    row.exposure,
    row.outcome,
    row.metric,
    row.luna,
    row.haiku,
    row.status,
    row.lunaBasis,
    row.haikuBasis,
  ]);
}

function makeDifferenceRows(records) {
  return records.flatMap(fieldDiffRows);
}

function contextualJbiDiffCount(record) {
  return allJbiRows(record).filter((row) => row.status === "Differs").length;
}

async function generate(args) {
  const sampleDoc = await readJson(args.samples);
  const pmids = getSamplePmids(sampleDoc);
  const source = path.resolve(args.source);
  const sourceInfo = await fs.stat(source);
  const records = sourceInfo.isDirectory()
    ? await recordsFromRun(source, pmids)
    : await recordsFromJsonl(source, pmids);
  if (!records.length) throw new Error("No paired records found for the requested sample PMIDs.");
  const foundPmids = new Set(records.map((record) => String(record.pmid)));
  const missingPmids = pmids.filter((pmid) => !foundPmids.has(pmid));
  if (missingPmids.length) throw new Error(`No paired records found for PMID(s): ${missingPmids.join(", ")}`);
  const contextKeys = records.map((record) => `${record.pmid}|${record.context_id}`);
  if (new Set(contextKeys).size !== contextKeys.length) throw new Error("Duplicate PMID/context records found in source.");
  for (const record of records) {
    if (!record.context_id || !record.luna || !record.haiku) throw new Error(`Incomplete record for PMID ${record.pmid}`);
  }
  const interpretations = await readInterpretations(args.notes);
  for (const record of records) record.manualNote = interpretations.get(record.context_id) ?? "";

  const diffMap = new Map(records.map((record) => [
    `${record.pmid}|${record.context_id}`,
    fieldDiffRows(record),
  ]));
  const differences = [...diffMap.values()].flat();
  const jbiMap = new Map(records.map((record) => [
    `${record.pmid}|${record.context_id}`,
    contextualJbiDiffCount(record),
  ]));
  const summaries = contextRows(records, diffMap, jbiMap);
  const jbiRows = makeJbiRows(records);
  const allEstimateRows = records.flatMap(estimateRows);
  const output = path.resolve(args.output);
  await fs.mkdir(path.dirname(output), { recursive: true });
  const workbook = Workbook.create();

  addTableSheet(workbook, {
    name: "Context Summary",
    tableName: "ContextSummary",
    tabColor: "#1F4E78",
    title: "Model Extraction Discrepancy Review",
    note: "Model fields are source-recorded; the interpretation column contains separate source-checked context notes.",
    headers: [
      "PMID", "Article title", "Exposure", "Cancer / outcome",
      "Luna screening / code", "Haiku screening / code",
      "Luna JBI grade / score", "Haiku JBI grade / score",
      "Primary estimate — Luna", "Primary estimate — Haiku",
      "Source-checked interpretation", "Review flags",
    ],
    rows: summaries,
    widths: WIDTHS.summary,
    freezeColumns: 3,
  });

  addTableSheet(workbook, {
    name: "Screening Rationale",
    tableName: "ScreeningRationales",
    title: "Source-Recorded Screening Rationales",
    note: "Verbatim model rationales; wording alone is not scored as a difference.",
    headers: [
      "PMID", "Article title", "Exposure", "Cancer / outcome",
      "Luna decision and rationale", "Haiku decision and rationale",
    ],
    rows: rationaleRows(records),
    widths: WIDTHS.rationale,
    freezeColumns: 3,
  });

  addTableSheet(workbook, {
    name: "Primary Differences",
    tableName: "PrimaryDifferences",
    title: "Primary Field Differences",
    note: "Effect synonyms and decimal/P formats normalize. Free text is shown elsewhere; wording alone is not a difference. Check contrast and locator before comparing numbers.",
    noteHeight: 78,
    headers: [
      "PMID", "Exposure", "Cancer / outcome", "Field", "Difference type",
      "Luna — source-recorded", "Haiku — source-recorded", "Interpretation / comparability",
      "Luna article locator", "Haiku article locator",
    ],
    rows: differences,
    emptyRow: ["No material primary field differences were recorded", "", "", "", "", "", "", "", "", ""],
    widths: WIDTHS.differences,
    freezeColumns: 3,
  });

  addTableSheet(workbook, {
    name: "JBI",
    tableName: "JbiComparisons",
    title: "JBI Checklist and Overall Score",
    note: "Model-reported checklist answers and grades; bases retain article locations where supplied.",
    headers: [
      "PMID", "Exposure", "Cancer / outcome", "JBI item / metric",
      "Luna — source-recorded", "Haiku — source-recorded", "Status",
      "Luna basis / locator", "Haiku basis / locator",
    ],
    rows: jbiRows,
    widths: WIDTHS.jbi,
    freezeColumns: 3,
  });

  addTableSheet(workbook, {
    name: "All Estimates",
    tableName: "AllEstimateOutputs",
    title: "All Primary and Secondary Estimates",
    note: "Independent, unaligned model lists; check contrast and article locator before comparing values.",
    headers: [
      "PMID", "Article title", "Exposure", "Cancer / outcome", "Model response",
      "Order in response", "Estimate class", "Contrast",
      "Population", "Exposure measurement", "Adjustment",
      "Effect measure", "Effect value", "CI lower", "CI upper", "CI level (%)",
      "P value", "Total N", "Cases", "Source page / table locator",
      "Comparison note",
    ],
    rows: allEstimateRows,
    emptyRow: ["No estimates recorded", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""],
    widths: WIDTHS.estimates,
    freezeColumns: 4,
  });

  workbook.recalculate();
  const inspect = await workbook.inspect({ kind: "workbook,sheet,table", maxChars: 5000, tableMaxRows: 3, tableMaxCols: 5 });
  if (args.previewDir) {
    const previewDir = path.resolve(args.previewDir);
    await fs.mkdir(previewDir, { recursive: true });
    const previewRanges = {
      "Context Summary": "A1:L14",
      "Screening Rationale": "A1:F14",
      "Primary Differences": "A1:J18",
      JBI: "A1:I23",
      "All Estimates": "A1:U17",
    };
    for (const [sheetName, range] of Object.entries(previewRanges)) {
      const preview = await workbook.render({ sheetName, range, scale: 1, format: "png" });
      await fs.writeFile(path.join(previewDir, `${sheetName.replaceAll(" ", "_").toLowerCase()}.png`), new Uint8Array(await preview.arrayBuffer()));
    }
  }
  const xlsx = await SpreadsheetFile.exportXlsx(workbook);
  await xlsx.save(output);
  await fs.rm(`${output}.inspect.ndjson`, { force: true });
  return { output, records: records.length, pmids: foundPmids.size, differences: differences.length, jbiRows: jbiRows.length, estimates: allEstimateRows.length, inspect: inspect.ndjson };
}

try {
  const args = parseArgs(process.argv);
  if (args.help) {
    process.stdout.write(`${help()}\n`);
  } else {
    const result = await generate(args);
    process.stdout.write(JSON.stringify({ ...result, inspect: undefined }, null, 2) + "\n");
  }
} catch (error) {
  process.stderr.write(`${error.stack ?? error}\n`);
  process.exitCode = 1;
}
