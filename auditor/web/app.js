"use strict";

const fileInput = document.querySelector("#bundle-file");
const dropZone = document.querySelector("#drop-zone");
const fileName = document.querySelector("#file-name");
const fileMeta = document.querySelector("#file-meta");
const runButton = document.querySelector("#run-audit");
const status = document.querySelector("#run-status");
const uploadError = document.querySelector("#upload-error");
const results = document.querySelector(".results");
const placeholder = document.querySelector("#results-placeholder");
const resultData = document.querySelector("#result-data");
const noFindings = document.querySelector("#no-findings");
const findingsList = document.querySelector("#findings");
const download = document.querySelector("#download-outcome");

const ruleNames = {
  invalid_observation_status: "无效状态",
  broken_patient_reference: "断开的患者引用",
  incompatible_observation_unit: "不相容单位",
  missing_medication_rxnorm: "缺少 RxNorm 编码",
  unknown_medication_rxcui: "未识别的 RxCUI",
  broken_medication_reference: "断开的药物引用",
  wrong_medication_reference_target: "药物引用目标类型错误",
  missing_encounter_status: "缺少就诊状态",
  missing_encounter_class: "缺少就诊类别",
  reversed_encounter_period: "就诊起止时间颠倒",
  missing_observation_loinc: "实验室结果缺少 LOINC 编码",
  duplicate_observation: "疑似重复的 Observation",
  implausible_observation_value: "不合理的血糖负值",
};
const severityNames = { error: "错误", warning: "警告" };
const number = new Intl.NumberFormat("zh-CN");
let selectedFile = null;
let activeRequest = null;
let downloadUrl = null;
let uploadLimit = null;

fetch("/api/config")
  .then(response => response.ok ? response.json() : null)
  .then(config => { if (config) uploadLimit = config.max_bundle_bytes; })
  .catch(() => { /* The audit endpoint also enforces the limit. */ });

function clearResults() {
  if (downloadUrl) URL.revokeObjectURL(downloadUrl);
  downloadUrl = null;
  download.removeAttribute("href");
  download.hidden = true;
  resultData.hidden = true;
  placeholder.hidden = false;
  findingsList.replaceChildren();
}

function showError(message) {
  uploadError.textContent = message;
  uploadError.hidden = false;
}

function chooseFile(file) {
  if (activeRequest) activeRequest.abort();
  activeRequest = null;
  selectedFile = file;
  clearResults();
  results.setAttribute("aria-busy", "false");
  uploadError.hidden = true;
  status.textContent = "";
  runButton.disabled = !file;
  fileName.textContent = file ? file.name : "选择或拖入 Bundle JSON";
  fileMeta.textContent = file ? `${number.format(file.size)} 字节` : "文件在这台 Mac 上处理";
}

function appendField(container, label, value, asCode = false) {
  const group = document.createElement("div");
  const term = document.createElement("dt");
  const description = document.createElement("dd");
  term.textContent = label;
  if (asCode) {
    const code = document.createElement("code");
    code.textContent = value;
    description.append(code);
  } else {
    description.textContent = value;
  }
  group.append(term, description);
  container.append(group);
}

function findingCard(finding, index) {
  const card = document.createElement("details");
  card.className = "finding";
  card.dataset.category = finding.category;
  card.dataset.severity = finding.severity;
  card.open = index === 0;

  const summary = document.createElement("summary");
  const severity = document.createElement("span");
  severity.className = `severity ${finding.severity}`;
  severity.textContent = severityNames[finding.severity] || finding.severity;
  const name = document.createElement("span");
  name.className = "finding-name";
  name.textContent = ruleNames[finding.category] || finding.category;
  const path = document.createElement("code");
  path.className = "finding-path";
  path.textContent = finding.json_pointer;
  summary.append(severity, name, path);

  const body = document.createElement("dl");
  body.className = "finding-body";
  appendField(body, "原因", finding.explanation);
  appendField(body, "复核建议", finding.review_action);
  if (finding.resource_full_url || finding.resource_id) {
    appendField(body, "资源标识", finding.resource_full_url || finding.resource_id, true);
  }
  card.append(summary, body);
  return card;
}

function renderResult(data, file) {
  document.querySelector("#resource-count").textContent = number.format(data.resource_count);
  document.querySelector("#observation-count").textContent = number.format(data.observation_count);
  document.querySelector("#finding-count").textContent = number.format(data.findings.length);
  const cards = document.createDocumentFragment();
  data.findings.forEach((finding, index) => cards.append(findingCard(finding, index)));
  findingsList.replaceChildren(cards);
  noFindings.hidden = data.findings.length > 0;
  placeholder.hidden = true;
  resultData.hidden = false;

  const outcome = new Blob([JSON.stringify(data.operation_outcome, null, 2) + "\n"], {type: "application/fhir+json"});
  downloadUrl = URL.createObjectURL(outcome);
  download.href = downloadUrl;
  download.download = `${file.name.replace(/\.json$/i, "")}.operation-outcome.json`;
  download.hidden = false;
}

document.querySelector("#choose-file").addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => {
  if (fileInput.files[0]) chooseFile(fileInput.files[0]);
  fileInput.value = "";
});
dropZone.addEventListener("dragover", event => {
  event.preventDefault();
  dropZone.classList.add("dragging");
});
dropZone.addEventListener("dragleave", event => {
  if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove("dragging");
});
dropZone.addEventListener("drop", event => {
  event.preventDefault();
  dropZone.classList.remove("dragging");
  if (event.dataTransfer.files[0]) chooseFile(event.dataTransfer.files[0]);
});

runButton.addEventListener("click", async () => {
  if (!selectedFile || activeRequest) return;
  const file = selectedFile;
  clearResults();
  uploadError.hidden = true;
  if (uploadLimit && file.size > uploadLimit) {
    showError(`文件超过 ${number.format(uploadLimit / 1024 ** 2)} MiB 的本地上传上限。`);
    return;
  }

  const controller = new AbortController();
  activeRequest = controller;
  runButton.disabled = true;
  status.textContent = "正在检查…";
  results.setAttribute("aria-busy", "true");
  try {
    const response = await fetch("/api/audit", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: file,
      signal: controller.signal,
    });
    const data = await response.json();
    if (controller !== activeRequest) return;
    if (!response.ok) {
      showError(data.error || "审计请求失败，请重试。");
      status.textContent = "";
      return;
    }
    renderResult(data, file);
    status.textContent = `检查完成，${number.format(data.findings.length)} 条告警。`;
  } catch (error) {
    if (controller === activeRequest && error.name !== "AbortError") {
      clearResults();
      showError("无法完成审计。请确认本地服务已启动后重试。");
      status.textContent = "";
    }
  } finally {
    if (controller === activeRequest) {
      activeRequest = null;
      runButton.disabled = false;
      results.setAttribute("aria-busy", "false");
    }
  }
});
