export const labels = {
  text: '正文',
  ocr: '正文',
  paragraph: '正文',
  paragraph_title: '小标题',
  title: '标题',
  doc_title: '文档标题',
  table: '表格',
  formula: '公式',
  display_formula: '公式',
  inline_formula: '行内公式',
  chart: '图表',
  seal: '印章',
  image: '插图',
  figure: '插图',
  figure_title: '图注',
  header: '页眉',
  footer: '页脚',
  page_number: '页码',
  number: '页码',
  reference: '参考文献',
  abstract: '摘要',
  spotting: '文字定位',
  table_title: '表题',
  footnote: '脚注',
};
// The region endpoint names its inference task ("ocr"); document regions use semantic labels.
export function regionCandidate(candidate, mode, previousLabel) {
  if (mode !== 'ocr' && mode !== 'spotting') return candidate;
  const textRegion =
    previousLabel &&
    /text|paragraph|title|heading|caption|header|footer|footnote|abstract|number|reference/.test(
      previousLabel,
    );
  return { ...candidate, label: textRegion ? previousLabel : 'text' };
}
export const statuses = {
  queued: '排队中',
  running: '识别中',
  succeeded: '已完成',
  failed: '失败',
  interrupted: '已中断',
};
export const formats = { docx: 'Word', xlsx: 'Excel', md: 'Markdown', json: 'JSON' };
export function parseRange(value, total) {
  if (!Number.isSafeInteger(total) || total < 1) throw new Error('无法确定总页数');
  if (value.trim() === '') return Array.from({ length: total }, (_, i) => i + 1);
  const pages = new Set();
  for (const part of value.replaceAll('，', ',').split(',')) {
    const match = /^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$/.exec(part);
    if (!match) throw new Error('页码请写成 1-3,5');
    const first = Number(match[1]);
    const last = Number(match[2] || match[1]);
    if (first < 1 || first > last || last > total) throw new Error(`页码须在 1 至 ${total} 之间`);
    for (let i = first; i <= last; i += 1) pages.add(i);
  }
  return [...pages].sort((a, b) => a - b);
}
export function formatRange(pages) {
  const ranges = [];
  for (const page of [...new Set(pages)].sort((a, b) => a - b)) {
    const last = ranges.at(-1);
    if (last && last[1] === page - 1) last[1] = page;
    else ranges.push([page, page]);
  }
  return ranges.map(([first, last]) => (first === last ? String(first) : `${first}-${last}`)).join(',');
}
export const keyOf = (block) => String(block?.block_id ?? block?.id ?? '');
export const isHeading = (block) =>
  /title|heading/.test(block?.label || '') && !/figure|table/.test(block.label);
export const pointsOf = (value) =>
  Array.isArray(value) &&
  value.length >= 3 &&
  value.every((p) => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite));
export const isBox = (value) =>
  Array.isArray(value) &&
  value.length === 4 &&
  value.every(Number.isFinite) &&
  value[2] > value[0] &&
  value[3] > value[1];
export function friendlyError(err) {
  const codes = {
    job_not_found: '任务已删除或过期',
    revision_conflict: '其他窗口已保存，请载入最新版本后核对',
    ocr_model_loading: '模型正在加载',
    file_too_large: '单文件超过 30 MB',
    invalid_file_type: '不支持此文件格式',
    page_range_out_of_bounds: '页码超出文件范围',
    expired: '这份任务已过期',
    result_not_found: '结果文件已过期或不可用',
    ocr_service_unreachable: '无法连接识别服务',
    invalid_image: '图片无法读取',
    invalid_pdf: 'PDF 无法读取',
    ocr_timeout: '识别超时',
    ocr_inference_failed: '模型识别失败',
  };
  const value = typeof err === 'string' ? err : err?.message || err?.error_message || err?.error_code;
  return codes[value] || value || '请求失败，请重试';
}
export function readPref(key) {
  try {
    return JSON.parse(localStorage.getItem(`ocr-workbench:${key}`) || 'null');
  } catch {
    return null;
  }
}
export function savePref(key, value) {
  try {
    if (value === null) localStorage.removeItem(`ocr-workbench:${key}`);
    else localStorage.setItem(`ocr-workbench:${key}`, JSON.stringify(value));
  } catch {
    /* Private browsing may disable storage. */
  }
}
